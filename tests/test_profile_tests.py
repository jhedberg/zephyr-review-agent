# SPDX-FileCopyrightText: Copyright (c) 2026 Silicon Laboratories Inc.
# SPDX-License-Identifier: Apache-2.0

"""A missing test is asked for where the project asks for one, and weighed everywhere else."""

from __future__ import annotations

import httpx

from tests.test_agent import ScriptedOpenRouter, _llm
from tests.test_pipeline import StageRouter
from zephyr_reviewer.intel import SourceIntel
from zephyr_reviewer.mcp_server import build_server
from zephyr_reviewer.review.github_api import PullRequest
from zephyr_reviewer.review.mcp_client import ToolBridge
from zephyr_reviewer.review.pipeline import _stage_prompt, hunk_text, run_pipeline
from zephyr_reviewer.review.prompts import load_profile, opening_message, system_prompt


def _tests_section() -> str:
    profile = " ".join(load_profile("zephyr").split())
    return profile.split("### Tests")[1].split("### ")[0]


def test_a_missing_test_is_weighed_unless_the_project_asks_for_it():
    required, weighed = _tests_section().split("Weigh any other missing test.")
    assert "* No automated test for major new functionality; no test or sample for other new functionality" in required
    assert "Cost does not excuse the first entry" in required
    # The fix of a bug that does not depend on hardware gets its test by default, as AGENTS.md has it.
    assert (
        "unless a test that fails without the fix and passes with it would cost far more than the regression"
        in required
    )
    assert "Report the second entry unless an existing test already fails without the fix, or you can show" in required
    weighed = weighed.split("Weigh a test that the pull request adds")[0]
    assert "report it only when the likelihood and harm of that failure outweigh the full cost" in weighed
    assert "This weighs a test, not a defect" in weighed


def test_an_added_test_is_questioned_only_on_grounds_that_are_shown():
    added = _tests_section().split("Weigh a test that the pull request adds")[1].split("Report a build-coverage gap")[0]
    assert "unless the first entry asks for it or adding tests is what the pull request is for" in added
    assert (
        "only when coverage other than the added test catches the same failure, "
        "or when you can show why its cost far outweighs the regression it detects."
    ) in added
    assert "a test that an earlier review of this pull request asked for is at most made smaller" in added
    assert "is refuted when the weighing is not shown. It is never confirmed as speculative" in added


def test_the_report_asks_for_no_test_that_no_finding_asks_for():
    report = " ".join(_stage_prompt("report").split())
    assert "- `test_assessment`: empty unless a verified finding establishes a missing or defective test." in report


async def test_every_stage_of_a_review_gets_the_rule(mini_repo):
    router = StageRouter(verification_first_attempt_bad=False)
    intel = SourceIntel(str(mini_repo["root"]), mini_repo["head"], mini_repo["base"])
    pr = PullRequest(7, "t", "", "a", "main", mini_repo["base"], "pr", mini_repo["head"], "o/r", False)
    opening = opening_message(pr, intel.overview(), intel.diff_text, "", "o/r")
    llm = _llm(ScriptedOpenRouter([]), models=("m",))
    llm._client = httpx.Client(transport=httpx.MockTransport(router.handler))
    async with ToolBridge(build_server(intel)) as bridge:
        await run_pipeline(
            llm,
            llm,
            bridge,
            system_prompt(load_profile("zephyr"), "English", include_guides=False),
            opening,
            {f.path: f.new_side_lines for f in intel.files},
            changed_files=[f.path for f in intel.files],
            added_text=hunk_text(intel.diff_text),
            log=lambda m: None,
        )
    seen: dict[str, list[str]] = {}
    for r in router.requests:
        terminal = next(t["function"]["name"] for t in r["tools"] if t["function"]["name"].startswith("submit"))
        seen.setdefault(terminal, []).append(r["messages"][0]["content"])
    assert {"submit_concerns", "submit_verification", "submit_hard_case_verdict", "submit_report"} <= set(seen)
    assert all("This weighs a test, not a defect" in s for prompts in seen.values() for s in prompts)
