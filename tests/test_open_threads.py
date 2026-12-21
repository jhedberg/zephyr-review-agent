# SPDX-FileCopyrightText: Copyright (c) 2026 Silicon Laboratories Inc.
# SPDX-License-Identifier: Apache-2.0
"""A verified finding that states what a reviewer's open inline thread states gets no comment of its own."""

from __future__ import annotations

import json

import httpx

from tests.test_pipeline import StageRouter, _run_with
from zephyr_reviewer.review.discussion import Comment, Discussion
from zephyr_reviewer.review.github_api import PullRequest
from zephyr_reviewer.review.pipeline import (
    SUBMIT_VERIFICATION_TOOL,
    make_verification_parser,
    named_thread,
    verification_message,
    verification_tool,
)
from zephyr_reviewer.review.render import inline_comments, render_comment
from zephyr_reviewer.review.schema import Review, parse_review

FOO = "drivers/i2c/i2c_foo.c"
THREADS = {
    "T1": {"author": "rev", "who": "@rev (maintainer)", "date": "2026-01-02", "file": FOO, "line": 18}
    | {"url": "https://example.test/r1?a=1&b=2"},
    "T2": {"author": "other", "who": "@other (external)", "date": "2026-01-03", "file": "drivers/i2c/Kconfig"}
    | {"line": 20, "url": ""},
}


def _inline(cid: int, author: str, line: int, known: bool = True, **kw) -> Comment:
    return Comment(
        "inline",
        author,
        f"2026-01-0{cid}",
        f"point {cid}",
        path=FOO,
        line=line,
        id=cid,
        thread_id=f"PRRT_{cid}" if known else "",
        **kw,
    )


def test_only_a_reviewers_thread_that_is_known_to_be_open_on_present_code_counts():
    comments = [
        _inline(1, "rev", 17),
        _inline(2, "author", 17, in_reply_to=1),
        _inline(3, "rev", 30, resolved=True),
        _inline(4, "rev", 40, outdated=True),
        _inline(5, "author", 50),
        _inline(6, "ci-bot", 60, is_bot=True),
        _inline(7, "other", 70),
        _inline(8, "rev", 80, known=False),  # the state of its thread was not reported
        _inline(9, "unknown", 90),
    ]
    # Copilot's review is a reviewer; any other automation is not, and neither is a withheld comment.
    copilot = [_inline(1, "Copilot", 17, is_bot=True), _inline(2, "Copilot", 20, is_bot=True, withheld=True)]
    by_tools = Discussion(inline=[*copilot, _inline(3, "ci-bot", 60, is_bot=True)], resolution_known=True)
    assert [c.id for c in by_tools.open_points()] == [1]
    d = Discussion(inline=comments, resolution_known=True, pr_author="author")
    assert [c.id for c in d.open_points()] == [1, 7]
    assert d.open_threads() == {
        "T1": {"author": "rev", "who": "@rev (unknown)", "date": "2026-01-01", "file": FOO, "line": 17, "url": ""},
        "T2": {"author": "other", "who": "@other (unknown)", "date": "2026-01-07", "file": FOO, "line": 70, "url": ""},
    }
    assert list(d.open_threads(limit=1)) == ["T1"]


def _finding(**kw) -> dict:
    return {
        "file": FOO,
        "line": 1,
        "severity": "medium",
        "category": "bug",
        "title": "t",
        "problem": "p",
        "trigger": "x",
        "impact": "y",
        "recommendation": "r",
        "evidence": "e",
        "confidence": "high",
        **kw,
    }


def test_a_label_is_taken_only_for_an_offered_thread_in_the_findings_file_and_never_refused():
    parse = make_verification_parser({"C1", "C2", "C3"}, set(), THREADS)
    out, errors = parse(
        {
            "findings": [
                {**_finding(), "source_ids": ["C1"], "thread": "[T1]"},
                {**_finding(), "source_ids": ["C2"], "thread": "T7"},
            ],
            "dismissed": [],
            "hard_cases": [{"source_ids": ["C3"], "question": "q", "severity_hint": "low", "thread": "T2"}],
        }
    )
    assert not errors
    assert [f["thread"] for f in out.findings] == ["T1", ""]
    assert out.hard_cases[0].thread == "T2"
    # The file is the final finding's, as the diff has it.
    review, _ = parse_review(
        {"summary": "s", "verdict": "comment", "findings": [_finding(file="b/" + FOO)]}, {FOO: {1}}
    )
    (finding,) = review.findings
    assert finding.inline and named_thread("T1", finding, THREADS) == "T1"
    assert named_thread("T2", finding, THREADS) == "" and named_thread("T7", finding, THREADS) == ""
    finding.on_file = True
    finding.leave_to(THREADS["T1"])
    assert not finding.inline and not finding.on_file


def _tools(request: dict) -> dict:
    return request["tools"][-1]["function"]["parameters"]["properties"]


def test_threads_reach_verification_only_when_there_are_any():
    assert verification_tool(False) is SUBMIT_VERIFICATION_TOOL
    offered = verification_tool(True)["function"]["parameters"]["properties"]
    plain = SUBMIT_VERIFICATION_TOOL["function"]["parameters"]["properties"]
    for name in ("findings", "hard_cases"):
        assert "thread" in offered[name]["items"]["properties"]
        assert "thread" not in plain[name]["items"]["properties"]
    with_threads = verification_message("opening", [], [], ["logic"], open_threads=THREADS)
    assert "## Open review threads (2)" in with_threads
    assert f"- T1: {FOO}:18 @rev (maintainer) (2026-01-02)" in with_threads
    assert "Open review threads" not in verification_message("opening", [], [], ["logic"])


