from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from riskgate.diffutil import DiffError, FileChange, git_diff, parse_unified_diff

from .helpers import load_diff


def _by_path(changes: list[FileChange]) -> dict[str, FileChange]:
    return {change.path: change for change in changes}


# --------------------------------------------------------------------------- real git output


def test_edge_cases_fixture_statuses_and_paths() -> None:
    changes = _by_path(load_diff("edge_cases"))
    assert {path: change.status for path, change in changes.items()} == {
        "db/schema.sql": "modified",
        "docs/assets/logo.png": "added",
        "docs/café notes.md": "added",
        "docs/long.md": "modified",
        "docs/new name.md": "renamed",
        "scripts/run.sh": "modified",
        "src/shop/basket.py": "renamed",
        "uv.lock": "deleted",
    }


def test_header_line_inside_hunk_is_content() -> None:
    schema = _by_path(load_diff("edge_cases"))["db/schema.sql"]
    assert schema.removed == ["-- orders table"]
    assert schema.added == []


def test_binary_file() -> None:
    logo = _by_path(load_diff("edge_cases"))["docs/assets/logo.png"]
    assert logo.binary
    assert logo.added == [] and logo.removed == []
    assert logo.old_path is None


def test_quoted_unicode_path_and_no_newline_marker() -> None:
    notes = _by_path(load_diff("edge_cases"))["docs/café notes.md"]
    assert notes.added == ["Bonjour", "no trailing newline"]
    assert notes.removed == []


def test_multiple_hunks() -> None:
    long = _by_path(load_diff("edge_cases"))["docs/long.md"]
    assert long.removed == ["line 3", "line 36"]
    assert long.added == ["line 3 changed", "line 36 changed"]


def test_renames() -> None:
    changes = _by_path(load_diff("edge_cases"))
    pure = changes["docs/new name.md"]
    assert pure.old_path == "docs/old name.md"
    assert pure.added == [] and pure.removed == []
    assert pure.touched_paths == ["docs/new name.md", "docs/old name.md"]
    edited = changes["src/shop/basket.py"]
    assert edited.old_path == "src/shop/cart.py"
    assert edited.removed == ['"""Shopping cart totals."""']
    assert edited.added == ['"""Basket totals (renamed from cart)."""']


def test_mode_change_and_deletion() -> None:
    changes = _by_path(load_diff("edge_cases"))
    assert changes["scripts/run.sh"].added == [] and changes["scripts/run.sh"].removed == []
    deleted = changes["uv.lock"]
    assert deleted.old_path is None
    assert deleted.touched_paths == ["uv.lock"]
    assert deleted.removed == ["version = 1", "", "[[package]]", 'name = "httpx"', 'version = "0.28.1"']


def test_new_file() -> None:
    settings = _by_path(load_diff("secret"))["src/shop/settings.py"]
    assert settings.status == "added"
    assert settings.added == ['PAYMENT_API_KEY = "replace-me-fixture-value"', 'REGION = "us-central1"']


# --------------------------------------------------------------------------- synthetic edge cases


def test_crlf_diff_matches_lf_diff() -> None:
    text = (Path(__file__).parent / "fixtures" / "diffs" / "edge_cases.diff").read_text(encoding="utf-8")
    assert parse_unified_diff(text.replace("\n", "\r\n")) == parse_unified_diff(text)


def test_crlf_content_lines_are_stripped() -> None:
    diff = (
        "diff --git a/w.bat b/w.bat\r\n--- a/w.bat\r\n+++ b/w.bat\r\n@@ -1 +1 @@\r\n-echo off\r\n+echo on\r\n"
    )
    [change] = parse_unified_diff(diff)
    assert change.removed == ["echo off"]
    assert change.added == ["echo on"]


