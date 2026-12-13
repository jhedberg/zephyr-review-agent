# Copyright (c) 2026 Anas Nashif
# SPDX-License-Identifier: Apache-2.0

"""Markdown for the summary comment and the inline review comments."""

from __future__ import annotations

import hashlib
import html
import re
from collections.abc import Iterable
from typing import Any

from .agent import RunResult
from .external import EARLIER_SUMMARY, from_earlier_review
from .github_api import PullRequest, file_url
from .schema import SEVERITIES, ClaimVerdict, Finding, Review

SEVERITY_BADGE = {
    "critical": "🔴 critical",
    "high": "🟠 high",
    "medium": "🟡 medium",
    "low": "🔵 low",
    "suggestion": "⚪ suggestion",
}
VERDICT_LINE = {
    "approve": "🔎 **AI review**: No findings reported.",
    "comment": "💬 **Comment**: worth a look, nothing blocking.",
    "request_changes": "🛑 **Request changes**: at least one issue should be fixed before merge.",
}
_LANG = {
    "c": "c",
    "h": "c",
    "S": "asm",
    "py": "python",
    "cmake": "cmake",
    "txt": "cmake",
    "yaml": "yaml",
    "yml": "yaml",
    "dts": "dts",
    "dtsi": "dts",
    "overlay": "dts",
    "rst": "rst",
    "conf": "kconfig",
    "sh": "bash",
}


def marker(tag: str) -> str:
    return f"<!-- {tag} -->"


def head_marker(tag: str, head_sha: str) -> str:
    """Hidden record of the commit a summary comment reviewed, so a later run can tell whether the PR moved."""
    return f"<!-- {tag}:head:{head_sha} -->"


def patch_marker(tag: str, digest: str) -> str:
    """Hidden record of the change a summary comment reviewed (see ``patch.patch_digest``): a later push with
    the same digest, a rebase for instance, changed nothing there is to review."""
    return f"<!-- {tag}:patch:{digest} -->"


def run_marker(tag: str, run_id: str) -> str:
    """Hidden record of the workflow run that produced a summary comment: its artifacts hold the run's
    record, which the next run reads to review only what changed since."""
    return f"<!-- {tag}:run:{run_id} -->"


def _lang(path: str) -> str:
    base = path.rsplit("/", 1)[-1]
    if base.startswith("Kconfig") or base.endswith("defconfig"):
        return "kconfig"
    return _LANG.get(base.rsplit(".", 1)[-1], "") if "." in base else ""


def _location(f: Finding, repo: str, sha: str, api_url: str) -> str:
    if not f.file:
        return "_general_"
    label = f"`{f.file}`" if not f.line else f"`{f.file}:{f.line}`" + (f"-{f.end_line}" if f.end_line else "")
    if not repo:
        return label
    return f"[{label}]({file_url(repo, sha, f.file, f.line or None, api_url)})"


# Ids the pipeline uses between its stages: specialist concerns C*, dismissals D*, hard cases H*, findings
# F*/HF*, external claims X*. They mean nothing to a reader of the pull request.
_ID = r"(?:[XCDH]\d{1,3}|HF\d{1,3}|F\d{1,3})"
_IDS = rf"{_ID}(?:\s*(?:,|/|&|and)\s*{_ID})*"
_NOUNS = r"(?:claims?|concerns?|candidates?|dismissals?|hard cases?|cases?|findings?|ids?)"
_VERDICT_PREFIX = re.compile(
    rf"^\s*(?:(?:the\s+)?{_NOUNS}\s+)?{_IDS}\s+(?:is|was|are|were)\s+"
    r"(?:refuted|confirmed|dismissed|not confirmed|unconfirmed|a false positive|invalid|valid|correct|incorrect)"
    r"\s*[:.,;-]*\s*",
    re.I,
)
_LEADING_VERDICT = re.compile(r"^\s*(?:refuted|confirmed|dismissed)\s*[:.-]\s*", re.I)
_PAREN_IDS = re.compile(rf"\s*[(\[]\s*(?:see\s+|cf\.?\s+|ids?\s+|from\s+)?{_IDS}\s*[)\]]")
_NOUN_IDS = re.compile(rf"\b({_NOUNS})\s+{_IDS}\b", re.I)
_REF_IDS = re.compile(rf"\b(in|by|of|from|see|per|under|with|as)\s+{_IDS}\b", re.I)


