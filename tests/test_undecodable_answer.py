# SPDX-FileCopyrightText: Copyright (c) 2026 Silicon Laboratories Inc.
# SPDX-License-Identifier: Apache-2.0

"""An answer whose body is not JSON is asked for again, and does not end the review."""

from __future__ import annotations

import httpx
import pytest

from tests.test_agent import _completion
from tests.test_progress import _llm
from zephyr_reviewer.review.openrouter import OpenRouterError

# Only the white space that comes before an answer, and then nothing.
CUT_SHORT = "\n         \n" * 12


def test_an_answer_that_is_not_json_is_asked_for_again():
    replies = [httpx.Response(200, text=CUT_SHORT), httpx.Response(200, json=_completion({"content": "hi"}))]
    events: list[str] = []
    llm = _llm(lambda request: replies.pop(0), max_attempts=2, on_event=events.append)
    assert llm.chat([{"role": "user", "content": "x"}]).content == "hi"
    assert len(events) == 1 and "HTTP 200 with a body that is not JSON" in events[0] and "retry 2/2" in events[0]


def test_one_that_never_is_json_fails_like_any_other_request():
    llm = _llm(lambda request: httpx.Response(200, text=CUT_SHORT), max_attempts=2)
    with pytest.raises(OpenRouterError, match="giving up after 2 attempts: HTTP 200 with a body that is not JSON"):
        llm.chat([{"role": "user", "content": "x"}])