class Labelling(StageRouter):
    """The scripted verification, with a thread named for the concerns given."""

    def __init__(self, labels: dict[str, str], prefix: str = ""):
        super().__init__(verification_first_attempt_bad=False)
        self.labels = labels
        self.prefix = prefix  # of the path in a finding, as a model copies it from a diff header

    def handler(self, request: httpx.Request) -> httpx.Response:
        response = super().handler(request)
        if "submit_verification" not in {t["function"]["name"] for t in json.loads(request.content)["tools"]}:
            return response
        data = response.json()
        call = data["choices"][0]["message"]["tool_calls"][0]["function"]
        args = json.loads(call["arguments"])
        for item in args["findings"] + args["hard_cases"]:
            if item["source_ids"][0] in self.labels:
                item["thread"] = self.labels[item["source_ids"][0]]
                if "file" in item:
                    item["file"] = self.prefix + item["file"]
        call["arguments"] = json.dumps(args)
        return httpx.Response(200, json=data)


def _weight(review: Review) -> list:
    return [review.verdict, review.highest_severity(), [(f.title, f.severity, f.speculative) for f in review.findings]]


async def test_a_finding_that_restates_an_open_thread_keeps_its_weight_and_loses_its_comment(mini_repo):
    plain = await _run_with(Labelling({}), mini_repo, [], open_threads=THREADS)
    assert not any(f.thread for f in plain.review.findings)
    assert len(inline_comments(plain.review)) == 2

    # C2 is confirmed by verification, C3 by a hard case: both ways lead to the thread.
    router = Labelling({"C2": "T1", "C3": "T2"})
    logs: list[str] = []
    run = await _run_with(router, mini_repo, logs, open_threads=THREADS)
    review = run.review
    # Still findings, with the severity, the verdict and the gate of the run in which nothing was left.
    assert _weight(review) == _weight(plain.review) and review.verdict == "request_changes"
    assert [(f.thread["label"], f.thread["author"], f.thread["line"]) for f in review.findings] == [
        ("T1", "rev", 18),
        ("T2", "other", 20),
    ]
    assert inline_comments(review) == []
    assert {f["id"]: f.get("thread") for f in run.review_map["findings"]} == {"VF1": "T1", "HF2": "T2"}
    assert sum(m.startswith("left to the open review thread") for m in logs) == 2

    asked = {t["function"]["name"]: r for r in router.requests for t in r["tools"]}
    assert "## Open review threads (2)" in asked["submit_verification"]["messages"][1]["content"]
    assert "thread" in _tools(asked["submit_verification"])["findings"]["items"]["properties"]
    assert "Open review threads" not in asked["submit_concerns"]["messages"][1]["content"]
    assert f"An open review comment at {FOO}:18 states this" in asked["submit_report"]["messages"][1]["content"]

    pr = PullRequest(7, "t", "", "author", "main", mini_repo["base"], "pr", mini_repo["head"], "o/r", False)
    body = render_comment(review, run, pr, repo="o/r", tag="t", exclude_inline=True)
    assert "**Findings:** 2 · **Highest severity:** high" in body
    assert "2 finding(s) state what an open review comment already states and are left to it:" in body
    assert (
        "<details><summary><b>high</b>: Early return leaks the bus lock "
        '(<a href="https://example.test/r1?a=1&amp;b=2">comment by rev</a> '
        f"at <code>{FOO}:18</code>)</summary>" in body
    )
    assert "(comment by other at <code>drivers/i2c/Kconfig:20</code>)</summary>" in body
    # Folded, in full, and numbered on: what the summary may name goes by what is posted.
    assert "#### 1. Early return leaks the bus lock" in body and "#### 2. select of undefined" in body
    assert "#### 3." not in body
    assert "@rev" not in body and "@other" not in body
    assert Review.from_dict(review.to_dict()).findings == review.findings


async def test_the_file_decides_on_the_final_finding_with_its_path_as_the_diff_has_it(mini_repo):
    # Both name T1, a thread in the driver. C2 is a finding there, given with the "b/" of a diff header.
    # C3 ends, through its hard case, as a finding in Kconfig.
    run = await _run_with(Labelling({"C2": "T1", "C3": "T1"}, prefix="b/"), mini_repo, [], open_threads=THREADS)
    assert [(f.file, f.thread.get("label")) for f in run.review.findings] == [
        (FOO, "T1"),
        ("drivers/i2c/Kconfig", None),
    ]
    assert len(inline_comments(run.review)) == 1


async def test_without_open_threads_a_label_does_nothing(mini_repo):
    router = Labelling({"C2": "T1"})
    run = await _run_with(router, mini_repo, [])
    assert not any(f.thread for f in run.review.findings) and len(inline_comments(run.review)) == 2
    verification = next(
        r for r in router.requests if "submit_verification" in {t["function"]["name"] for t in r["tools"]}
    )
    assert "Open review threads" not in verification["messages"][1]["content"]
    assert "thread" not in _tools(verification)["findings"]["items"]["properties"]
