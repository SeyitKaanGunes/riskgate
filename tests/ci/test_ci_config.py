from __future__ import annotations

import json
import textwrap
from pathlib import Path
from types import ModuleType

import pytest
import yaml
from jsonschema import Draft7Validator

from riskgate.pipeline_gen import render_child_pipeline

REPO_ROOT = Path(__file__).resolve().parents[2]
SCHEMA = REPO_ROOT / "tools" / "schemas" / "gitlab-ci.json"


@pytest.fixture(scope="module")
def validator() -> Draft7Validator:
    return Draft7Validator(json.loads(SCHEMA.read_text(encoding="utf-8")))


def check(validate_ci: ModuleType, root: Path, text: str, files: dict[str, str] | None = None) -> list[str]:
    """Write a configuration (and extra files) under ``root`` and run the semantic checks on it."""
    for name, content in {".gitlab-ci.yml": text, **(files or {})}.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(content), encoding="utf-8", newline="\n")
    problems = validate_ci.Problems()
    config = validate_ci.load_config(Path(".gitlab-ci.yml"), root, problems)
    validate_ci.check_config(config, root, problems)
    return problems.items


# --------------------------------------------------------------------------- the repository


def test_repository_ci_configuration_is_valid(validate_ci: ModuleType) -> None:
    assert validate_ci.validate_repository(REPO_ROOT, SCHEMA) == []


def test_main_reports_success(validate_ci: ModuleType, capsys: pytest.CaptureFixture[str]) -> None:
    assert validate_ci.main(["--root", str(REPO_ROOT)]) == 0
    assert "ci:validate: OK" in capsys.readouterr().out


def test_vendored_schema_is_the_gitlab_ci_schema() -> None:
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))

    assert schema["$id"] == "https://gitlab.com/.gitlab-ci.yml"
    assert "mirror" in json.dumps(schema)  # trigger:strategy mirror (GitLab 18.2+)


@pytest.mark.parametrize("mode", ["auto", "manual", "manual_all", "skipped"])
def test_sample_child_pipelines_match_the_schema(
    validate_ci: ModuleType, validator: Draft7Validator, mode: str
) -> None:
    document = validate_ci.parse_yaml(render_child_pipeline(validate_ci.SAMPLE_PLANS[mode]))

    assert list(validator.iter_errors(document)) == []


