from __future__ import annotations

import copy
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from .scripts import exporter, validator


@pytest.fixture(scope="module")
def schema() -> dict[str, Any]:
    return validator.load_schema()


def minimal_definition() -> dict[str, Any]:
    """A small schema-valid, lint-clean flow: a run_command step routes to an agent behind an approval gate."""
    return {
        "version": "v1",
        "environment": "ambient",
        "components": [
            {
                "name": "step",
                "type": "DeterministicStepComponent",
                "tool_name": "run_command",
                "inputs": [{"from": "printf go", "as": "command", "literal": True}],
                "toolset": ["run_command"],
            },
            {
                "name": "agent",
                "type": "AgentComponent",
                "prompt_id": "agent_prompt",
                "inputs": [{"from": "context:project_id", "as": "project_id"}, "context:goal"],
                "toolset": ["get_issue", "read_file"],
            },
            {
                "name": "gate",
                "type": "HumanInputComponent",
                "sends_response_to": "agent",
                "interaction_type": "approval",
                "message_template": "Approve {{ answer }}?",
                "inputs": [{"from": "context:agent.final_answer", "as": "answer"}],
                "ui_log_events": ["on_user_input_prompt", "on_user_response"],
            },
        ],
        "prompts": [
            {
                "prompt_id": "agent_prompt",
                "name": "Agent",
                "unit_primitives": [],
                "prompt_template": {
                    "system": "Read the issue. When done, your final answer is done.",
                    "user": "Project {{project_id}}: {{ goal }} ({{ current_date }})",
                    "placeholder": "history",
                },
            }
        ],
        "routers": [
            {
                "from": "step",
                "condition": {
                    "input": "context:step.tool_responses",
                    "routes": {"Exit code: 0\ngo": "agent", "default_route": "end"},
                },
            },
            {"from": "agent", "to": "gate"},
            {
                "from": "gate",
                "condition": {
                    "input": "context:gate.approval",
                    "routes": {
                        "approve": "end",
                        "modify": "agent",
                        "reject": "abort",
                        "default_route": "abort",
                    },
                },
            },
        ],
        "flow": {"entry_point": "step"},
    }


def component(definition: dict[str, Any], name: str) -> dict[str, Any]:
    return next(item for item in definition["components"] if item["name"] == name)


def router(definition: dict[str, Any], source: str) -> dict[str, Any]:
    return next(item for item in definition["routers"] if item["from"] == source)


def wrap(definition: dict[str, Any], **extra: Any) -> str:
    doc = {"name": "Sample flow", "description": "A flow for tests.", "public": True, **extra}
    doc["definition"] = definition
    return yaml.safe_dump(doc, sort_keys=False)


# --------------------------------------------------------------------------- the real files


@pytest.mark.parametrize("name", ["riskgate-delivery.yml", "riskgate-incident.yml"])
def test_shipped_flows_are_valid_and_well_under_the_size_limit(
    repo_root: Path, schema: dict, name: str
) -> None:
    report = validator.check_file(repo_root / "flows" / name, schema)

    assert report.problems == []
    exported = validator.export_definition((repo_root / "flows" / name).read_text(encoding="utf-8"))
    assert len(exported.encode("utf-8")) < 30 * 1024


def test_shipped_agent_is_valid(repo_root: Path, schema: dict) -> None:
    report = validator.check_file(repo_root / "agents" / "riskgate-explainer.yml", schema)

    assert report.problems == []
    assert report.summary.startswith("agent")


def test_main_validates_the_repository(capsys: pytest.CaptureFixture[str]) -> None:
    assert validator.main([]) == 0
    out = capsys.readouterr().out
    assert "riskgate-delivery.yml (definition" in out
    assert "3 of 3 files valid" in out


def test_main_fails_on_a_broken_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    broken = minimal_definition()
    del router(broken, "step")["condition"]["routes"]["default_route"]
    path = tmp_path / "broken.yml"
    path.write_text(wrap(broken), encoding="utf-8")

    assert validator.main([str(path)]) == 1
    assert "default_route" in capsys.readouterr().out


# --------------------------------------------------------------------------- lint rules