def scrub_ids(text: str) -> str:
    """Posted text without the run's internal ids: a leading "Claim X8 is refuted:" goes, "(C3, D1)" goes,
    "concern C3" becomes "concern". Bare tokens are left alone, since C1 or D2 can name a part on a board."""
    t = text or ""
    t = _VERDICT_PREFIX.sub("", t)
    t = _LEADING_VERDICT.sub("", t)
    t = _PAREN_IDS.sub("", t)
    t = _NOUN_IDS.sub(r"\1", t)
    t = _REF_IDS.sub(r"\1 the earlier analysis", t)
    return t


_CODE_SPAN = re.compile(r"(`+)[^`]*?\1|```.*?```", re.S)
_MENTION = re.compile(r"(?<![\w`/.])@([A-Za-z0-9][\w-]*)")


def guard_mentions(text: str) -> str:
    """Wrap every ``@word`` outside code in backticks. Doxygen commands such as ``@since`` or ``@param``,
    and names copied from the discussion, would otherwise notify whoever owns that username; the
    reviewer never mentions anyone."""
    out: list[str] = []
    pos = 0
    for m in _CODE_SPAN.finditer(text or ""):
        out.append(_MENTION.sub(r"`@\1`", text[pos : m.start()]))
        out.append(m.group(0))
        pos = m.end()
    out.append(_MENTION.sub(r"`@\1`", (text or "")[pos:]))
    return "".join(out)


def posted(text: str) -> str:
    """Text as it may reach the pull request: no internal ids, no mentions."""
    return guard_mentions(scrub_ids(text))


def _sentence(text: str) -> str:
    text = " ".join(posted(text).split())
    if not text:
        return ""
    first = text.split()[0].rstrip(",.;:")
    if first.isalpha() and first.islower():  # a plain word, not an identifier such as foo_transfer or k_sem_give
        text = text[0].upper() + text[1:]
    if text[-1] not in ".!?":
        text += "."
    return text


def _mid_sentence(text: str) -> str:
    """Text that began a sentence, for use inside one: a capitalized plain word loses its capital
    ("Compiling" becomes "compiling", "Non-blocking" becomes "non-blocking"); an acronym, an identifier
    or a name in code keeps its spelling (MISRA, CONFIG_FOO, K_NO_WAIT)."""
    first = text.split()[0].rstrip(",.;:") if text.split() else ""
    word = first.replace("-", "")
    if word.isalpha() and first[:1].isupper() and first[1:] == first[1:].lower():
        return text[0].lower() + text[1:]
    return text


def finding_text(f: Finding) -> str:
    """The finding's body as posted: the problem, with the trigger and impact folded in as clauses when
    they add something, and nothing else. Short enough to skim, specific enough to act on."""
    problem = _sentence(f.problem)
    extras = []
    low = problem.lower()
    if f.trigger and f.trigger.lower().rstrip(".") not in low:
        t = f.trigger.strip().rstrip(".")
        extras.append(
            t
            if t[:1].isupper() and t.split()[0].lower() in ("when", "if", "on", "only")
            else f"Happens when {_mid_sentence(t)}"
        )
    if f.impact and f.impact.lower().rstrip(".") not in low:
        extras.append(f.impact.strip().rstrip("."))
    return " ".join([problem, *(_sentence(e) for e in extras)]).strip()


def _finding_md(f: Finding, idx: int, repo: str, sha: str, api_url: str) -> str:
    badge = f"{SEVERITY_BADGE.get(f.severity, f.severity)}{' (speculative)' if f.speculative else ''}"
    title = posted(f.title)
    lines = [f"#### {idx}. {title}", "", f"{badge} · {_location(f, repo, sha, api_url)}", "", finding_text(f), ""]
    if f.recommendation:
        lines += [f"**Fix:** {_sentence(f.recommendation)}", ""]
    if f.suggested_code.strip():
        lines += [f"```{_lang(f.file)}", f.suggested_code.rstrip(), "```", ""]
    return "\n".join(lines)


