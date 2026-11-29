# SPDX-FileCopyrightText: Copyright (c) 2026 Silicon Laboratories Inc.
# SPDX-License-Identifier: Apache-2.0

"""A suggested patch is posted as a diff only when it applies to the commit it was written against."""

from __future__ import annotations

import subprocess
from types import SimpleNamespace

from zephyr_reviewer.intel.repo import GitRepo
from zephyr_reviewer.triage.decide import Proposal, check_patch
from zephyr_reviewer.triage.render import PATCH_NOTES, render_comment
from zephyr_reviewer.triage.schema import MAX_PATCH_CHARS, Cause, Triage, parse_triage

SOURCE = "int xfer(void)\n{\n\tint ret = send();\n\n\tif (ret < 0) {\n\t\treturn ret;\n\t}\n\tgive();\n\treturn 0;\n}\n"
# The lines are right and the counts in the hunk header are not, as a model writes them.
FITS = """--- a/drivers/foo.c
+++ b/drivers/foo.c
@@ -5,2 +5,3 @@ int xfer(void)
 \tif (ret < 0) {
+\t\tgive();
 \t\treturn ret;
 \t}
"""
# Written against code that is not there.
MISSES = FITS.replace("\tif (ret < 0) {", "\tif (ret != 0) {")
# No context at all, as a model also writes them: taken at the lines it names, which must be what it removes.
BARE = """--- a/drivers/foo.c
+++ b/drivers/foo.c
@@ -8,1 +8,1 @@
-\tgive();
+\tgive_all();
"""


def _repo(tmp_path) -> GitRepo:
    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(tmp_path), *args], capture_output=True, check=True)

    git("init", "-q", "-b", "main")
    git("config", "user.email", "dev@example.com")
    git("config", "user.name", "Dev")
    git("config", "commit.gpgsign", "false")  # whatever the machine's own configuration signs
    (tmp_path / "drivers").mkdir()
    (tmp_path / "drivers" / "foo.c").write_text(SOURCE)
    git("add", "drivers/foo.c")
    git("commit", "-q", "-m", "drivers: foo: add the transfer")
    return GitRepo(str(tmp_path), "HEAD")


def _triage(patch: str) -> Triage:
    cause = Cause(file="drivers/foo.c", line=6, title="t", explanation="The lock is not released on the error path.")
    return Triage(
        verdict="confirmed", summary="s", confidence="high", cause=cause, fix="Release it first.", patch=patch
    )


def test_a_patch_is_checked_against_the_commit_without_touching_the_tree(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    # Work in progress in the checkout, staged and unstaged, that the check must leave alone.
    (tmp_path / "drivers" / "foo.c").write_text(SOURCE + "/* staged */\n")
    subprocess.run(["git", "-C", str(tmp_path), "add", "drivers/foo.c"], check=True)
    (tmp_path / "drivers" / "foo.c").write_text(SOURCE + "/* staged */\n/* not staged */\n")
    before = [
        subprocess.run(["git", "-C", str(tmp_path), *args], capture_output=True, text=True).stdout
        for args in (["diff", "--cached"], ["diff"], ["status", "--porcelain"])
    ]
    assert "/* staged */" in before[0] and "/* not staged */" in before[1]

    assert repo.patch_applies(FITS) is True  # against the commit, not against the work in progress
    assert repo.patch_applies(BARE) is True
    assert repo.patch_applies(MISSES) is False
    assert repo.patch_applies(BARE.replace("-\tgive();", "-\tgone();")) is False
    assert repo.patch_applies(FITS.replace("drivers/foo.c", "drivers/gone.c")) is False
    assert repo.patch_applies(FITS.replace("a/drivers/foo.c", "a/../outside.c").replace("b/drivers", "b/../x")) is False
    assert repo.patch_applies("") is None and repo.patch_applies("  \n") is None
    # The repository checked is the one the object was made for, whatever the environment names.
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "elsewhere.git"))
    monkeypatch.setenv("GIT_INDEX_FILE", str(tmp_path / "elsewhere.index"))
    assert repo.patch_applies(FITS) is True
    monkeypatch.delenv("GIT_DIR")
    monkeypatch.delenv("GIT_INDEX_FILE")

    after = [
        subprocess.run(["git", "-C", str(tmp_path), *args], capture_output=True, text=True).stdout
        for args in (["diff", "--cached"], ["diff"], ["status", "--porcelain"])
    ]
    assert after == before and not (tmp_path / "elsewhere.index").exists()


def test_a_patch_that_does_not_match_is_kept_and_not_posted(tmp_path):
    intel = SimpleNamespace(head=_repo(tmp_path))
    fits, misses, none = _triage(FITS), _triage(MISSES), _triage("")
    for t in (fits, misses, none):
        check_patch(t, intel)
    assert (fits.patch_applies, misses.patch_applies, none.patch_applies) == (True, False, None)
    assert misses.patch == MISSES and misses.to_dict()["patch_applies"] is False  # still in the run's record

    shown = render_comment(fits, Proposal(), "a" * 40)
    assert "```diff\n--- a/drivers/foo.c" in shown and PATCH_NOTES[True] in shown
    assert "The lines of the patch match the analysed commit. It was not built or tested." in shown

    held = render_comment(misses, Proposal(), "a" * 40)
    assert "### Suggested fix" in held and "Release it first." in held  # what to change is still said
    assert "```diff" not in held and "<sub>The" not in held.split("### Suggested fix")[1].split("---")[0]

    # A run that could not check says so instead of claiming it.
    unchecked = _triage(FITS)
    body = render_comment(unchecked, Proposal(), "a" * 40)
    assert "```diff" in body and PATCH_NOTES[None] in body and PATCH_NOTES[True] not in body
    assert "<sub>The lines" not in render_comment(none, Proposal(), "a" * 40)


def test_the_patch_is_posted_as_it_was_checked(tmp_path):
    """A patch to documentation holds code fences of its own. It is posted unchanged inside a longer one;
    rewriting its backticks would post a patch that is not the one that was checked."""
    readme = "--- a/README.rst\n+++ b/README.rst\n@@ -1,1 +1,3 @@\n Build:\n+```\n+west build\n"
    t = _triage(readme)
    t.patch_applies = True
    body = render_comment(t, Proposal(), "a" * 40)
    assert "````diff\n" + readme + "\n````\n" in body and "'''" not in body


def test_a_patch_that_was_cut_off_is_no_patch():
    def submit(patch: str) -> Triage:
        args = {"verdict": "cannot_confirm", "summary": "s", "fix": {"description": "d", "patch": patch}}
        triage, errors = parse_triage(args, lambda path: True, lambda rev: rev)
        assert not errors
        return triage

    assert submit(FITS).patch == FITS.strip()
    assert submit("x" * MAX_PATCH_CHARS).patch == "x" * MAX_PATCH_CHARS
    assert submit("x" * (MAX_PATCH_CHARS + 1)).patch == ""  # not the first 6000 characters of it
