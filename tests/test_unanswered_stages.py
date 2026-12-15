# SPDX-FileCopyrightText: Copyright (c) 2026 Silicon Laboratories Inc.
# SPDX-License-Identifier: Apache-2.0
"""A review in which a hard case or the report got no answer says so in its summary comment."""

from __future__ import annotations

import json

import httpx

from tests.test_pipeline import StageRouter, _run_with
from zephyr_reviewer.review.github_api import PullRequest
from zephyr_reviewer.review.render import render_comment

NO_CHECK = "closer checks of a contested point returned no result"
NO_REPORT = "The closing stage of this review returned no result"


class FailingRouter(StageRouter):
    """A router on which every request that offers one of the tools in ``fail`` is refused."""

    def __init__(self, fail: tuple[str, ...]):
        super().__init__(verification_first_attempt_bad=False)
        self.fail = set(fail)

    def handler(self, request):
        tools = {t["function"]["name"] for t in json.loads(request.content).get("tools") or []}
        if tools & self.fail:
            return httpx.Response(502, json={"error": {"message": "Provider returned error", "code": 502}})
        return super().handler(request)


def _comment(run, mini_repo) -> str:
    pr = PullRequest(7, "t", "", "author", "main", mini_repo["base"], "pr", mini_repo["head"], "o/r", False)
    return render_comment(run.review, run, pr, repo="o/r", tag="t")


async def _body(fail: tuple[str, ...], mini_repo):
    run = await _run_with(FailingRouter(fail), mini_repo, [])
    return run, _comment(run, mini_repo)


async def test_a_review_in_which_every_stage_answered_says_nothing(mini_repo):
    run, body = await _body((), mini_repo)
    assert run.review_map["unanswered"]["hard_cases"] == 0 and not run.review_map["unanswered"]["report"]
    assert run.review_map["unanswered"]["hard_cases_run"] > 0  # so the next test has something to lose
    assert NO_CHECK not in body and NO_REPORT not in body


async def test_hard_cases_without_an_answer_are_counted_in_the_summary(mini_repo):
    run, body = await _body(("submit_hard_case_verdict", "submit_hard_case_verdicts"), mini_repo)
    n = run.review_map["unanswered"]["hard_cases_run"]
    assert n > 0 and run.review_map["unanswered"]["hard_cases"] == n
    assert f"{n} of {n} {NO_CHECK}" in body and NO_REPORT not in body


async def test_a_report_without_an_answer_is_named_in_the_summary(mini_repo):
    run, body = await _body(("submit_report",), mini_repo)
    assert run.review_map["unanswered"]["report"] and any("report stage did not submit" in e for e in run.errors)
    assert NO_REPORT in body and NO_CHECK not in body


async def test_a_run_record_without_the_count_says_nothing(mini_repo):
    run = await _run_with(FailingRouter(()), mini_repo, [])
    for value in (None, {"hard_cases": "many"}):
        run.review_map["unanswered"] = value
        body = _comment(run, mini_repo)
        assert NO_CHECK not in body and NO_REPORT not in body
