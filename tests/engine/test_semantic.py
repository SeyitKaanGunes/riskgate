from __future__ import annotations

import json

import pytest

from riskgate.semantic import (
    SEMANTIC_MARKER,
    SemanticVerdict,
    level_for,
    parse_semantic_note,
    render_semantic_note,
    validate_verdict,
)

VALID = {
    "score": 0.42,
    "level": "medium",
    "summary": "Adds a discount helper; arithmetic is integer-only.",
    "concerns": [{"area": "src/shop/cart.py", "severity": "low", "detail": "No upper bound test for 100%."}],
    "release_note": "Carts can apply whole-percent discounts.",
    "change_type": "feature",
}


def test_validate_full_verdict() -> None:
    verdict = validate_verdict({**VALID, "sha": "abc123", "mr_iid": "12"})
    assert verdict == SemanticVerdict(
        score=0.42,
        level="medium",
        summary=VALID["summary"],
        concerns=VALID["concerns"],
        release_note=VALID["release_note"],
        change_type="feature",
        sha="abc123",
        mr_iid=12,
    )


@pytest.mark.parametrize(
    ("score", "clamped"), [(-0.2, 0.0), (1.7, 1.0), (35, 1.0), (0, 0.0), (0.33333, 0.333)]
)
def test_score_is_clamped_and_rounded(score: float, clamped: float) -> None:
    assert validate_verdict({"score": score}).score == clamped


@pytest.mark.parametrize(
    ("score", "level"), [(0.0, "low"), (0.29, "low"), (0.3, "medium"), (0.69, "medium"), (0.7, "high")]
)
def test_level_is_derived_when_missing_or_invalid(score: float, level: str) -> None:
    assert level_for(score) == level
    assert validate_verdict({"score": score}).level == level
    assert validate_verdict({"score": score, "level": "catastrophic"}).level == level


def test_explicit_level_is_kept() -> None:
    assert validate_verdict({"score": 0.1, "level": "high"}).level == "high"


def test_lenient_normalization() -> None:
    verdict = validate_verdict(
        {
            "score": 0.5,
            "summary": 42,
            "concerns": [{"area": "x", "severity": "critical", "detail": "d"}, "junk", {"detail": 3}],
            "change_type": "rewrite",
            "sha": "  ",
            "mr_iid": True,
            "release_note": "  trimmed  ",
        }
    )
    assert verdict.summary == ""
    assert verdict.concerns == [
        {"area": "x", "severity": "medium", "detail": "d"},
        {"area": "", "severity": "medium", "detail": ""},
    ]
    assert verdict.change_type == "chore"
    assert verdict.sha is None
    assert verdict.mr_iid is None
    assert verdict.release_note == "trimmed"


def test_long_text_and_many_concerns_are_capped() -> None:
    verdict = validate_verdict({"score": 0.5, "summary": "x" * 5000, "concerns": [{"area": "a"}] * 50})
    assert len(verdict.summary) == 2000
    assert len(verdict.concerns) == 20


@pytest.mark.parametrize(
    "obj",
    [
        {},
        {"score": None},
        {"score": "0.4"},
        {"score": True},
        {"score": float("nan")},
        {"score": float("inf")},
        [0.4],
        "x",
    ],
)
def test_unusable_verdicts(obj: object) -> None:
    with pytest.raises(ValueError):
        validate_verdict(obj)  # type: ignore[arg-type]


def test_render_and_parse_round_trip() -> None:
    verdict = validate_verdict({**VALID, "sha": "deadbeef", "mr_iid": 7})
    note = render_semantic_note(verdict)
    assert note.splitlines()[0] == SEMANTIC_MARKER
    assert "### RiskGate semantic review · risk 0.42 (medium)" in note
    assert "```json riskgate-semantic" in note
    assert parse_semantic_note(note) == verdict


def test_parse_accepts_crlf_and_whitespace() -> None:
    note = render_semantic_note(validate_verdict(VALID)).replace("\n", "\r\n")
    note = note.replace("```json riskgate-semantic", "```json   riskgate-semantic  ")
    assert parse_semantic_note("intro text\r\n" + note) == validate_verdict(VALID)


def test_backticks_cannot_break_the_fence() -> None:
    verdict = validate_verdict({**VALID, "summary": "use ``` fences ``` carefully", "release_note": "`code`"})
    note = render_semantic_note(verdict)
    block = note.split("```json riskgate-semantic\n", 1)[1]
    assert "```" not in block.rsplit("```", 1)[0]
    assert parse_semantic_note(note) == verdict


def test_agent_text_cannot_open_a_fake_block() -> None:
    verdict = validate_verdict({**VALID, "summary": "```json riskgate-semantic"})
    note = render_semantic_note(verdict)
    assert note.count("```json riskgate-semantic") == 1
    assert parse_semantic_note(note) == verdict


@pytest.mark.parametrize(
    "body",
    [
        "",
        "no block here",
        '```json riskgate\n{"score": 0.1}\n```',
        "```json riskgate-semantic\n{not json}\n```",
        '```json riskgate-semantic\n{"summary": "no score"}\n```',
    ],
)
def test_parse_returns_none_for_missing_or_invalid_blocks(body: str) -> None:
    assert parse_semantic_note(body) is None


def test_to_dict_is_json_serializable() -> None:
    verdict = validate_verdict(VALID)
    assert json.loads(json.dumps(verdict.to_dict()))["score"] == 0.42