def render_comment(
    review: Review,
    run: RunResult,
    pr: PullRequest,
    *,
    repo: str,
    tag: str,
    api_url: str = "https://api.github.com",
    title: str = "AI review (advisory)",
    details: bool = False,
    exclude_inline: bool = False,
    refuted: bool = False,
    patch: str = "",
    run_id: str = "",
    since: str = "",
) -> str:
    """The top-level comment. With ``exclude_inline`` the findings that get a comment of their own, on a
    changed line or on the file, are left to those comments and only counted here; the others always
    appear in full."""
    inline = [f for f in review.findings if f.inline] if exclude_inline else []
    on_file = [f for f in review.findings if f.on_file] if exclude_inline else []
    threaded = [f for f in review.findings if f.thread]
    listed = [f for f in review.findings if f not in inline and f not in on_file and f not in threaded]
    out = [
        marker(tag),
        head_marker(tag, pr.head_sha),
        *([patch_marker(tag, patch)] if patch else []),
        *([run_marker(tag, run_id)] if run_id.isdigit() else []),
        f"## 🤖 {title}",
        "",
        VERDICT_LINE.get(review.verdict, review.verdict),
        "",
        *([f"Re-review of what changed since `{since[:12]}`; the rest was reviewed then.", ""] if since else []),
        f"**Findings:** {len(review.findings)} · **Highest severity:** {review.highest_severity()} · "
        f"**Confidence:** {review.confidence}",
        "",
        posted(review.summary),
        "",
    ]
    lost = lost_passes_line(run)
    if lost:
        out += [lost, ""]
    for group, where in ((inline, "inline comments on the changed lines"), (on_file, "comments on their file")):
        if group:
            counts = ", ".join(
                f"{n} {sev}" for sev, n in ((s, sum(1 for f in group if f.severity == s)) for s in SEVERITIES) if n
            )
            out += [f"{len(group)} finding(s) are posted as {where} ({counts}).", ""]
    carried = [c for c in review.external_claims if c.source.startswith(EARLIER_SUMMARY)]
    earlier = [c for c in review.external_claims if from_earlier_review(c.source) and c not in carried]
    if earlier:
        out += [earlier_comments_line(earlier), ""]
    if carried:
        out += [earlier_summary_line(carried), ""]
    by_sev: dict[str, list[Finding]] = {s: [] for s in SEVERITIES}
    for f in listed:
        by_sev.setdefault(f.severity, []).append(f)
    idx = 0
    if (inline or on_file) and listed:
        out += ["### Findings not tied to a changed file", ""]
    for sev in SEVERITIES:
        items = by_sev.get(sev) or []
        if not items:
            continue
        open_attr = " open" if sev in ("critical", "high", "medium") else ""
        out.append(f"<details{open_attr}><summary><b>{SEVERITY_BADGE[sev]}</b>: {len(items)} finding(s)</summary>\n")
        for f in items:
            idx += 1
            out.append(_finding_md(f, idx, repo, pr.head_sha, api_url))
        out.append("</details>\n")
    if threaded:
        out += [f"{len(threaded)} finding(s) state what an open review comment already states and are left to it:", ""]
        # No "@": the reviewer is not notified of a comment that says what their own already says. The
        # finding is there in full, folded: a wrong match loses nothing, and what the summary may say about
        # the kind of defect goes by what is posted.
        for f in threaded:
            idx += 1
            t = f.thread
            place = f"{t.get('file')}:{t.get('line')}" if t.get("line") else str(t.get("file"))
            who = f"comment by {html.escape(str(t.get('author')))}"
            link = f'<a href="{html.escape(str(t["url"]))}">{who}</a>' if t.get("url") else who
            head = f"<b>{f.severity}{', speculative' if f.speculative else ''}</b>: {html.escape(posted(f.title))}"
            out.append(f"<details><summary>{head} ({link} at <code>{html.escape(place)}</code>)</summary>\n")
            out.append(_finding_md(f, idx, repo, pr.head_sha, api_url))
            out.append("</details>\n")
    if review.test_assessment:
        out += ["### Test gaps", "", posted(review.test_assessment), ""]
    if review.commit_message_assessment:
        out += ["### Commit message issues", "", posted(review.commit_message_assessment), ""]
    if review.discussion_assessment:
        out += ["### Unresolved discussion", "", posted(review.discussion_assessment), ""]
    if review.test_plan:
        out += render_test_plan(review)
    if review.external_claims:
        out += render_claims(review)
    if refuted:
        out += render_refuted(run)
    out += ["---", f"<sub>{run_details(run, pr) + ' ' if details else ''}{ADVISORY}</sub>"]
    return "\n".join(out)