def test_minimal_definition_is_clean(schema: dict) -> None:
    definition = minimal_definition()

    assert validator.schema_problems(definition, "yaml", schema) == []
    assert validator.check_definition(definition) == []


def _set(path: str, value: Any) -> Callable[[dict], None]:
    def mutate(definition: dict) -> None:
        kind, name, key = path.split(":")
        target = component(definition, name) if kind == "component" else router(definition, name)
        target[key] = value

    return mutate


def _prompt(part: str, text: str) -> Callable[[dict], None]:
    def mutate(definition: dict) -> None:
        definition["prompts"][0]["prompt_template"][part] = text

    return mutate


def _drop_route(source: str, key: str) -> Callable[[dict], None]:
    def mutate(definition: dict) -> None:
        del router(definition, source)["condition"]["routes"][key]

    return mutate


def _add_router(new: dict) -> Callable[[dict], None]:
    return lambda definition: definition["routers"].append(new)


def _add_component(new: dict) -> Callable[[dict], None]:
    return lambda definition: definition["components"].append(new)


def _remove_router(source: str) -> Callable[[dict], None]:
    def mutate(definition: dict) -> None:
        definition["routers"] = [item for item in definition["routers"] if item["from"] != source]

    return mutate


def _add_agent_input(item: Any) -> Callable[[dict], None]:
    return lambda definition: component(definition, "agent")["inputs"].append(item)


def _route_key(source: str, old: str, new: str) -> Callable[[dict], None]:
    def mutate(definition: dict) -> None:
        routes = router(definition, source)["condition"]["routes"]
        routes[new] = routes.pop(old)

    return mutate


LINT_CASES: list[tuple[str, Callable[[dict], None], str]] = [
    ("missing default_route", _drop_route("step", "default_route"), "needs a 'default_route'"),
    ("two routers", _add_router({"from": "agent", "to": "end"}), "has 2 outgoing routers"),
    ("no router", _remove_router("gate"), "has 0 outgoing routers"),
    ("unknown target", _set("router:agent:to", "nowhere"), "unknown target 'nowhere'"),
    (
        "bad entry point",
        lambda d: d["flow"].update(entry_point="ghost"),
        "entry_point 'ghost' is not a component",
    ),
    (
        "unreachable",
        _add_component(
            {
                "name": "orphan",
                "type": "DeterministicStepComponent",
                "tool_name": "run_command",
                "inputs": [{"from": "true", "as": "command", "literal": True}],
            }
        ),
        "'orphan' is unreachable",
    ),
    ("undeclared variable", _prompt("user", "{{project_id}} {{goal}} {{ missing }}"), "variable 'missing'"),
    ("literal braces", _prompt("system", "Write {{}} here. Your final answer is ok."), "Jinja syntax error"),
    (
        "unused input",
        _add_agent_input({"from": "context:session_url", "as": "session"}),
        "input 'session' is never used",
    ),
    ("no stopping condition", _prompt("system", "Read the issue."), "stopping condition"),
    (
        "unknown tool",
        _set("component:agent:toolset", ["get_pipeline_errors"]),
        "unknown tool 'get_pipeline_errors'",
    ),
    ("duplicate tool", _set("component:agent:toolset", ["get_issue", "get_issue"]), "listed twice"),
    (
        "too many tools",
        _set(
            "component:agent:toolset",
            [
                "read_file",
                "read_files",
                "grep",
                "find_files",
                "list_dir",
                "mkdir",
                "edit_file",
                "run_command",
                "get_issue",
            ],
        ),
        "keep agents at 8 or fewer",
    ),
    ("no project_id", _set("component:agent:inputs", ["context:goal"]), "has no input aliased 'project_id'"),
    (
        "bad step parameter",
        _set("component:step:inputs", [{"from": "x", "as": "cmd", "literal": True}]),
        "do not match",
    ),
    (
        "mixed run_command forms",
        _set(
            "component:step:inputs",
            [
                {"from": "x", "as": "command", "literal": True},
                {"from": "y", "as": "program", "literal": True},
            ],
        ),
        "do not match",
    ),
    ("unknown step tool", _set("component:step:tool_name", "shell"), "unknown tool_name 'shell'"),
    ("toolset without tool_name", _set("component:step:toolset", ["read_file"]), "must contain tool_name"),
    ("route key without envelope", _route_key("step", "Exit code: 0\ngo", "go"), "never match"),
    (
        "router input target",
        _set("router:step:condition", {"input": "goal", "routes": {"default_route": "end"}}),
        "must read context",
    ),
    ("gate events", _set("component:gate:ui_log_events", ["on_user_response"]), "ui_log_events must include"),
    (
        "gate interaction",
        lambda d: component(d, "gate").pop("interaction_type"),
        "set interaction_type explicitly",
    ),
    (
        "gate answers a tool step",
        _set("component:gate:sends_response_to", "step"),
        "is not an agent component",
    ),
    ("gate missing reject", _drop_route("gate", "reject"), "must handle ['reject']"),
    ("gate variable", _set("component:gate:message_template", "Approve {{ plan }}?"), "variable 'plan'"),
    (
        "unknown component input",
        _add_agent_input({"from": "context:nope.final_answer", "as": "nope"}),
        "names no component",
    ),
    ("bad input target", _add_agent_input({"from": "goal", "as": "goal2"}), "must read"),
    ("missing prompt", _set("component:agent:prompt_id", "other"), "prompt 'other' is not defined"),
    (
        "unused prompt",
        lambda d: d["prompts"].append({**d["prompts"][0], "prompt_id": "spare"}),
        "'spare' is not used",
    ),
    (
        "duplicate component",
        lambda d: d["components"].append(copy.deepcopy(component(d, "step"))),
        "'step' is used 2 times",
    ),
]


