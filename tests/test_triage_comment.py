# SPDX-FileCopyrightText: Copyright (c) 2026 Silicon Laboratories Inc.
# SPDX-License-Identifier: Apache-2.0

"""What the triage comment says about the changes the run made to the issue."""

from __future__ import annotations

import httpx

from zephyr_reviewer.review.github_api import GitHub
from zephyr_reviewer.triage.decide import Proposal
from zephyr_reviewer.triage.issue import Issue
from zephyr_reviewer.triage.publish import Plan, carry_out
from zephyr_reviewer.triage.render import APPLIED_NOTE, render_comment
from zephyr_reviewer.triage.schema import Cause, Triage


def _triage() -> Triage:
    return Triage(
        verdict="confirmed",
        summary="s",
        confidence="high",
        cause=Cause(file="drivers/i2c/i2c_foo.c", line=17, title="t", explanation="The lock is not released."),
        priority="medium",
        priority_reason="Transfers block after one failure",
    )


def _proposal() -> Proposal:
    return Proposal(labels=["area: I2C"], priority="priority: medium", maintainers=["alice"], area="I2C")


def test_a_comment_that_reports_a_change_says_that_the_issue_may_have_changed_since():
    applied = {"labels": ["area: I2C", "priority: medium"], "assignees": ["alice"]}
    body = render_comment(_triage(), _proposal(), "a" * 40, applied=applied)
    assert "- Labels added: `area: I2C`" in body and "- Priority set: `priority: medium`" in body
    assert "- Assigned: `alice`" in body
    assert body.index("- Assigned: `alice`") < body.index(APPLIED_NOTE) < body.index("\n---\n")
    # It does not speak of a posting: a run may change the issue and only save or print its comment.
    assert "is what the run did at the time" in APPLIED_NOTE and "posted" not in APPLIED_NOTE
    # Each kind of change brings the note on its own. The priority alone is the case that went stale:
    # 37 priorities were set and removed again, and the comments went on saying "Priority set".
    only_priority = render_comment(_triage(), _proposal(), "a" * 40, applied={"labels": ["priority: medium"]})
    assert "- Priority set: `priority: medium`" in only_priority and APPLIED_NOTE in only_priority
    # ... and no empty "Labels added:" line comes with it; the area label is still a proposal.
    assert "Labels added" not in only_priority and "- Labels: `area: I2C`" in only_priority
    only_assignee = render_comment(_triage(), _proposal(), "a" * 40, applied={"assignees": ["alice"]})
    assert APPLIED_NOTE in only_assignee and "- Priority: `priority: medium`" in only_assignee


def test_a_comment_that_only_proposes_carries_no_such_note():
    body = render_comment(_triage(), _proposal(), "a" * 40)
    assert "- Labels: `area: I2C`" in body and "- Priority: `priority: medium`" in body
    assert APPLIED_NOTE not in body
    declined = {"labels": [], "assignees": []}  # an attended run where the person said no to everything
    assert APPLIED_NOTE not in render_comment(_triage(), _proposal(), "a" * 40, applied=declined)


def test_what_was_done_is_what_github_says_the_issue_now_has():
    """GitHub answers 201 to a request to assign a user it will not assign, and leaves them out."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/assignees"):
            return httpx.Response(201, json={"assignees": []})
        return httpx.Response(200, json=[{"name": "bug"}, {"name": "Area: I2C"}])  # the priority label is unknown

    gh = GitHub("t", "o/r", client=httpx.Client(transport=httpx.MockTransport(handler)))
    plan = Plan(labels=["area: I2C"], priority="priority: medium", assignees=[("alice", "maintainer of I2C")])
    logs: list[str] = []
    done = carry_out(gh, Issue(7, "t", "b"), plan, log=logs.append)
    assert done == {"labels": ["area: I2C"], "assignees": []}
    assert "triage: assigned nobody" in logs and "triage: added label(s) area: I2C" in logs
    body = render_comment(_triage(), _proposal(), "a" * 40, applied=done)
    assert "- Assigned:" not in body and "- Priority: `priority: medium`" in body and "Priority set" not in body
    assert "- Labels added: `area: I2C`" in body and APPLIED_NOTE in body