ADVISORY_SHORT = "AI review, advisory; verify before acting on it."

ADVISORY = (
    "This review is generated by a language model with tool access to the source tree. "
    "It is advisory; verify before acting on it."
)


def run_progress(run: RunResult) -> str:
    """What a run did, without models, tokens or cost: safe for logs and summaries by default."""
    return (
        f"review finished: {run.steps} step(s), {run.tool_call_count} tool call(s), {run.seconds:.0f}s"
        f"{' · review limited' if run.forced else ''}"
    )


def run_details(run: RunResult, pr: PullRequest) -> str:
    """Models, steps, tool calls, tokens, cost and time of the run. Shown only when show_run_details is set."""
    cost = f" · ${run.usage.cost:.3f}" if run.usage.cost else ""
    if run.usage.cached_tokens:
        cost = f" ({run.usage.cached_share:.0%} of the input read from the prompt cache){cost}"
    if len(run.stages) > 1:
        how = " then ".join(
            f"{st['stage']}: {', '.join(st['models']) or 'unknown'} ({st['steps']} step(s))" for st in run.stages
        )
        # One entry per agent run: a retried stage has two, and hard cases that share a run have one.
        how = f"in {'two stages' if len(run.stages) == 2 else f'{len(run.stages)} agent runs'}, {how},"
    else:
        how = f"with {', '.join(run.models_used) or 'unknown model'}"
    return (
        f"Reviewed `{pr.head_sha[:12]}` {how} via OpenRouter · "
        f"{run.steps} step(s), {run.tool_call_count} tool call(s), {run.usage.total_tokens:,} tokens{cost} · "
        f"{run.seconds:.0f}s{' · review limited' if run.forced else ''}."
    )


def render_failure(run: RunResult, pr: PullRequest, tag: str) -> str:
    return "\n".join(
        [
            marker(tag),
            "## 🤖 AI review (advisory)",
            "",
            f"The review of `{pr.head_sha[:12]}` did not complete: "
            + guard_mentions("; ".join(run.errors or ["unknown error"])),
            "",
            f"<sub>{run.steps} step(s), {run.usage.total_tokens:,} tokens.</sub>",
        ]
    )


def normalize_title(title: str) -> str:
    """A title reduced to what identifies the finding: no markdown, badge, case or punctuation differences."""
    t = title.strip()
    t = t.split(" · ", 1)[0]  # drop a trailing severity badge from a rendered comment line
    t = re.sub(r"[*`_]", "", t)
    t = re.sub(r"[^\w\s]", " ", t.lower())
    return " ".join(t.split())


def finding_key(f: Finding) -> str:
    """Stable id of a finding, used to avoid re-posting it on a later run. Keyed on file and title only:
    line ranges drift between runs (the model picks the anchor) and between pushes (the code moves)."""
    return hashlib.sha1(f"{f.file}:{normalize_title(f.title)}".encode()).hexdigest()[:12]


def posted_title(body: str) -> str:
    """The normalized title of an inline comment this tool posted (second line, '**Title** · badge')."""
    lines = [ln for ln in body.splitlines() if ln.strip()]
    for ln in lines[:3]:
        if ln.startswith("**"):
            return normalize_title(ln)
    return ""


def inline_marker(tag: str, key: str) -> str:
    return f"<!-- {tag}:finding:{key} -->"


_ELIDED_COMMENT = re.compile(r"^\s*(?:/[/*]|#)\s*(?:\.{3}|…)\s*(?:\*/)?\s*$", re.M)  # "/* ... */", "// ...", "# ..."
_ELIDED_LINE = re.compile(r"^\s*(?:\.{3}|…)\s*$", re.M)  # "..." alone on a line
_ELLIPSIS_IS_CODE = ("python", "yaml")  # a line of "..." is a statement or a document end there


