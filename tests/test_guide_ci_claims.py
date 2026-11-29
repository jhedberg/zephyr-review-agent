# SPDX-FileCopyrightText: Copyright (c) 2026 Silicon Laboratories Inc.
# SPDX-License-Identifier: Apache-2.0

"""What CI does with a change is looked up, not predicted."""

from __future__ import annotations

from zephyr_reviewer.review.ci import CI_STATUS_TOOL
from zephyr_reviewer.review.prompts import load_guides


def test_a_statement_about_what_ci_does_is_checked_against_its_result():
    guides = " ".join(load_guides().split())
    question = guides.split("- Does it say what CI, a compliance check or twister does with this change")[1]
    question = question.split("Record the lookups you made")[0]
    assert "That is a fact about this head, not a consequence to derive: `ci_status` shows it." in question
    assert "If the check passed, the statement is false and comes out of the finding." in question
    assert "If it has not finished, say what the rule or the tool requires and leave out what CI will do." in question
    assert "a check of the diff never sees a commit message" in question
    # It is among the questions asked before a finding is submitted or confirmed, and names a tool that exists.
    assert guides.index("## Before you submit or confirm") < guides.index("- Does it say what CI")
    assert CI_STATUS_TOOL["function"]["name"] == "ci_status"