def test_quoted_paths_with_spaces_on_both_sides() -> None:
    diff = (
        'diff --git "a/docs/my notes.md" "b/docs/my notes.md"\n'
        "index 1111111..2222222 100644\n"
        '--- "a/docs/my notes.md"\n'
        '+++ "b/docs/my notes.md"\n'
        "@@ -1 +1 @@\n"
        "-old\n"
        "+new\n"
    )
    [change] = parse_unified_diff(diff)
    assert change.path == "docs/my notes.md"
    assert change.status == "modified"


def test_unquoted_spaces_in_header_and_tab_suffix() -> None:
    diff = (
        "diff --git a/my dir/a b.txt b/my dir/a b.txt\n"
        "--- a/my dir/a b.txt\t\n"
        "+++ b/my dir/a b.txt\t\n"
        "@@ -1,2 +1,2 @@\n"
        " keep\n"
        "-x\n"
        "+y\n"
    )
    [change] = parse_unified_diff(diff)
    assert change.path == "my dir/a b.txt"
    assert (change.added, change.removed) == (["y"], ["x"])


def test_header_only_paths_with_spaces() -> None:
    diff = "diff --git a/a b/c.bin b/a b/c.bin\nindex 1..2 100644\nBinary files a/a b/c.bin and b/a b/c.bin differ\n"
    [change] = parse_unified_diff(diff)
    assert change.path == "a b/c.bin"
    assert change.binary and change.status == "modified"


def test_quoted_old_path_with_escapes() -> None:
    diff = (
        'diff --git "a/tab\\there.txt" b/plain.txt\n'
        "similarity index 100%\n"
        'rename from "tab\\there.txt"\n'
        "rename to plain.txt\n"
    )
    [change] = parse_unified_diff(diff)
    assert change.status == "renamed"
    assert change.old_path == "tab\there.txt"
    assert change.path == "plain.txt"


def test_binary_deletion_and_git_binary_patch() -> None:
    diff = (
        "diff --git a/img.png b/img.png\n"
        "deleted file mode 100644\n"
        "index 1234567..0000000\n"
        "Binary files a/img.png and /dev/null differ\n"
        "diff --git a/new.bin b/new.bin\n"
        "new file mode 100644\n"
        "index 0000000..89abcde\n"
        "GIT binary patch\n"
        "literal 4\n"
        "LcmZQzWMT#Y01f~L\n"
        "\n"
        "literal 0\n"
        "HcmV?d00001\n"
    )
    changes = _by_path(parse_unified_diff(diff))
    assert changes["img.png"].status == "deleted" and changes["img.png"].binary
    assert changes["new.bin"].status == "added" and changes["new.bin"].binary


def test_copy_is_an_added_file_with_source() -> None:
    diff = "diff --git a/a.py b/b.py\nsimilarity index 100%\ncopy from a.py\ncopy to b.py\n"
    [change] = parse_unified_diff(diff)
    assert (change.path, change.old_path, change.status) == ("b.py", "a.py", "added")


def test_plain_unified_diff_without_git_headers() -> None:
    diff = (
        "--- config.ini\t2026-10-01 12:00:00.000000000 +0000\n"
        "+++ config.ini\t2026-10-02 12:00:00.000000000 +0000\n"
        "@@ -1,3 +1,3 @@\n"
        " [main]\n"
        "--- legacy separator\n"
        "+mode = fast\n"
        " end\n"
        "--- other.ini\n"
        "+++ other.ini\n"
        "@@ -0,0 +1 @@\n"
        "+x = 1\n"
    )
    changes = parse_unified_diff(diff)
    assert [c.path for c in changes] == ["config.ini", "other.ini"]
    assert changes[0].removed == ["-- legacy separator"]
    assert changes[0].added == ["mode = fast"]
    assert changes[1].added == ["x = 1"]


def test_hunk_without_counts_and_blank_context_lines() -> None:
    diff = "--- a/f.txt\n+++ b/f.txt\n@@ -1,3 +1,3 @@\n a\n\n-b\n+c\n"
    [change] = parse_unified_diff(diff)
    assert (change.added, change.removed) == (["c"], ["b"])
    single = parse_unified_diff("--- a/g.txt\n+++ b/g.txt\n@@ -1 +1 @@\n-x\n+y\n")
    assert (single[0].added, single[0].removed) == (["y"], ["x"])


