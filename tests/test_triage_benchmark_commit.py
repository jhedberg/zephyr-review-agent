# SPDX-FileCopyrightText: Copyright (c) 2026 Silicon Laboratories Inc.
# SPDX-License-Identifier: Apache-2.0

"""The benchmark sets the commit a triage names against blame, and lists where the two differ."""

from __future__ import annotations

import subprocess

from zephyr_reviewer.triage import benchmark as tb


def _entry(number: int, culprits: list[str], body: str = "b") -> tb.Entry:
    return tb.Entry(number, "t", body, [], "", [], number + 1, "f" * 40, "e" * 40, ["drivers/foo.c"], culprits)


def _repo(tmp_path):
    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(tmp_path), *args], capture_output=True, text=True, check=True).stdout

    git("init", "-q", "-b", "main")
    git("config", "user.email", "dev@example.com")
    git("config", "user.name", "Dev")
    git("config", "commit.gpgsign", "false")  # whatever the machine's own configuration signs
    return git


def _record(commit: str) -> dict:
    cause = {"file": "drivers/foo.c", "line": 3}
    return {"triage": {"verdict": "confirmed", "cause": cause, "culprit": {"commit": commit} if commit else None}}


def test_a_commit_that_blame_does_not_name_is_listed_not_counted_as_wrong():
    same, other, none, unknown = "a" * 40, "b" * 40, "", "c" * 40
    scores = [
        tb.score(_entry(1, [same]), _record(same)),
        tb.score(_entry(2, ["d" * 40, "e" * 40]), _record(other)),
        tb.score(_entry(3, [same]), _record(none)),
        tb.score(_entry(4, []), _record(unknown)),  # blame names nothing: not compared
    ]
    r = tb.report(scores)
    assert (r["culprit_known"], r["culprit_named"], r["culprit_hit_of_named_pct"]) == (3, 2, 50.0)
    assert r["culprit_differs"] == [{"issue": 2, "named": other, "blamed": ["d" * 40, "e" * 40]}]
    text = tb.render(r)
    assert "named in 2 of 3 where blame of the fix's removed lines names one; the same commit in 50.0%" in text
    assert "another commit than blame names in 1; blame also lands on commits that moved or" in text
    assert "  #2: named bbbbbbbbbbbb; blame: dddddddddddd; eeeeeeeeeeee" in text
    assert "right in" not in text and "0 of the named ones are given in the report itself" in text
    # A report that gives the commit itself is counted apart: the triage did not find that one.
    told = tb.score(_entry(5, [same], body=f"Bisected to {same[:10]}, the parent is fine."), _record(same))
    assert told["culprit_in_report"] and not scores[0]["culprit_in_report"]
    assert tb.report([*scores, told])["culprit_in_report"] == 1
    # Scores that were saved before the commits were kept have nothing to list.
    old = [{k: v for k, v in s.items() if k not in ("culprit", "blamed", "culprit_in_report")} for s in scores]
    assert tb.report(old)["culprit_differs"] == [] and "another commit than blame" not in tb.render(tb.report(old))
    # Where the two agree everywhere there is nothing to list.
    agreed = tb.render(tb.report(scores[:1]))
    assert "another commit than blame" not in agreed and "the same commit in 100.0%" in agreed


def test_the_listed_commits_are_described_from_the_repository(tmp_path):
    git = _repo(tmp_path)
    shas = []
    for subject in ("drivers: foo: add the transfer", "style: sort the nodes", "drivers: foo: add recovery"):
        (tmp_path / "f.c").write_text(subject)
        git("add", "f.c")
        git("commit", "-q", "-m", subject)
        shas.append(git("rev-parse", "HEAD").strip())
    feature, sort, later = shas
    differ = [
        {"issue": 5, "named": feature, "blamed": [sort]},
        {"issue": 6, "named": later, "blamed": [feature, sort]},
        {"issue": 7, "named": sort, "blamed": [feature, later]},  # between the two: no order to state
        {"issue": 8, "named": "0" * 40, "blamed": [sort]},  # not in this clone: listed by its id, no order
    ]
    tb.describe_differing(differ, str(tmp_path))
    assert differ[0]["named_as"].endswith("drivers: foo: add the transfer") and differ[0]["named_as"][:7] in feature
    assert differ[0]["blamed_as"][0].endswith("style: sort the nodes")
    assert differ[0]["order"] == "older than what blame names"
    assert differ[1]["order"] == "newer than what blame names" and "order" not in differ[2]
    assert differ[3]["named_as"] == "0" * 12 and "order" not in differ[3]
    line = tb._differing(differ)[1]
    assert line.startswith("  #5: named ") and "(older than what blame names); blame: " in line
    assert "drivers: foo: add the transfer" in line and "style: sort the nodes" in line


def test_a_commit_of_the_fix_itself_is_not_what_a_triage_could_have_named(tmp_path):
    """A fix in two commits: the second removes a line that the first added. Blame of that line gives the
    first commit of the fix, which is not in the tree the issue is triaged against."""
    git = _repo(tmp_path)

    def commit(text: str, subject: str) -> str:
        (tmp_path / "f.c").write_text(text)
        git("add", "f.c")
        git("commit", "-q", "-m", subject)
        return git("rev-parse", "HEAD").strip()

    culprit = commit("int a;\nint bug;\nint z;\n", "drivers: foo: add it")
    before = commit("int a;\nint bug;\nint z;\nint more;\n", "drivers: foo: more")
    first = commit("int a;\nint half;\nint z;\nint more;\n", "drivers: foo: fix, part one")
    last = commit("int a;\nint whole;\nint z;\nint more;\n", "drivers: foo: fix, part two")
    node = {
        "number": 9,
        "title": "t",
        "body": "b",
        "closedByPullRequestsReferences": {
            "nodes": [
                {
                    "number": 10,
                    "merged": True,
                    "mergeCommit": {"oid": last},
                    "commits": {"totalCount": 2},
                    "files": {"nodes": [{"path": "f.c"}]},
                }
            ]
        },
    }
    e = tb.entry_from(node, str(tmp_path))
    assert e.before == before
    assert e.culprits == [culprit] and first not in e.culprits
