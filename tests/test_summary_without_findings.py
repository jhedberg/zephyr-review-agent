# SPDX-FileCopyrightText: Copyright (c) 2026 Silicon Laboratories Inc.
# SPDX-License-Identifier: Apache-2.0

"""A review without findings says that, and not what a model thinks of the change."""

from __future__ import annotations

import json

import httpx

from tests.test_agent import GOOD_REVIEW
from tests.test_pipeline import EnsembleRouter, _completion, _run_ensemble, _tc
from zephyr_reviewer.review.schema import parse_review

LINES = {"drivers/i2c/i2c_foo.c": {17, 18, 19}}
PRAISE = "No issues found; the bus recovery is cleanly integrated and correctly handles a stuck SDA line."
NO_REMARKS = {"test_assessment": "", "commit_message_assessment": "", "discussion_assessment": ""}


def test_a_summary_without_findings_is_a_fixed_text():
    review, errors = parse_review({**GOOD_REVIEW, **NO_REMARKS, "summary": PRAISE, "findings": []}, LINES)
    assert not errors and review.summary == "No issues found."
    # A remark on the commit messages is posted below the summary, which must not contradict it.
    remark = {**NO_REMARKS, "commit_message_assessment": "The subject of the second commit names the wrong driver."}
    review, _ = parse_review({**GOOD_REVIEW, **remark, "summary": PRAISE, "findings": []}, LINES)
    assert review.summary == "No findings in the change itself."
    assert review.commit_message_assessment == remark["commit_message_assessment"]
    # With a finding the summary is the model's: it names the problem.
    review, _ = parse_review(GOOD_REVIEW, LINES)
    assert review.findings and review.summary == GOOD_REVIEW["summary"]


class PraisingReportRouter(EnsembleRouter):
    """No specialist raises a concern, and the report says what it thinks of the change."""

    def handler(self, request):
        body = json.loads(request.content)
        tools = {t["function"]["name"] for t in body.get("tools") or []}
        if "submit_concerns" in tools:
            out = {"concerns": [], "dismissed": []}
            call = _tc("c", "submit_concerns", out)
        elif "submit_report" in tools:
            call = _tc("r", "submit_report", {"summary": PRAISE, "verdict": "approve", "confidence": "high"})
        else:
            return super().handler(request)
        return httpx.Response(200, json=_completion({"content": "", "tool_calls": [call]}))


async def test_a_posted_review_without_findings_does_not_endorse_the_change(mini_repo):
    from zephyr_reviewer.review.render import render_comment

    run, pr = await _run_ensemble(PraisingReportRouter(verification_first_attempt_bad=False), mini_repo, [])
    assert not run.review.findings and run.review.verdict == "approve"
    assert run.review.summary == "No issues found."
    body = render_comment(run.review, run, pr, repo="o/r", tag="t")
    assert "No issues found." in body and "cleanly" not in body and "correctly" not in body