def test_truncated_hunk_recovers_at_next_file() -> None:
    diff = (
        "diff --git a/a.txt b/a.txt\n--- a/a.txt\n+++ b/a.txt\n@@ -1,5 +1,5 @@\n-x\n+y\n"
        "diff --git a/b.txt b/b.txt\n--- a/b.txt\n+++ b/b.txt\n@@ -1 +1 @@\n-p\n+q\n"
    )
    changes = parse_unified_diff(diff)
    assert [c.path for c in changes] == ["a.txt", "b.txt"]
    assert changes[1].added == ["q"]


def test_preamble_and_empty_input_are_ignored() -> None:
    assert parse_unified_diff("") == []
    assert parse_unified_diff("From abc Mon Sep 17 00:00:00 2001\nSubject: x\n---\n 1 file changed\n") == []


# --------------------------------------------------------------------------- git_diff


def _git(repo: Path, *args: str) -> None:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.com",
    }
    subprocess.run(["git", *args], cwd=repo, env=env, check=True, capture_output=True)


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_git_diff_three_dot_with_renames(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "diff.noprefix", "true")  # git_diff must still produce a/ and b/ prefixes
    (repo / "app.py").write_text("".join(f"line {i}\n" for i in range(20)), encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True)
    _git(repo, "checkout", "-q", "-b", "feature")
    _git(repo, "mv", "app.py", "main.py")
    (repo / "docs.md").write_text("hello\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "feature")
    _git(repo, "checkout", "-q", "main")
    (repo / "unrelated.txt").write_text("main moved on\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "main moves")

    changes = _by_path(parse_unified_diff(git_diff("main", "feature", cwd=str(repo))))
    assert set(changes) == {"main.py", "docs.md"}  # three-dot: main's own commit is excluded
    assert changes["main.py"].status == "renamed" and changes["main.py"].old_path == "app.py"
    assert changes["docs.md"].added == ["hello"]
    assert git_diff(base.stdout.strip(), base.stdout.strip(), cwd=str(repo)) == ""


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_git_diff_failure_raises(tmp_path: Path) -> None:
    with pytest.raises(DiffError, match="failed with exit code"):
        git_diff("does-not-exist", "HEAD", cwd=str(tmp_path))


@pytest.mark.parametrize("ref", ["--output=/tmp/x", "", "-p"])
def test_git_diff_rejects_option_like_revisions(ref: str) -> None:
    with pytest.raises(DiffError, match="invalid git revision"):
        git_diff(ref)


def test_no_newline_marker_on_both_sides() -> None:
    diff = (
        "diff --git a/v.txt b/v.txt\n--- a/v.txt\n+++ b/v.txt\n@@ -1 +1 @@\n"
        "-old\n\\ No newline at end of file\n+new\n\\ No newline at end of file\n"
    )
    [change] = parse_unified_diff(diff)
    assert (change.added, change.removed) == (["new"], ["old"])


def test_unquoted_old_and_quoted_new_header() -> None:
    diff = (
        'diff --git a/plain.txt "b/caf\\303\\251.txt"\n'
        "similarity index 100%\n"
        "rename from plain.txt\n"
        'rename to "caf\\303\\251.txt"\n'
    )
    [change] = parse_unified_diff(diff)
    assert (change.path, change.old_path, change.status) == ("café.txt", "plain.txt", "renamed")


def test_combined_and_unknown_headers_are_ignored() -> None:
    diff = (
        "diff --cc merged.txt\n@@@ -1,1 -1,1 +1,1 @@@\n- a\n -b\n++c\n"
        "diff --git weird\n--- a/x.txt\n+++ b/x.txt\n@@ -1 +1 @@\n-1\n+2\n"
    )
    [change] = parse_unified_diff(diff)
    assert (change.path, change.added) == ("x.txt", ["2"])