def replaces_anchor(code: str, path: str = "") -> bool:
    """Whether suggested code can stand in for the lines the comment is anchored to. GitHub applies a
    suggestion block as exactly that replacement, so code with an elided part ("..." on a line of its own
    or in a comment of its own, the way a finding shows two sites or skips unchanged lines) is an
    illustration, not a patch: committed as a suggestion it would put the "..." and the other site's code
    at the anchor. In `path`'s language a bare "..." may be code, and then only the comment form counts."""
    if _ELIDED_COMMENT.search(code):
        return False
    return _lang(path) in _ELLIPSIS_IS_CODE or not _ELIDED_LINE.search(code)


TAB_COLUMNS = 8  # what a tab advances to in the width of a line: checkpatch's and GitHub's default


def widest_line(code: str) -> int:
    """The width in columns of the widest line of ``code``, a tab reaching the next multiple of eight."""
    widest = 0
    for line in code.split("\n"):
        column = 0
        for ch in line:
            column = (column // TAB_COLUMNS + 1) * TAB_COLUMNS if ch == "\t" else column + 1
        widest = max(widest, column)
    return widest


WIDE_RANGE = 5  # lines a comment is anchored to from which its suggested code is held against their number


def collapses_its_range(f: Finding) -> bool:
    """Whether the suggested code is far shorter than the lines it would replace: a third of them or less,
    on a range of five lines or more. GitHub puts a suggestion block in the place of the whole range the
    comment is anchored to. A finding about several places is anchored from the first to the last of them,
    and its suggested code is usually the fix for one: committed, it takes everything in between with it."""
    lines = f.end_line - f.line + 1 if f.end_line > f.line else 1
    return lines >= WIDE_RANGE and len(f.suggested_code.rstrip().split("\n")) * 3 <= lines


def applies_with_one_click(f: Finding, categories: Iterable[str] = (), max_columns: int = 0) -> bool:
    """Whether a finding's suggested code is posted as a suggestion block, which GitHub commits at a click.
    Nothing in a review checks the suggested code: a hard case settles whether the problem is real, not
    whether the fix is right for the code around it. So the block is for a fix that stands in for the lines
    it is anchored to, of a finding that was decided, and, where ``categories`` is given, of a kind whose fix
    is mechanical. With ``max_columns``, it is also not for code with a line wider than that: committed as
    it is, such a line fails the project's own style check. Other suggested code is shown as code to read."""
    if f.speculative or not replaces_anchor(f.suggested_code, f.file) or collapses_its_range(f):
        return False
    if max_columns > 0 and widest_line(f.suggested_code.rstrip()) > max_columns:
        return False
    allowed = set(categories)
    return not allowed or f.category in allowed


def inline_comments(
    review: Review,
    tag: str = "zephyr-reviewer",
    suggestion_categories: Iterable[str] = (),
    suggestion_max_columns: int = 0,
) -> list[dict[str, Any]]:
    """One review comment per anchored finding, self-contained and short, carrying a hidden marker for dedup."""
    comments = []
    for f in review.findings:
        if f.on_file:
            comments.append(file_comment(f, tag))
            continue
        if not f.inline:
            continue
        badge = f"{SEVERITY_BADGE.get(f.severity, f.severity)}{' (speculative)' if f.speculative else ''}"
        body = [inline_marker(tag, finding_key(f)), f"**{posted(f.title)}** · {badge}", "", finding_text(f)]
        if f.recommendation:
            body += ["", f"**Fix:** {_sentence(f.recommendation)}"]
        if f.suggested_code.strip():
            one_click = applies_with_one_click(f, suggestion_categories, suggestion_max_columns)
            fence = "suggestion" if one_click else _lang(f.file)
            body += ["", f"```{fence}", f.suggested_code.rstrip(), "```"]
        body += ["", f"<sub>{ADVISORY_SHORT}</sub>"]
        c: dict[str, Any] = {"path": f.file, "line": f.end_line or f.line, "side": "RIGHT", "body": "\n".join(body)}
        if f.end_line and f.end_line > f.line:
            c["start_line"] = f.line
            c["start_side"] = "RIGHT"
        comments.append(c)
    return comments


ABOUT_A_COMMIT_MESSAGE = (
    "This is about a commit message, not about this file. "
    "It is posted here so that it has a thread to answer or resolve."
)


def file_comment(f: Finding, tag: str = "zephyr-reviewer") -> dict[str, Any]:
    """The review comment for a finding that has no line it can be anchored to, in a file the pull request
    changes: on the file as a whole (``subject_type`` "file"), in the form of an inline comment. It has a
    thread like one, which is where a person sets a finding aside and where a later run answers it; a
    finding that is only in the summary comment has neither. Suggested code is shown as code to read: there
    are no lines for a suggestion block to replace.

    A finding about a commit message names a file because the models have to name one, and often it is not
    about that file at all. GitHub has no thread for a commit message, so the comment stays on the file,
    and says what it is about."""
    badge = f"{SEVERITY_BADGE.get(f.severity, f.severity)}{' (speculative)' if f.speculative else ''}"
    text = finding_text(f)
    if f.category == "commit_message":
        text = f"{ABOUT_A_COMMIT_MESSAGE} {text}"
    elif f.line:
        text += f" This is about line {f.line}, which the pull request does not change."
    body = [inline_marker(tag, finding_key(f)), f"**{posted(f.title)}** · {badge}", "", text]
    if f.recommendation:
        body += ["", f"**Fix:** {_sentence(f.recommendation)}"]
    if f.suggested_code.strip():
        body += ["", f"```{_lang(f.file)}", f.suggested_code.rstrip(), "```"]
    body += ["", f"<sub>{ADVISORY_SHORT}</sub>"]
    return {"path": f.file, "subject_type": "file", "body": "\n".join(body)}


PRIORITY_BADGE = {"must": "🔴 must", "should": "🟡 should", "optional": "⚪ optional"}


def render_test_plan(review: Review) -> list[str]:
    from .testplan import commands

    out = ["### Test plan", "", "| Priority | Test | Platforms | Verifies |", "| --- | --- | --- | --- |"]
    for e in review.test_plan:
        test = f"`{e.suite}`" + (f"<br>`{e.scenario}`" if e.scenario else "")
        if e.build_only:
            test += "<br><sub>build only</sub>"
        plats = ", ".join(f"`{p}`" for p in e.platforms) or "_suite defaults_"
        reason = posted(e.reason).replace("|", "\\|")
        if e.notes:
            reason += " <sub>⚠ " + "; ".join(e.notes).replace("|", "\\|") + "</sub>"
        out.append(f"| {PRIORITY_BADGE.get(e.priority, e.priority)} | {test} | {plats} | {reason} |")
    cmds = commands(review.test_plan)
    if cmds:
        out += ["", "<details><summary>twister commands</summary>", "", "```sh", *cmds, "```", "</details>"]
    out.append("")
    return out


def preview_inline(inline: list[dict[str, Any]]) -> str:
    """Human-readable listing of inline comments, as they would appear on the pull request."""
    if not inline:
        return ""
    out = [f"### {len(inline)} inline comment(s)"]
    for i, c in enumerate(inline, 1):
        if c.get("subject_type") == "file":
            where = f"{c['path']} (the file as a whole)"
        else:
            where = f"{c['path']}:{c.get('start_line') or c['line']}" + (
                f"-{c['line']}" if c.get("start_line") and c.get("start_line") != c["line"] else ""
            )
        body = "\n".join(ln for ln in c["body"].splitlines() if not ln.startswith("<!-- "))
        out += ["", f"--- [{i}] {where} ---", body]
    return "\n".join(out)


def refuted_candidates(run: RunResult) -> list[tuple[str, str, str]]:
    """(title, stage, reason) of specialist concerns that verification or a hard case refuted."""
    rm = run.review_map or {}
    out = []
    for c in rm.get("concerns", []):
        if c.get("fate") == "refuted":
            out.append((str(c.get("title") or ""), str(c.get("stage") or ""), str(c.get("reason") or "").strip()))
    return out


def lost_passes_line(run: RunResult) -> str:
    """One line when review passes of the specialist pipeline returned nothing, so that a reader does not
    take the review for more complete than it is. It counts, and names neither stage nor model."""
    passes = (run.review_map or {}).get("passes") or {}
    try:
        planned, lost = int(passes.get("planned") or 0), int(passes.get("lost") or 0)
    except (TypeError, ValueError):
        return ""
    if lost <= 0 or planned <= 0:
        return ""
    return f"{lost} of {planned} planned review passes returned no result."


def earlier_comments_line(earlier: list[ClaimVerdict]) -> str:
    """One line on the earlier run's inline comments that were re-checked: each is answered in its own
    thread (a reply and resolution when it does not apply), so the summary only counts them. The summary
    is posted before the threads are resolved, which the token may not be allowed to do, so it says what
    was found, not what was done to the thread."""
    tally = {v: sum(1 for c in earlier if c.verdict == v) for v in ("refuted", "confirmed", "undecided")}
    parts = []
    if tally["refuted"]:
        parts.append(f"{tally['refuted']} {'does' if tally['refuted'] == 1 else 'do'} not apply")
    if tally["confirmed"]:
        parts.append(f"{tally['confirmed']} still open")
    if tally["undecided"]:
        parts.append(f"{tally['undecided']} left open, undecided")
    return f"Earlier inline comments re-checked at this head: {len(earlier)} ({', '.join(parts)})."


def earlier_summary_line(carried: list[ClaimVerdict]) -> str:
    """One line on the earlier run's findings that had no inline comment: those that still hold are among
    the findings of this run, the others are gone from the summary."""
    tally = {v: sum(1 for c in carried if c.verdict == v) for v in ("refuted", "confirmed", "undecided")}
    parts = []
    if tally["confirmed"]:
        parts.append(f"{tally['confirmed']} still apply and are among the findings of this review")
    if tally["refuted"]:
        parts.append(f"{tally['refuted']} {'does' if tally['refuted'] == 1 else 'do'} not apply")
    if tally["undecided"]:
        parts.append(f"{tally['undecided']} undecided")
    return f"Earlier findings from the summary re-checked at this head: {len(carried)} ({', '.join(parts)})."


def render_claims(review: Review) -> list[str]:
    """What became of the findings supplied from outside the run: confirmed ones are among the findings above,
    the rest are listed with the reason, so the person who supplied them gets an answer to each. Claims made
    from the earlier run's own inline comments are answered in their threads, not here."""
    claims = [c for c in review.external_claims if not from_earlier_review(c.source)]
    if not claims:
        return []
    src = {c.source for c in claims if c.source}
    where = f" from {', '.join(sorted(src))}" if src else ""
    tally = {v: sum(1 for c in claims if c.verdict == v) for v in ("confirmed", "refuted", "undecided")}
    out = [
        f"### Claims checked ({len(claims)}{where})",
        "",
        f"{tally['confirmed']} confirmed, {tally['refuted']} refuted, {tally['undecided']} undecided. "
        "Confirmed claims appear among the findings.",
        "",
    ]
    for c in claims:
        loc = f"`{c.file}:{c.line}` " if c.file and c.line else f"`{c.file}` " if c.file else ""
        reason = posted(c.reason).strip()
        why = f": {reason[:300].rstrip('.')}" if reason and c.verdict != "confirmed" else ""
        out.append(f"- **{c.verdict}** {loc}{posted(c.title)}{why}")
    out.append("")
    return out


def render_refuted(run: RunResult) -> list[str]:
    items = refuted_candidates(run)
    if not items:
        return []
    out = [
        f"<details><summary>Also considered and refuted: {len(items)} candidate(s)</summary>",
        "",
        "These were raised by a specialist pass and rejected on verification. Listed for transparency; "
        "they are not findings.",
        "",
    ]
    for title, stage, reason in items:
        reason = posted(reason).strip()
        why = f": {reason[:240].rstrip('.')}" if reason else ""
        out.append(f"- {posted(title)} ({stage}){why}")
    out += ["", "</details>", ""]
    return out