def test_workflow_admits_merge_requests_main_and_schedules_only(validate_ci: ModuleType) -> None:
    rules = validate_ci.parse_yaml((REPO_ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8"))["workflow"][
        "rules"
    ]
    admitted = [rule["if"] for rule in rules if rule.get("when") != "never"]
    rejected = [rule["if"] for rule in rules if rule.get("when") == "never"]

    assert admitted == [
        '$CI_PIPELINE_SOURCE == "merge_request_event"',
        '$CI_PIPELINE_SOURCE == "schedule"',
        "$CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH",
    ]
    assert rejected == ['$CI_PIPELINE_SOURCE == "duo_workflow"', "$CI_COMMIT_TAG"]


def test_jobs_other_components_depend_on_exist(validate_ci: ModuleType) -> None:
    problems = validate_ci.Problems()
    config = validate_ci.load_config(Path(".gitlab-ci.yml"), REPO_ROOT, problems)
    jobs = validate_ci.resolved_jobs(config, problems)

    for name in (
        "test",
        "sbom:image",
        "riskgate:gate",
        "config:export",
        "rollout:plan",
        "rollout:production",
    ):
        assert name in jobs
    assert jobs["rollout:production"].body["trigger"]["strategy"] == "mirror"
    assert jobs["riskgate:gate"].body["id_tokens"] == {"RISKGATE_ID_TOKEN": {"aud": "riskgate"}}
    assert jobs["build:image"].body["id_tokens"] == {"SIGSTORE_ID_TOKEN": {"aud": "sigstore"}}
    assert set(jobs["deploy:staging"].body["id_tokens"]) == {"RISKGATE_ID_TOKEN", "RISKGATE_GCP_ID_TOKEN"}
    assert problems.items == []


# --------------------------------------------------------------------------- semantic checks


def test_a_minimal_valid_configuration_passes(validate_ci: ModuleType, tmp_path: Path) -> None:
    text = """
        stages: [build, test]
        build:
          stage: build
          image: python:3.12-slim
          script: [echo build]
        test:
          stage: test
          image: python:3.12-slim
          needs: [build]
          script: [echo test]
    """
    assert check(validate_ci, tmp_path, text) == []


def test_needs_must_name_existing_jobs(validate_ci: ModuleType, tmp_path: Path) -> None:
    text = """
        a:
          image: alpine:3.24
          needs: [missing, {job: template-job, optional: true}]
          script: [echo]
    """
    problems = check(validate_ci, tmp_path, text)

    assert problems == [
        ".gitlab-ci.yml: a: needs unknown job 'missing' (use optional: true only for jobs "
        "that templates or rules may leave out)"
    ]


def test_needs_cannot_point_to_a_later_stage(validate_ci: ModuleType, tmp_path: Path) -> None:
    text = """
        stages: [first, second]
        a: {stage: first, image: alpine:3.24, needs: [b], script: [echo]}
        b: {stage: second, image: alpine:3.24, script: [echo]}
    """
    assert check(validate_ci, tmp_path, text) == [
        ".gitlab-ci.yml: a: needs 'b' from the later stage 'second'"
    ]


def test_stages_must_be_declared(validate_ci: ModuleType, tmp_path: Path) -> None:
    text = """
        stages: [build]
        a: {stage: deploy, image: alpine:3.24, script: [echo]}
        b: {image: alpine:3.24, script: [echo]}
    """
    assert check(validate_ci, tmp_path, text) == [
        ".gitlab-ci.yml: a: stage 'deploy' is not declared in stages",
        ".gitlab-ci.yml: b: stage 'test' is not declared in stages",
    ]


def test_jobs_need_a_script_unless_a_template_defines_them(validate_ci: ModuleType, tmp_path: Path) -> None:
    assert check(validate_ci, tmp_path, "a: {stage: test}\n") == [
        ".gitlab-ci.yml: a: has no script, run or trigger"
    ]
    with_template = "include: [{template: Jobs/SAST.gitlab-ci.yml}]\nsast: {stage: test}\n"
    assert check(validate_ci, tmp_path, with_template) == []


def test_trigger_jobs_only_use_allowed_keywords(validate_ci: ModuleType, tmp_path: Path) -> None:
    text = """
        child:
          interruptible: false
          resource_group: production
          trigger: {include: [{local: child.yml}], strategy: mirror}
    """
    assert check(validate_ci, tmp_path, text, {"child.yml": "a: {script: [echo]}\n"}) == [
        ".gitlab-ci.yml: child: trigger jobs cannot use 'interruptible'"
    ]


def test_dotenv_variables_cannot_drive_rules(validate_ci: ModuleType, tmp_path: Path) -> None:
    text = """
        workflow:
          rules:
            - if: $RISKGATE_AUTONOMY == "hands-off"
        produce:
          image: alpine:3.24
          script: ["printf 'MY_FLAG=%s\\n' yes > flags.env"]
          artifacts: {reports: {dotenv: flags.env}}
        consume:
          image: alpine:3.24
          rules:
            - if: $MY_FLAG == "yes" && $CI_COMMIT_BRANCH
          script: [echo]
    """
    assert check(validate_ci, tmp_path, text) == [
        ".gitlab-ci.yml: consume: rules:if reads MY_FLAG, which only a dotenv report sets",
        ".gitlab-ci.yml: workflow: rules:if reads RISKGATE_AUTONOMY, which only a dotenv report sets",
    ]


@pytest.mark.parametrize(
    ("image", "problem"),
    [
        ("python:latest", "uses the latest tag"),
        ("python", "has no tag"),
        ("registry.example.com:5000/team/tool", "has no tag"),
        ("$UNDEFINED_IMAGE", "uses a variable that the YAML does not define"),
    ],
)
def test_images_must_be_pinned(validate_ci: ModuleType, tmp_path: Path, image: str, problem: str) -> None:
    problems = check(validate_ci, tmp_path, f"a: {{image: '{image}', script: [echo]}}\n")

    assert len(problems) == 1
    assert problem in problems[0]


@pytest.mark.parametrize(
    "image",
    [
        "python:3.12-slim",
        "registry.example.com:5000/team/tool:1.2",
        "alpine@sha256:" + "0" * 64,
        "$TOOL_IMAGE",
    ],
)
def test_pinned_images_pass(validate_ci: ModuleType, tmp_path: Path, image: str) -> None:
    text = f"variables: {{TOOL_IMAGE: 'docker:29.9-cli'}}\na: {{image: '{image}', script: [echo]}}\n"

    assert check(validate_ci, tmp_path, text) == []


def test_services_are_checked_too(validate_ci: ModuleType, tmp_path: Path) -> None:
    text = "a: {image: docker:29.9-cli, services: [{name: 'docker:dind'}, docker:latest], script: [echo]}\n"

    assert check(validate_ci, tmp_path, text) == [
        ".gitlab-ci.yml: a: image 'docker:latest' uses the latest tag (pin a version)"
    ]


def test_ci_scripts_must_exist(validate_ci: ModuleType, tmp_path: Path) -> None:
    text = "a: {image: alpine:3.24, script: ['sh scripts/ci/present.sh', 'sh scripts/ci/absent.sh x']}\n"
    files = {"scripts/ci/present.sh": "#!/bin/sh\n"}

    assert check(validate_ci, tmp_path, text, files) == [
        ".gitlab-ci.yml: a: runs scripts/ci/absent.sh, which does not exist"
    ]


def test_references_extends_and_includes_must_resolve(validate_ci: ModuleType, tmp_path: Path) -> None:
    text = """
        include: [{local: ci/base.yml}, {local: ci/missing.yml}]
        a:
          extends: [.base, .nowhere]
          script:
            - !reference [.base, before_script]
            - !reference [.base, nothing]
    """
    files = {"ci/base.yml": ".base:\n  image: alpine:3.24\n  before_script: [echo base]\n"}

    assert check(validate_ci, tmp_path, text, files) == [
        ".gitlab-ci.yml: include: local file 'ci/missing.yml' does not exist",
        ".gitlab-ci.yml: a: extends unknown job '.nowhere'",
        ".gitlab-ci.yml: a.script: !reference to a missing key .base/nothing",
    ]


def test_extends_merges_like_gitlab(validate_ci: ModuleType, tmp_path: Path) -> None:
    (tmp_path / ".gitlab-ci.yml").write_text(
        textwrap.dedent(
            """
            .one: {variables: {A: "1", B: "1"}, script: [one], tags: [x]}
            .two: {variables: {B: "2"}, script: [two]}
            job: {extends: [.one, .two], variables: {C: "3"}}
            """
        ),
        encoding="utf-8",
    )
    problems = validate_ci.Problems()
    config = validate_ci.load_config(Path(".gitlab-ci.yml"), tmp_path, problems)

    job = validate_ci.resolve_job("job", config, problems)
    assert job == {"variables": {"A": "1", "B": "2", "C": "3"}, "script": ["two"], "tags": ["x"]}


def test_child_needs_on_the_parent_are_checked(validate_ci: ModuleType, tmp_path: Path) -> None:
    text = """
        a:
          image: alpine:3.24
          needs: [{pipeline: $PARENT_PIPELINE_ID, job: config:export}, {pipeline: $PARENT_PIPELINE_ID, job: gone}]
          script: [echo]
    """
    (tmp_path / ".gitlab-ci.yml").write_text(textwrap.dedent(text), encoding="utf-8")
    problems = validate_ci.Problems()
    config = validate_ci.load_config(Path(".gitlab-ci.yml"), tmp_path, problems)
    validate_ci.check_config(config, tmp_path, problems, parent_jobs=frozenset({"config:export"}))

    assert problems.items == [".gitlab-ci.yml: a: needs parent job 'gone', which does not exist"]


def test_schema_problems_are_reported(validate_ci: ModuleType, validator: Draft7Validator) -> None:
    problems = validate_ci.Problems()
    document = yaml.safe_load("job:\n  script: [echo]\n  when: sometimes\n")

    validate_ci.schema_problems(document, validator, "x.yml", problems)

    assert problems.items
    assert all(item.startswith("x.yml: schema: job") for item in problems.items)


def test_reference_tags_are_parsed(validate_ci: ModuleType) -> None:
    document = validate_ci.parse_yaml("a:\n  script: !reference [.b, script]\n")

    assert isinstance(document["a"]["script"], validate_ci.Reference)
    assert document["a"]["script"] == [".b", "script"]


def test_line_endings_and_shebangs(validate_ci: ModuleType, tmp_path: Path) -> None:
    scripts = tmp_path / "scripts" / "ci"
    scripts.mkdir(parents=True)
    (scripts / "good.sh").write_bytes(b"#!/bin/sh\necho ok\n")
    (scripts / "bash.sh").write_bytes(b"#!/bin/bash\necho ok\n")
    (scripts / "crlf.sh").write_bytes(b"#!/bin/sh\r\necho ok\r\n")
    (tmp_path / "ci.yml").write_bytes(b"a: 1\r\n")
    problems = validate_ci.Problems()

    validate_ci.check_shell_scripts(tmp_path, problems)
    validate_ci.check_line_endings([Path("ci.yml")], tmp_path, problems)

    assert problems.items == [
        "scripts/ci/bash.sh: must start with #!/bin/sh (POSIX sh, LF)",
        "scripts/ci/crlf.sh: must start with #!/bin/sh (POSIX sh, LF)",
        "scripts/ci/crlf.sh: uses CRLF line endings; CI runs it on Linux",
        "ci.yml: uses CRLF line endings",
    ]


# --------------------------------------------------------------------------- Dockerfile


def test_dockerfile_contract() -> None:
    text = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")

    assert text.count("\nFROM ") == 2  # builder and runtime stages
    assert "ARG PYTHON_IMAGE=python:3.12-slim" in text
    assert "--extra gcp" in text
    assert "PORT=8080" in text
    assert "\nEXPOSE 8080\n" in text
    assert "\nUSER 10001:10001\n" in text
    assert "\nHEALTHCHECK " in text and "/health" in text
    assert text.rstrip().endswith('CMD ["riskgate-ledger"]')


def test_dockerignore_keeps_the_build_context_small() -> None:
    lines = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    rules = [line for line in lines if line and not line.startswith("#")]

    assert rules[0] == "*"
    included = {rule[1:] for rule in rules if rule.startswith("!")}
    assert {"pyproject.toml", "uv.lock", "README.md", "LICENSE", "src/"} <= included
    assert not included & {"tests/", "docs/", ".venv/", ".git/", "infra/"}