@pytest.mark.parametrize(
    ("mutate", "expected"), [case[1:] for case in LINT_CASES], ids=[case[0] for case in LINT_CASES]
)
def test_lint_rules(schema: dict, mutate: Callable[[dict], None], expected: str) -> None:
    definition = minimal_definition()
    mutate(definition)

    assert validator.schema_problems(definition, "yaml", schema) == []
    problems = validator.check_definition(definition)
    assert any(expected in problem for problem in problems), problems


def test_a_gate_must_be_downstream_of_the_agent_it_answers(schema: dict) -> None:
    definition = minimal_definition()
    definition["components"].append(
        {
            "name": "late",
            "type": "AgentComponent",
            "prompt_id": "agent_prompt",
            "inputs": [{"from": "context:project_id", "as": "project_id"}, "context:goal"],
            "toolset": ["get_issue"],
        }
    )
    router(definition, "gate")["condition"]["routes"]["approve"] = "late"
    definition["routers"].append({"from": "late", "to": "end"})
    component(definition, "gate")["sends_response_to"] = "late"

    assert any("must run before" in problem for problem in validator.check_definition(definition))


def test_an_input_gate_needs_a_plain_router() -> None:
    definition = minimal_definition()
    component(definition, "gate")["interaction_type"] = "input"

    assert any("use a plain `to:` router" in problem for problem in validator.check_definition(definition))


def test_optional_inputs_may_stay_unused() -> None:
    definition = minimal_definition()
    component(definition, "agent")["inputs"].append(
        {"from": "context:inputs.user_rule", "as": "agents_md", "optional": True}
    )

    assert validator.check_definition(definition) == []


# --------------------------------------------------------------------------- schema and wrapper


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (lambda d: d.update(environment="chat"), "schema: environment"),
        (lambda d: component(d, "agent").update(max_cycles=10), "'max_cycles' was unexpected"),
        (lambda d: d.update(name="flow"), "'name' was unexpected"),
        (lambda d: d["prompts"][0].pop("unit_primitives"), "'unit_primitives' is a required property"),
        (lambda d: component(d, "gate").update(interaction_type="external"), "schema: components/2"),
    ],
)
def test_schema_violations_are_reported(schema: dict, mutate: Callable[[dict], None], expected: str) -> None:
    definition = minimal_definition()
    mutate(definition)
    text = wrap(definition)

    report = validator.check_flow_document(yaml.safe_load(text), text, schema)
    assert any(expected in problem for problem in report.problems), report.problems


