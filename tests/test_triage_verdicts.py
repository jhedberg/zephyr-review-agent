# SPDX-FileCopyrightText: Copyright (c) 2026 Silicon Laboratories Inc.
# SPDX-License-Identifier: Apache-2.0

"""What the deciding model is told a verdict means."""

from __future__ import annotations

from zephyr_reviewer.triage.prompts import system_prompt
from zephyr_reviewer.triage.schema import TRIAGE_TOOL


def _rule() -> str:
    confirm = system_prompt("confirm", "English")
    return " ".join(confirm.split("- `not_a_bug`:")[1].split("- `needs_info`:")[0].split())


def test_expected_behaviour_is_about_the_reported_outcome_not_about_one_function():
    rule = _rule()
    # The three things the verdict can rest on, and nothing else.
    assert "The outcome the reporter complains about is documented; say where." in rule
    assert "Or it follows from using the code outside its documented contract." in rule
    assert "Or the report alleges no failure at all: a plan, a question, a request." in rule
    assert "Nothing else is this verdict." in rule
    # A function keeping its contract does not make an observed failure expected. The conditions are part
    # of the rule: in-tree code used as intended, and an outcome that is documented nowhere.
    assert (
        "a function that returns what its own documentation says does not make a failure expected: when "
        "someone observed a crash, a hang, a device that no longer boots or lost data while in-tree code is "
        "used as intended, and that outcome is documented nowhere, the report is decided like any other, as "
        "`confirmed`, `plausible` or `cannot_confirm`, by what you can show."
    ) in rule
    assert "does not turn the report into a feature request" in rule


def test_the_tool_and_the_locating_passes_say_the_same_in_short():
    verdict = TRIAGE_TOOL["function"]["parameters"]["properties"]["verdict"]["description"]
    assert "not_a_bug: the reported outcome itself is documented, or follows from use outside the" in verdict
    assert "or no failure is alleged" in verdict
    # The locating passes already ask for a misuse before they say so.
    assert "and the report uses it wrongly" in system_prompt("locate", "English")
