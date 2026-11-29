# SPDX-FileCopyrightText: Copyright (c) 2026 Silicon Laboratories Inc.
# SPDX-License-Identifier: Apache-2.0

"""The step budgets of a triage run can be set, and the benchmark says how often a run was cut short."""

from __future__ import annotations

import argparse
from pathlib import Path

import yaml

from zephyr_reviewer.triage import benchmark as tb
from zephyr_reviewer.triage import command

ROOT = Path(__file__).resolve().parents[1]
NAMES = ("INPUT_TRIAGE_LOCATE_MAX_STEPS", "INPUT_TRIAGE_CONFIRM_MAX_STEPS")
NAMES += ("ZR_TRIAGE_LOCATE_MAX_STEPS", "ZR_TRIAGE_CONFIRM_MAX_STEPS")


def _budgets(monkeypatch, argv: list[str], env: dict[str, str] | None = None) -> tuple[int, int]:
    for name in NAMES:
        monkeypatch.delenv(name, raising=False)
    for k, v in (env or {}).items():
        monkeypatch.setenv(k, v)
    p = argparse.ArgumentParser()
    command.add_args(p)
    own = command._settings(p.parse_args(argv))[1]
    return own["locate_max_steps"], own["confirm_max_steps"]


def test_the_budgets_come_from_the_command_line_then_the_action_then_the_defaults(monkeypatch):
    assert _budgets(monkeypatch, []) == (20, 25)
    both = {"INPUT_TRIAGE_CONFIRM_MAX_STEPS": "40", "INPUT_TRIAGE_LOCATE_MAX_STEPS": "12"}
    assert _budgets(monkeypatch, [], both) == (12, 40)
    assert _budgets(monkeypatch, ["--confirm-max-steps", "30"], {"INPUT_TRIAGE_CONFIRM_MAX_STEPS": "40"}) == (20, 30)
    # An action passes on an input that was left empty: that sets nothing, and neither does nonsense.
    assert _budgets(monkeypatch, [], {"INPUT_TRIAGE_CONFIRM_MAX_STEPS": "", "INPUT_TRIAGE_LOCATE_MAX_STEPS": " "}) == (
        20,
        25,
    )
    assert _budgets(monkeypatch, ["--confirm-max-steps", "0"], {"INPUT_TRIAGE_LOCATE_MAX_STEPS": "many"}) == (20, 25)
    # A workflow that set the variable before there was an input keeps its value under the action,
    # whose own input arrives empty.
    old = {"INPUT_TRIAGE_CONFIRM_MAX_STEPS": "", "ZR_TRIAGE_CONFIRM_MAX_STEPS": "40"}
    assert _budgets(monkeypatch, [], old) == (20, 40)


def test_the_action_offers_both_budgets_and_passes_them_on():
    action = yaml.safe_load((ROOT / "action.yml").read_text(encoding="utf-8"))
    for name in ("triage_locate_max_steps", "triage_confirm_max_steps"):
        assert action["inputs"][name]["default"] == ""  # the defaults are the code's, in one place
    text = (ROOT / "action.yml").read_text(encoding="utf-8")
    assert "INPUT_TRIAGE_LOCATE_MAX_STEPS: ${{ inputs.triage_locate_max_steps }}" in text
    assert "INPUT_TRIAGE_CONFIRM_MAX_STEPS: ${{ inputs.triage_confirm_max_steps }}" in text


def test_the_benchmark_takes_the_budgets_too():
    p = argparse.ArgumentParser()
    command.add_benchmark_args(p)
    args = p.parse_args(["run", "data.json", "--confirm-max-steps", "40"])
    assert (args.confirm_max_steps, args.locate_max_steps) == (40, None)


def test_the_benchmark_counts_the_runs_that_were_made_to_submit():
    entry = tb.Entry(1, "t", "b", [], "", [], 2, "f" * 40, "e" * 40, ["drivers/foo.c"], [])
    cause = {"file": "drivers/foo.c", "line": 3}
    done = tb.score(entry, {"triage": {"verdict": "confirmed", "cause": cause}})
    cut = tb.score(entry, {"triage": {"verdict": "plausible", "cause": cause, "provisional": True}})
    assert (done["cut_short"], cut["cut_short"]) == (False, True)
    r = tb.report([done, cut, cut])
    assert r["cut_short_pct"] == 66.7
    assert "made to submit before the deciding model was done, which confirms nothing: 66.7%" in tb.render(r)