def test_lint_is_skipped_until_the_schema_passes(schema: dict) -> None:
    definition = minimal_definition()
    definition["environment"] = "chat"
    del router(definition, "step")["condition"]["routes"]["default_route"]
    text = wrap(definition)

    problems = validator.check_flow_document(yaml.safe_load(text), text, schema).problems
    assert problems and all(problem.startswith("schema:") for problem in problems)


@pytest.mark.parametrize(
    ("extra", "drop", "expected"),
    [
        ({"owner": "me"}, None, "wrapper: unknown key 'owner'"),
        ({}, "name", "wrapper: missing key 'name'"),
        ({"public": "yes"}, None, "public must be true or false"),
        ({"name": "ab"}, None, "name must be a string of 3 to 255 characters"),
    ],
)
def test_wrapper_fields(schema: dict, extra: dict, drop: str | None, expected: str) -> None:
    doc = yaml.safe_load(wrap(minimal_definition(), **extra))
    if drop:
        doc.pop(drop)
    text = yaml.safe_dump(doc, sort_keys=False)

    assert expected in validator.check_flow_document(doc, text, schema).problems


def test_oversized_flows_are_rejected(schema: dict) -> None:
    definition = minimal_definition()
    definition["prompts"][0]["prompt_template"]["system"] += "x" * (41 * 1024) + "\n"
    text = wrap(definition)

    report = validator.check_flow_document(yaml.safe_load(text), text, schema)
    assert any("GitLab accepts at most 40960" in problem for problem in report.problems)


def test_files_that_are_neither_flows_nor_agents(tmp_path: Path, schema: dict) -> None:
    (tmp_path / "x.yml").write_text("just: data\n", encoding="utf-8")
    (tmp_path / "y.yml").write_text("a: [unclosed\n", encoding="utf-8")

    assert "neither a flow" in validator.check_file(tmp_path / "x.yml", schema).problems[0]
    assert validator.check_file(tmp_path / "y.yml", schema).problems[0].startswith("invalid YAML")


# --------------------------------------------------------------------------- agents


def test_agent_problems() -> None:
    doc = {
        "name": "RG",
        "description": "d",
        "system_prompt": "Explain.",
        "tools": ["get_merge_request", "get_pipeline_errors", "get_merge_request"],
        "color": "blue",
    }

    problems = validator.check_agent_document(doc, size=100)
    assert "agent: unknown key 'color'" in problems
    assert "name must be a string of 3 to 255 characters" in problems
    assert "unknown tool 'get_pipeline_errors'" in problems
    assert "tool 'get_merge_request' is listed twice" in problems
    assert any(
        "at most 81920" in p for p in validator.check_agent_document({**doc, "name": "RiskGate"}, 90_000)
    )


# --------------------------------------------------------------------------- export


def test_export_keeps_the_definition_block_verbatim(repo_root: Path) -> None:
    text = (repo_root / "flows" / "riskgate-delivery.yml").read_text(encoding="utf-8")

    exported = validator.export_definition(text)
    assert exported.startswith('version: "v1"\n')
    assert "# Modify loops back to the planner" in exported
    assert yaml.safe_load(exported) == yaml.safe_load(text)["definition"]


def test_export_falls_back_to_a_yaml_dump() -> None:
    definition = minimal_definition()
    definition["prompts"][0]["prompt_template"]["system"] = "Line one.\nYour final answer is done.\n"
    text = yaml.safe_dump({"name": "Sample", "definition": definition}, default_flow_style=True)

    exported = validator.export_definition(text)
    assert yaml.safe_load(exported) == definition
    assert "system: |\n" in exported
    assert '"Exit code: 0\\ngo"' in exported


def test_export_rejects_files_without_a_definition() -> None:
    with pytest.raises(ValueError, match="no top-level `definition`"):
        validator.export_definition("name: x\n")


def test_export_flow_cli(repo_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    flow_file = repo_root / "flows" / "riskgate-incident.yml"

    assert exporter.main([str(flow_file)]) == 0
    assert (
        yaml.safe_load(capsys.readouterr().out)
        == yaml.safe_load(flow_file.read_text(encoding="utf-8"))["definition"]
    )

    (tmp_path / "agent.yml").write_text("name: x\n", encoding="utf-8")
    assert exporter.main([str(tmp_path / "agent.yml")]) == 1
    assert "no top-level `definition`" in capsys.readouterr().err
