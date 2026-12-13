# SPDX-FileCopyrightText: Copyright (c) 2026 Silicon Laboratories Inc.
# SPDX-License-Identifier: Apache-2.0
"""What a re-check of an earlier comment is called on the pull request: fixed since review, withdrawn or still open."""

from __future__ import annotations

import json

import httpx

from tests.test_agent import ScriptedOpenRouter, _llm
from tests.test_followup import NEW_HEAD, _claims, _gh, _review
from tests.test_pipeline import EnsembleRouter
from zephyr_reviewer.intel import SourceIntel
from zephyr_reviewer.mcp_server import build_server
from zephyr_reviewer.review.external import EARLIER_REVIEW, EARLIER_SUMMARY, Claim
from zephyr_reviewer.review.followup import outcome_lines, reply_body, resolve_addressed
from zephyr_reviewer.review.github_api import PullRequest
from zephyr_reviewer.review.mcp_client import ToolBridge
from zephyr_reviewer.review.pipeline import (
    SUBMIT_HARD_CASE_TOOL,
    SUBMIT_HARD_CASES_TOOL,
    _parse_hard_case,
    make_hard_cases_parser,
    run_pipeline,
)
from zephyr_reviewer.review.prompts import load_profile, opening_message, system_prompt
from zephyr_reviewer.review.render import earlier_comments_line, earlier_summary_line
from zephyr_reviewer.review.schema import ClaimVerdict


def _label(body: str) -> str:
    return body.split("\n")[1]


def test_the_reply_says_fixed_for_a_found_fix_and_withdrawn_otherwise():
    at = f" · at {NEW_HEAD[:12]}"
    assert _label(reply_body("t", NEW_HEAD, "r", settled="fixed")) == "**Fixed since review**" + at
    assert _label(reply_body("t", NEW_HEAD, "r")) == "**Withdrawn**" + at
    assert _label(reply_body("t", NEW_HEAD, "r", settled="something else")) == "**Withdrawn**" + at
    assert _label(reply_body("t", NEW_HEAD, "r", still=True, settled="fixed")) == "**Still open**" + at


def _verdicts(source: str) -> list[ClaimVerdict]:
    said = ["fixed", "fixed", "", ""]
    refuted = [ClaimVerdict(f"X{i}", "refuted", source=source, settled=s) for i, s in enumerate(said, 1)]
    return [*refuted, ClaimVerdict("X5", "confirmed", source=source), ClaimVerdict("X6", "undecided", source=source)]


def test_the_summary_counts_the_fixed_and_the_withdrawn():
    assert earlier_comments_line(_verdicts(EARLIER_REVIEW)) == (
        "Earlier inline comments re-checked at this head: 6 "
        "(2 fixed since review, 2 withdrawn, 1 still open, 1 left open, undecided)."
    )
    assert earlier_summary_line(_verdicts(EARLIER_SUMMARY)) == (
        "Earlier findings from the summary re-checked at this head: 6 (1 still open and among the findings of "
        "this review, 2 fixed since review, 2 withdrawn, 1 undecided)."
    )
    assert earlier_comments_line(_verdicts(EARLIER_REVIEW)[2:4]).endswith(": 2 (2 withdrawn).")


def test_a_fix_is_taken_from_a_refutation_only_as_a_plain_true_and_never_refused():
    single = SUBMIT_HARD_CASE_TOOL["function"]["parameters"]
    each = SUBMIT_HARD_CASES_TOOL["function"]["parameters"]["properties"]["verdicts"]["items"]
    for schema in (single, each):
        assert schema["properties"]["fixed_since"]["type"] == "boolean" and "fixed_since" not in schema["required"]
    refuted = {"verdict": "refuted", "reason": "r"}
    finding = {"title": "t", "problem": "p"}
    assert _parse_hard_case({**refuted, "fixed_since": True}) == ({**refuted, "fixed_since": True}, [])
    assert _parse_hard_case(refuted) == ({**refuted, "fixed_since": False}, [])
    assert _parse_hard_case({**refuted, "fixed_since": "yes"}) == ({**refuted, "fixed_since": False}, [])
    confirmed, errors = _parse_hard_case(
        {"verdict": "confirmed", "reason": "r", "finding": finding, "fixed_since": True}
    )
    assert not errors and confirmed["fixed_since"] is False
    batch, errors = make_hard_cases_parser(["H1"])({"verdicts": [{"case": "H1", **refuted, "fixed_since": True}]})
    assert not errors and batch["verdicts"][0]["fixed_since"] is True


def test_the_thread_of_a_refuted_comment_gets_the_label_of_its_verdict():
    review = _review()
    next(v for v in review.external_claims if v.id == "X4").settled = "fixed"
    seen: list = []
    resolve_addressed(_gh(seen, [], []), 7, NEW_HEAD, review, _claims(), log=lambda m: None)
    assert _label(seen[0][2]["body"]) == f"**Fixed since review** · at {NEW_HEAD[:12]}"
    assert any(": refuted (fixed), thread answered and resolved" in line for line in outcome_lines(review, _claims()))


class Settling(EnsembleRouter):
    """The scripted pipeline, with every hard case saying that what it decided was fixed since."""

    def handler(self, request: httpx.Request) -> httpx.Response:
        response = super().handler(request)
        data = response.json()
        for call in data["choices"][0]["message"].get("tool_calls") or []:
            if call["function"]["name"].startswith("submit_hard_case"):
                args = json.loads(call["function"]["arguments"])
                for verdict in args.get("verdicts", [args]):
                    verdict["fixed_since"] = True
                call["function"]["arguments"] = json.dumps(args)
        return httpx.Response(200, json=data)


async def _settled(mini_repo, source: str) -> dict[str, tuple[str, str]]:
    router = Settling(verification_first_attempt_bad=False)
    intel = SourceIntel(str(mini_repo["root"]), mini_repo["head"], mini_repo["base"])
    pr = PullRequest(0, "t", "", "", "main", mini_repo["base"], "pr", mini_repo["head"], "", False)
    llms = [_llm(ScriptedOpenRouter([]), models=(m,)) for m in ("cheap/model", "strong/model")]
    for llm in llms:
        llm._client = httpx.Client(transport=httpx.MockTransport(router.handler))
    kconfig, driver = "drivers/i2c/Kconfig", "drivers/i2c/i2c_foo.c"
    claims = [
        Claim("X1", f"{kconfig}:20: I2C_BUS_RECOVERY is selected but never defined", kconfig, 20, source),
        Claim("X2", f"{driver}:30: the semaphore count is wrong", driver, 30, source),
    ]
    async with ToolBridge(build_server(intel)) as bridge:
        run = await run_pipeline(
            *llms,
            bridge,
            system_prompt(load_profile("zephyr"), "English"),
            opening_message(pr, intel.overview(), intel.diff_text, "", repo="o/r"),
            {f.path: f.new_side_lines for f in intel.files},
            changed_files=[f.path for f in intel.files],
            added_text="",
            specialists=["intent"],
            claims=claims,
            log=lambda m: None,
        )
    return {c.id: (c.verdict, c.settled) for c in run.review.external_claims}


async def test_a_hard_case_says_how_an_earlier_comment_was_settled_and_nothing_about_other_claims(mini_repo):
    # X1 is confirmed and X2 refuted, whatever their source. Only a refuted comment of an earlier review was
    # ever posted, so only that can have been fixed since.
    assert await _settled(mini_repo, EARLIER_REVIEW) == {"X1": ("confirmed", ""), "X2": ("refuted", "fixed")}
    assert await _settled(mini_repo, "notes.txt") == {"X1": ("confirmed", ""), "X2": ("refuted", "")}
