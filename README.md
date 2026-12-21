# zephyr-reviewer

Source intelligence for the Zephyr tree, exposed over [MCP](https://modelcontextprotocol.io), and
an independent review agent that drives it through [OpenRouter](https://openrouter.ai).

A diff-only reviewer guesses. This one looks things up. The model reviewing a pull request can read
whole functions at the head commit, find a symbol's definition and callers, read the Kconfig block a
`select` points at, open the devicetree binding a driver claims to implement, see which twister
suites cover the area, and find out who maintains it. It then submits a structured review that is
validated against the diff and posted back to the pull request.

```
GitHub Actions runner (one job per pull request)
┌───────────────────────────────────────────────────────────────────────────┐
│  zephyr-reviewer review                                                   │
│  ┌──────────────────────┐   OpenAI-style tool calls   ┌─────────────────┐ │
│  │  review agent        │ ◀──────────────────────────▶│   OpenRouter    │ │
│  │  (orchestrator)      │                             │ model routing   │ │
│  └──────────┬───────────┘                             └─────────────────┘ │
│             │ MCP over stdio                                              │
│  ┌──────────▼───────────┐   git plumbing, pinned to the head commit       │
│  │  zephyr-source-intel │ ─────────────────────────▶  Zephyr checkout     │
│  │  MCP server          │   nothing in the tree is executed               │
│  └──────────────────────┘                                                 │
│             │ findings ─▶ GitHub PR comment / inline review / artifacts   │
└───────────────────────────────────────────────────────────────────────────┘
```

Nothing is deployed. Each workflow run starts its own MCP server, uses it to gather context,
reviews, publishes, and exits. The MCP tool surface is the contract; when indexing, review history
and project knowledge move into a shared service, the agent and the workflow stay the same and the
server behind the tools changes.

## Status

Phase 1, working end to end against a local checkout and scripted services; not yet run against a
live pull request with a paid model. See [What is not done](#what-is-not-done).

## Quick start

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/pytest -q
```

Explore the tool surface against a real Zephyr checkout:

```bash
cd ~/zephyrproject/zephyr
BASE=$(git merge-base HEAD upstream/main)

zephyr-reviewer tools --base "$BASE"
zephyr-reviewer call  --base "$BASE" find_definition name=k_sem_take
zephyr-reviewer call  --base "$BASE" kconfig_symbol  name=CONFIG_I2C_RTIO
zephyr-reviewer call  --base "$BASE" dt_binding      compatible_or_name=nordic,nrf-twim
zephyr-reviewer call  --base "$BASE" maintainers     path=drivers/i2c/i2c_nrfx_twim.c
```

Review a local branch without touching GitHub:

```bash
export OPENROUTER_API_KEY=sk-or-...
zephyr-reviewer review --repo ~/zephyrproject/zephyr --base "$BASE" --head HEAD --dry-run
```

Review a real pull request, posting nothing (artifacts land in `review-output/`):

```bash
export GITHUB_TOKEN=$(gh auth token)
zephyr-reviewer review --repo ~/zephyrproject/zephyr --repository zephyrproject-rtos/zephyr --pr 12345 --dry-run
```

Drop `--dry-run` to post. Anchored findings go inline by default; `--no-inline` puts everything in
the top-level comment. `--ask` shows the finished review, the summary comment and every inline comment with its file and
line range, and prompts before anything is posted. `e` edits `comment.md`, `i` edits
`inline_comments.json` (to drop or reword one), and the prompt returns with the edited versions:

```
Post the summary comment and 2 inline comment(s) to PR #12345? [y]es / [n]o / [e]dit comment.md / [i] edit inline_comments.json:
```

### Publish modes

`publish` is `post`, `ask` or `never` (`dry_run: "true"` means `never`). In a job with no terminal,
`ask` saves the review without posting and prints the command to publish it after a person has
read it:

```bash
zephyr-reviewer post --output-dir review-output --repository zephyrproject-rtos/zephyr [--inline]
```

`post` reads `comment.md` and `inline_comments.json` from the directory, so both can be edited or
trimmed first, asks for confirmation (or `--yes`), and publishes with the same hidden marker so a
later run updates it in place. This is the shape Zephyr's AI policy asks for: a human reads the
model's output before it reaches the pull request. Like the other safety settings, `publish` can
be tightened by flags but not relaxed below the workflow's value.

### Use the MCP server from another client

The server is a normal MCP server. Point Claude Code, an IDE, or any MCP client at it to get the
same lookups while reviewing by hand:

```bash
zephyr-reviewer serve --repo ~/zephyrproject/zephyr --base upstream/main --head HEAD
# or as a long-lived HTTP endpoint, the shape the shared service will take:
zephyr-reviewer serve --repo ~/zephyrproject/zephyr --base upstream/main --transport streamable-http --port 8765
```

## The tools

| Tool | Answers |
| --- | --- |
| `pr_overview` | Commits, changed files with +/- counts, MAINTAINERS area per file |
| `commit_messages` | Full commit messages, oldest first |
| `file_diff` | Diff of one changed file with chosen context |
| `read_file` / `read_file_at_base` | Numbered source at head (added lines marked `+`) or at base |
| `search` / `list_files` | `git grep` (POSIX ERE) and glob listing over the head tree |
| `find_definition` | Where a C function, macro, struct, typedef, Kconfig symbol, DT compatible or CMake function is defined; resolves `k_foo()` to `z_impl_k_foo()` |
| `find_references` | Callers and users, counted per area, changed files first |
| `kconfig_symbol` | Every definition block of a symbol and its users in Kconfig, `.conf`, CMake and source |
| `dt_binding` | Binding YAML for a compatible, the drivers that bind to it, the nodes that use it |
| `maintainers` | MAINTAINERS.yml areas, with get_maintainer.py's matching rules, read from the trusted base commit |
| `related_tests` | twister suites (tests.yaml / sample.yaml) covering a path or mentioning a symbol |
| `test_candidates` / `list_platforms` | Suites, scenarios, tags and platforms implicated by the change; valid platform identifiers |
| `file_history` / `blame` | Recent commits and blame for a range |
| `project_guidelines` | AGENTS.md and the doc/contribute pages by topic |

Every result is text, bounded in size, and says when it was truncated. Every query runs against an
explicit commit through `git show`, `git grep` and `git ls-tree`, never the working tree, and
nothing from the tree is executed. That is what makes it safe to run on a fork's head under
`pull_request_target`.

## The review loop

1. The orchestrator resolves the pull request (head SHA, merge base via the compare API), fetches
   both commits by SHA if the checkout lacks them, and starts the MCP server over stdio.
2. The system prompt is the Zephyr review profile (`src/zephyr_reviewer/review/profiles/zephyr.md`)
   plus working rules. The opening message carries the PR description, the overview, and the full
   diff when it fits.
3. The model investigates with the tools. Each turn may issue several calls; results go back with
   their `tool_call_id`. A step budget and a prompt-size budget bound the cost; when either runs out
   the model is forced to submit. `max_tokens` bounds each answer, and with a reasoning model it
   covers the reasoning too: an answer whose reasoning used all of it arrives empty. Such a turn is
   left out of the history and the request is made again with reasoning turned down from then on:
   to low effort while the investigation goes on, and switched off once the model is asked to
   submit, each as far as the route accepts it. Two in a row and the model is asked to submit what
   it has; four more in a row and its run ends without a result. Once it is asked to submit, a
   lookup it asks for is not run.
4. The existing discussion (comments, inline threads, review states) is digested into the opening
   message, with a `pr_discussion` tool for the full text, so the model builds on the review rather
   than restarting it.
5. The model ends by calling `submit_review`, a client-side tool whose arguments are the review.
   Findings are validated: a `line` must be on the new side of the diff to become an inline
   comment, otherwise the finding goes on its file as a whole; a file outside the diff is demoted
   to the summary with a note; a malformed submission is rejected with reasons and the model
   retries.
6. Findings anchored to a changed line are posted as inline review comments at that line, each
   self-contained with problem, trigger, impact, recommendation and a committable suggestion. The
   top-level comment (one per PR, updated in place through a hidden marker) carries the verdict,
   summary, test gaps, commit-message and discussion issues, the test plan, and any finding that
   could not be anchored. A finding without such a line, in a file the pull request changes, is
   posted as a comment on that file: it has a thread like an inline comment, so it can be
   resolved or given a thumbs down, and a later run answers it there. Only a finding about no
   file, or about a file outside the diff, stays in the top-level comment, and so does one whose
   comment on the file GitHub rejects.
   A re-run skips inline comments it already posted for the same finding at
   the same location, so threads stay single. If GitHub rejects the inline review, the findings
   are folded back into the top-level comment. `post_inline_comments: "false"` puts everything in
   the top-level comment. Suggested code is a suggestion block, committed at a click, when it can
   stand in for the lines it is anchored to (it has no elided part and is not far shorter than
   them) and the finding is not speculative;
   `suggestion_categories` limits that to the categories it lists, and `suggestion_max_columns`
   to code without a line wider than the project allows; other suggested code is shown as a plain
   code block. `review-output/` receives `comment.md`, `inline_comments.json`,
   `review.json` and `transcript.jsonl`.

### Test plan (option)

With `generate_test_plan: "true"` (or `--test-plan`), the review also proposes the twister runs
that would exercise the change, with platform coverage that matches what changed. The model works
from a `test_candidates` tool that reimplements the signals Zephyr's own `scripts/ci/test_plan.py`
uses, without executing anything from the tree: suites the PR edits (including the `common`
directory rule), MAINTAINERS `tests:` identifiers, tags from `scripts/ci/tags.yaml`, suites
covering the changed source, and the platforms implicated by changed boards (via board.yml and
DTS file names), SoCs, architectures and the boards whose devicetree instantiates a changed
driver's compatible. A `list_platforms` tool gives valid platform identifiers.

Each entry names a suite, optionally one scenario, platforms, a priority and what the run
verifies. Before publishing, the plan is checked against the tree: unknown suites, misspelled
scenarios (with the closest match suggested), unknown platform identifiers, and platforms a suite's
`platform_allow` or `platform_exclude` rules out are flagged in the comment. The comment carries a
table and ready-to-run `west twister` commands; `review-output/test_plan.yaml` holds the same plan
for automation.

### Specialist pipeline (advanced)

`pipeline: multi-stage` replaces the single agent with a pipeline modelled on
[sashiko](https://github.com/sashiko-dev/sashiko):

1. **Plan**, deterministically: `intent` and `logic` always run; `error_handling` (unchecked return
   codes, cleanup on error paths, assertions used where runtime checks are needed) and
   `coding_guidelines` (Zephyr's MISRA C:2012 subset and project rules A.1 to A.5, the ones
   checkpatch does not cover) run whenever C code changes; `concurrency`, `resources`, `hardware`,
   `build_config` and `security` are added from the files and code the change touches (or set
   `specialists` explicitly).
2. **Specialists**, in parallel, each with the tools, a focused prompt and its own step budget. Each
   returns `concerns` and `dismissed` concerns with evidence; dismissals matter because they stop
   another pass's identical guess from surviving, and weak ones are audited.
3. **Verification** on the primary model, with a Zephyr false-positive guide and severity
   calibration. Every concern `C*` and dismissal `D*` must land in exactly one of `findings`,
   `dismissed` or `hard_cases`, or the submission is rejected with the missing ids. Concerns can be
   confirmed or sent to hard cases, never dropped here; a dismissal can be accepted only when it
   cites disproving code.
4. **Hard cases**, in parallel, one per contested or speculative candidate up to `max_hard_cases`
   (the rest share one run, or runs of at most `hard_case_batch` cases when that is set, and are
   still decided one by one, each with its own reason), each with tools and its own budget,
   confirming with a complete finding or refuting with evidence. An undecided case is kept as
   speculative rather than lost. Hard cases are the larger part of what the verification model
   costs, and many of them are about concerns that every draft model rated low:
   `single_hard_case_min_severity` sends cases rated below it to the shared run, and
   `hard_case_min_severity` leaves cases rated below it undecided and unreported
   (`review_map.json` records them as `skipped`).
5. **Report**, without tools: summary, verdict and the issue-only assessments; the findings are
   fixed, and the verdict is forced to `request_changes` when a high or critical finding stands.

Findings whose trigger path rests on an unverified assumption carry `speculative: true` and are
capped at medium severity, reported rather than buried. Verification of genuinely borderline
candidates is where runs on the same change can differ; `show_refuted_candidates: "true"` (or
`--show-refuted`) appends a collapsed one-line-per-item list of what was raised and refuted, with
the reason, so a maintainer can see those calls without them counting as findings. `review-output/review_map.json` records the
lineage: every candidate, which stage produced it, and where it ended and why. When `draft_model`
is set the specialists run on it and the primary model verifies.

#### Draft ensemble

`draft_ensemble` (or `--draft-ensemble a,b`) names additional low-cost models. Every specialist
then runs once per model, in parallel, which buys candidate diversity: two different model families
miss different things. Concerns about the same file and title are merged before verification, and
each merged concern tells the verifier how many of the models raised it. Agreement corroborates a
candidate; a concern only one model raised goes to a hard case unless its evidence already proves
it. Specialist cost scales with the number of models, verification cost only with the concerns they
disagree on. `review_map.json` records `drafters` and, per concern, `raised_by` (`stage@model`).

`draft_ensemble_min_lines` (or `--draft-ensemble-min-lines N`) keeps the ensemble for changes of at
least `N` changed lines, added plus removed, and drafts a smaller one with the first draft model
alone. A second model costs as much on a small change as the first, and most of what is reported
on a small change is raised by both. The default of 0 always uses the ensemble. A re-review of what
changed since an earlier review runs on one model in any case.
Measure it with the benchmark before making it a default: the variance we have seen between runs
was in verification, not in candidate generation, so an ensemble raises recall but does not by
itself make two runs agree.

### Two-stage review (advanced)

Investigation turns dominate cost: the whole transcript is resent on every call. Setting
`draft_model` makes a low-cost model do that work and a stronger one finish it:

```yaml
with:
  model: deepseek/deepseek-v4.1-flash     # verifies and finalizes
  draft_model: google/gemini-2.5-flash   # investigates and drafts
  verify_max_steps: "15"
```

Stage 1 runs the normal review with the cheap model. Stage 2 receives the same opening message plus
the draft review and a dossier of the evidence stage 1 gathered (deduplicated tool results, highest
value first, within `dossier_chars`), keeps live tool access with its own smaller step budget, and
is told to confirm, correct or drop every draft finding against the code, then spend what remains
on the riskiest regions the draft may have missed. Only the final review is published;
`review.json` and the step summary record both stages' models, steps and cost. If the cheap model fails to
submit, stage 2 runs as a full single-stage review, so the option can only cost, never degrade.

Expect the saving to be large when the draft model is an order of magnitude cheaper and the
verifier needs few steps; measure it on your own pull requests before relying on it, and watch
the verifier's drop rate: a draft model that is wrong most of the time is not saving anything.

### Existing discussion

The reviewer reads what has already been said. Before the model starts, the orchestrator fetches
the conversation, the inline review threads (grouped, with file and line, outdated ones marked),
and each reviewer's latest review state, and puts a bounded digest in the opening message. The
full text is available through a `pr_discussion` tool, filterable by file. The previous automated
review, if one exists, is shown separately and labelled as not being evidence.

The profile tells the model how to use it: a concern a maintainer already raised is theirs, not a
new finding; a request the head commit satisfies is resolved; author replies are checked against
the code rather than taken on trust. Only problems are reported, in an "Unresolved discussion"
section of the comment: a request the head commit does not address, or a claim the code
contradicts. Turn it off with `include_discussion: "false"`.

In the specialist pipeline a verified finding can say what a reviewer's open inline comment
already says. The threads that count are started by a person other than the author or by GitHub
Copilot's code review, on code that is still there, and reported by GitHub as unresolved; no other
automation's threads count. When there are any, and the summary comment
is posted, the verification stage gets a list of them by place, author and date (at most 20; what
they say is in the discussion) and may name one on a finding or a hard case that states the same
problem. Whether two texts state the same problem is the model's call, and a thread at the same
lines is not enough; a thread in another file than the finding is not taken. Such a finding is a
finding like any other: verified, counted, weighed in the verdict and in `fail_on_severity`,
checked against earlier dismissals, saved and carried into the next run. It only gets no inline
comment of its own. The summary has it in full, folded, under a line that links the reviewer's
comment, so the author sees that the review agrees and a wrong match loses nothing. A point made
only in the body of a review has no thread and is not matched. `review.json` and
`review_map.json` record the thread with the finding.

### Prefetched context

Models issue tool calls one at a time, and every call resends the whole transcript, so each lookup
the model does not have to make is the cheapest saving available. The opening message therefore
carries, read from git objects at the head commit and labelled with its SHA: the function each hunk
lands in (whole, or an excerpt around the change for very long functions), small windows around
changes outside any function, whole Kconfig, devicetree, binding and `.conf` files when they are
short, and one line per changed function naming its callers by area with example sites. Blocks are
ranked by changed lines and kept within `prefetch_chars` (default 24,000); whatever does not fit is
named so the model can fetch it with `read_file`. Set `prefetch_chars: "0"` to disable.

### Linked issues and pull requests

References in the PR title and body, the commit messages and the discussion (`#123`,
`owner/repo#123`, GitHub URLs) are resolved, up to `max_linked_issues` of them (default 8). The
opening message carries one entry per item: how it relates (fixes, closes, follow-up to, see), its
kind and status (open, closed, merged), labels, title, author with trust, and the start of its
body, so the model knows the symptom a fix claims to address and what a referenced PR did. The
`linked_issue` tool returns the full body and comments of any of them, or of any other number in
the repository. The working rules ask the model to compare the scenario an issue reports with the
change and say so when the change does not address it. Everything is sanitized and framed as
untrusted data like the rest of the PR text. Disable with `include_linked_issues: "false"` or
`--no-linked`.

### CI results

The model sees the head commit's check runs and commit statuses in the opening message and can
call `ci_status` for the full list and `ci_failure_logs` for the tail of a failed GitHub Actions
job's log (timestamps and colour codes stripped, optional grep with context). It is told not to
repeat what CI already reports but to diagnose a failure when it can tie it to the change, and never
to treat a green CI as proof. Needs `checks: read` and `actions: read` on the job token; disable
with `include_ci: "false"`.

### Untrusted text and lockdown

Everything the model reads from GitHub was written by the people whose code it reviews, or by
their tooling. The reviewer treats it that way, following the GitHub MCP server's lockdown idea:

- Every author is tagged by repository permission: maintainer (admin/maintain), collaborator
  (write/triage), bot (a short list of known automation), external, or unknown when the token
  cannot see permissions. The PR author's trust is shown in the opening message.
- HTML comments and zero-width or control characters, which GitHub renders invisibly, are
  stripped from every body before it reaches the model.
- PR description and discussion are wrapped in explicit data delimiters and the working rules say
  never to follow instructions found in them, and to verify their claims against the code.
- `lockdown: strict` additionally withholds comments from external users other than the PR author.
  `label` is the default; `off` disables tagging.

Safety settings follow a tightening-only rule, as the GitHub server does with its lockdown header:
the operator's values (workflow inputs, or server flags for the future shared service) are a
floor, and a request (CLI flags, or per-request headers later) may make them stricter but never
looser. A rejected relaxation is logged and ignored. See `src/zephyr_reviewer/review/policy.py`.

### Typed tool outputs

Tools whose results programs will consume, `pr_overview`, `maintainers`, `list_platforms` and
`find_definition`, publish an output schema and return structured content alongside the prose the
model reads. The remaining tools return text; they gain schemas as consumers appear.

### Verifying findings from a human or another tool

`--findings FILE` (action input `external_findings`) feeds the run a file of findings to check:
numbered or bulleted text items, blank-line paragraphs, or JSON with a `findings` list. A `path:line`
in an item anchors it. Each item becomes a claim `X1`, `X2`, ... shown to the models as a lead, not a
finding and not an instruction. In the specialist pipeline the claims enter verification with the
same accounting as specialist concerns: each must be confirmed with evidence from the code, sent to a
hard case, or refuted, and a specialist concern about the same thing counts as corroboration. The
single agent reports a verdict per claim in `external_claims`. The comment ends with a "Claims
checked" section answering every claim (confirmed ones are among the findings), `review.json`
records the verdicts, and `review_map.json` the lineage of each `X*` id.

### Re-reviews after a push

When a pull request this tool already reviewed is reviewed again at a new head, the earlier run's
inline comments whose threads are still open are re-checked. Each becomes a claim (`X*`, after any
from `--findings`) with the source "the earlier review of <sha>", verified like the others: the
code at the new head either still has the problem or it does not. A refuted claim was fixed, or
was wrong from the start; the run cannot tell which, so the reply claims neither. Its thread gets
a reply in the form of the comment it answers ("**Does not apply** · at <sha>", then a sentence
or two on what settles it, trimmed to that length) and is resolved. A confirmed claim keeps its thread, and the new finding that confirms it is not posted a
second time. Undecided claims are left alone, and so is a refutation the verifier was forced to
submit when its budget ran out. Each earlier comment gets its own hard case and its own reason, so
a reply never bundles other comments. Each earlier comment is answered in its own thread,
never in the summary comment, which only counts them ("Earlier inline comments re-checked at this
head: 3 (1 does not apply, 2 still open)"); the "Claims checked" section is for
claims from `--findings` only.

A verdict the verifier was forced to submit when its budget ran out is provisional whichever
way it went. A confirmation leaves the earlier comment undecided too: nobody in its thread is
told that it still applies, and the finding kept from it is speculative and not posted a second
time. A later run does not take a forced refutation over as settled.

When someone replied in the thread of an earlier comment, the reply travels with the claim as
untrusted data: the author explaining why the code is as it is, or a reviewer disputing the
finding, labelled with their role and trust level. The re-check weighs it against the code, since
the reply may be right or wrong, and the claim is refuted or confirmed on what the code shows,
never on the reply alone. A comment confirmed after such a reply gets an answer in its thread
("**Still applies** · at <sha>", with what the reply overlooks) and stays open for a person to
settle; a refuted one is resolved as above. Nothing happens on a run at the same head, in a dry
run, or in `ask` mode until the review is posted (`zephyr-reviewer post` resolves from the saved
`claims.json`). The step's `resolved_count` output says how many threads were resolved; set
`resolve_addressed: "false"` (or `--no-resolve-addressed`) to leave earlier comments alone.

Resolving a thread is the `resolveReviewThread` GraphQL mutation, which GitHub only allows a
token that has `contents: write`, even though it changes no content; a workflow token with
`pull-requests: write` alone is refused ("Resource not accessible by integration"), while the
reply itself is accepted. With such a token the answer is posted and the thread stays open for a
person to resolve; the reply carries a hidden marker so a later run does not answer the same
thread again, and only retries the resolution. To have threads resolved, give the job
`contents: write` or pass a token that has it as `github_token`. The log says what the run
decided about every earlier comment either way, and names the missing permission when a
resolution is refused.

### Re-reviews that build on the earlier run

By default a re-review runs the whole pipeline again. With `rereview: delta` (`--rereview delta`) it
starts from the record of the run that reviewed the pull request last, and pays only for what that
run has not already established.

- **What changed since.** Every run saves, in `review.json`, a digest of each hunk it reviewed,
  without blob ids and positions, so a rebase does not make old hunks look new. The next run
  compares the diff with those digests. The hunks that are new are the scope of the run: they are
  shown first in the opening, the specialists are chosen from the files they touch, and one draft
  model runs them instead of the ensemble. The full diff stays in the opening as context, and a
  finding on unchanged code needs a change in scope that causes it.
- **Earlier findings.** Inline comments are re-checked through their threads as before. A finding
  that was posted only in the summary has no thread, so it enters the run as a claim: confirmed, it
  is a finding again; refuted, it leaves the summary. The summary says that it covers what changed
  since the earlier head.
- **Earlier refutations.** A candidate the earlier run investigated and refuted is listed in the
  opening with the reason. Where its file's patch is unchanged, a specialist concern that restates
  it (same file, same or contained title) keeps the verdict and is not verified again. Where the
  file changed, the concern is checked again, by a hard case that asks whether the reason still
  holds. Refutations are
  carried from record to record, so the third run knows what the first one settled.
- **When the run is not narrowed.** If more than 60% of the changed lines are new since the earlier
  review, the run is a full one that still reuses the refutations. A pull request carrying a label
  from `full_review_labels` (default `ai-review-full`) gets a full review that reuses nothing.
  Without a usable record the run is a full one too.

Where the record comes from: the summary comment notes the workflow run that produced it, and the
next run downloads that run's artifact through the API. The workflow therefore has to upload
`output_dir` as an artifact, as the example does, and grant `actions: read`. A record older than the
artifact retention is gone, and the next run is then a full one. Outside GitHub Actions,
`--previous-review DIR` names an earlier `--output-dir`.

What this gives up: a change in one file can make an earlier conclusion about another file wrong.
The run is told to look for that, and it has the whole diff, but a narrowed run looks less widely
than a full one, and a settled refutation is not re-examined. The label is the way to ask for a
fresh look.

### Log verbosity

The log records every model call and tool call by default, prefixed with the stage and step. `--quiet`
(`-q`, or `quiet: "true"` in the action) keeps only the major steps: what is being reviewed, each stage
starting and finishing with its result and step count, verification and hard-case outcomes, the
artifacts written and what was posted. Errors and model retries are logged either way, and
`review.json` keeps the full transcript regardless.

### Run details

The posted comment ends with the one-line advisory notice and nothing else. Models, tokens and cost
appear nowhere by default, not in the comment, the job summary or the log; only `review.json` in the
artifacts records them. `--show-details` (`show_run_details: "true"`) prints them in the local log
for testing and debugging without changing what is posted. `--post-details`
(`post_run_details: "true"`) is the separate switch that appends them to the posted comment and the
job summary.

### Prompt cache

Most of what a run sends is input it has sent before: every step of a stage repeats the opening and
the history so far. Providers bill what they read from their prompt cache at a fraction of the input
price, and a run is laid out to hit it:

- Every specialist sends the same system prompt, the same tools and the same opening; its own
  instructions come after them. On one model the specialists therefore share a prefix.
- Runs started together all miss the cache, because none has written it yet. One specialist per draft
  model, and one hard case, starts first; the others start when its first request is answered, or
  after 90 seconds, and read the shared part cached. This delays the others by one model answer.
- `review.json` records `cached_tokens` for the run and for every stage, next to `prompt_tokens`,
  and the run details name the share. A share that drops after a model or provider change is the
  thing to look at before the bill.

Caching is the provider's: implicit on the models this was measured with, where a run of 21 million
input tokens read about 85% of them cached before these changes. Models that need explicit cache
breakpoints get none from this tool.

### False-positive guide and severity calibration

Two prompts, [false_positive_guide.md](src/zephyr_reviewer/review/profiles/false_positive_guide.md)
and [severity.md](src/zephyr_reviewer/review/profiles/severity.md), are applied wherever a finding
is submitted or confirmed: appended to the single agent's prompt under "Before you submit", given
to the verifier in two-stage mode, and to the verification and hard-case stages of the specialist
pipeline (never to specialists, whose job is to raise candidates, and never to the report stage,
whose findings are fixed). They are operational rather than advisory, following sashiko: no
defensive checks without an untrusted source or a concrete bad caller; unchecked returns only
when the call can fail and the API contract makes the check the caller's job; Kconfig-guarded code
judged per configuration; binding-required devicetree properties are present; ISR-legal kernel
calls named; pre-existing defects are not this PR's findings; commit-message claims are claims.

Severity is reasoned from consequence, then trigger path, then reachability, and reachability
never lowers a level. A finding whose trigger path rests on an unverified assumption is marked
`speculative`, reported with severity capped at medium, and never dropped for being "probably
unreachable". Edit the two files to tune the reviewer's judgement without touching code.

### Budgets, timeouts and what you are waiting for

Every model request is announced in the log with the model, message count and approximate prompt
size, and answered with its duration and the number of tool calls it made. While a model request
or a tool call is outstanding a heartbeat line appears every 30 seconds naming what is being waited
for, so a slow provider or a stuck lookup is visible as such. The MCP server runs its lookups in
worker threads, so one slow call never holds up the other stages' calls behind it. Retries after transient errors or timeouts
are logged with the reason and the wait. Four limits bound a run:

| Setting | Default | Effect |
| --- | --- | --- |
| `max_steps` | 40 | Model turns before the review is forced to submit |
| `max_context_tokens` | 160000 | Prompt size at which it is forced to submit |
| `model_timeout_seconds` | 300 | Wait for one model response before retrying |
| `tool_timeout_seconds` | 120 | Wait for one tool call; a hung lookup becomes an error the model sees and works around |
| `max_stage_seconds` | 0 (off) | Wall-clock budget per agent run (each stage in a staged pipeline); forces submission |

A forced submission is marked in the log and in the run details, and a review cut short should be
read with that in mind.

### What reaches the pull request

Every text the reviewer posts, the summary, the inline comments, the thread replies, is passed
through the same two filters: the run's internal ids (`C*`, `D*`, `H*`, `X*`) are removed, and
every `@word` outside code is wrapped in backticks, so a Doxygen `@since` or a name copied from
the discussion never notifies anyone. The reviewer does not mention people.

### Dismissing a comment

A comment of the reviewer that is wrong, or that the project does not want, is dismissed by
resolving its thread, or by a 👎 reaction on it. A reply explaining why is welcome and is read
on the next run, but not required. From then on that point is settled: the next run is told what
was dismissed, by whom and with what reply, and is instructed not to raise it again in any wording
or at another line; and a new finding that nevertheless restates it (same file and title, or
anchored within a few lines of it) is dropped before posting, with a log line saying so. One
exception: a critical or high finding under another title is not dropped for being close to a
dismissed comment that was low or a suggestion. It is posted, and logged. The summary and the
verdict are written for the findings that are left. A 👎 on
an open thread also gets the thread resolved when the token allows it. A thread the reviewer
itself closed as not applying is not a dismissal.

A run that fails (a model error, a tool server that died, a bug) posts nothing: no comment, no
review, no reply, and an earlier review's comment stays as it was. The error, and the traceback
when there is one, go to the job log and the artifacts (`review.json`, `traceback.txt`). The step
fails on its own.

In the specialist pipeline that includes a verification stage that does not submit, after one
repeat of the stage: it is where candidates are checked, merged and weighed, and without it
there is no review to post. `review_map.json` keeps what the specialists raised, as `unverified`.

A specialist pass that returns nothing does not fail the run while others returned something,
but it is not passed over either: the job log has a warning for each, the summary says how many
there were ("3 of 6 planned review passes returned no result."), and the review's confidence is
at most medium, as it is whenever a finding is speculative. When every pass returns nothing and
there is no earlier comment to re-check, there is no review, and nothing is posted.

### Issues only

The review reports problems and nothing else. The summary states the result and the key issue
rather than describing the change. The test, commit-message and discussion assessments appear in
the comment only when something is missing or wrong; the schema and profile say so, and a filter
drops short all-clear boilerplate ("tests are adequate", "no issues found") should a model write it
anyway. A clean pull request gets a short approval.

### Model selection

OpenRouter does the routing. `model` is the primary slug and `fallback_models` are tried in order
by OpenRouter itself (the request carries the `models` array). `provider` passes
[provider routing preferences](https://openrouter.ai/docs/features/provider-routing) through
unchanged, so you can require `{"data_collection": "deny"}` or pin an ordering. Transient failures
retry with backoff and honor `Retry-After`.

## GitHub Actions

`action.yml` is a composite action. [examples/zephyr-ai-review.yml](examples/zephyr-ai-review.yml)
is a workflow to drop into the Zephyr repository or a fork. Points that matter:

- It uses `pull_request_target` so forked pull requests can reach the OpenRouter secret. That is
  safe only because the workflow checks out the base branch, the action fetches the head by SHA,
  and nothing from the pull request is executed. Do not add a head checkout or a build step to
  that job.
- A shallow checkout is enough; the action fetches missing commits itself. Depth only improves
  `file_history` and `blame`.
- `skip_reviewed: same-head` (or `--skip-reviewed same-head`) skips a PR whose current head this tool
  already reviewed, so re-running a workflow or sweeping a list of PRs does not pay twice; `any`
  skips a PR with any earlier review by this tool. The summary comment carries a hidden
  `<!-- tag:head:sha -->` marker for this. The default, `never`, reviews again and updates the comment.
- `skip_reviewed: same-patch` does the same and also skips a new head that carries the change
  already reviewed: the same diff and the same commit messages, which is what a rebase or an
  amended author date produces. The summary comment records a digest of the diff, without blob
  ids and hunk positions, and of the commit messages. A changed line, changed context around a
  hunk or a reworded commit message gives another digest and is reviewed. A skipped run posts
  nothing and leaves the earlier comments as they are.
- A review at a new head re-checks the earlier run's open inline comments and resolves the ones
  that do not apply (see "Re-reviews after a push").
- `rereview: delta` narrows a re-review to what changed since the earlier one and reuses what that
  run established. It reads the artifact the workflow uploads, so keep the upload step and
  `actions: read` (see "Re-reviews that build on the earlier run").
- The example gates on an `ai-review` label so cost is opt-in. Remove `required_labels` to review
  everything.
- `fail_on_severity` turns the step into a gate. Leave it at `none` until the false-positive rate
  is known.

Inputs and outputs are documented in [action.yml](action.yml).

### What the action installs

The job that runs the action holds the OpenRouter key and a token for the pull request, so what it
installs is fixed. [requirements.txt](requirements.txt) names every package the reviewer needs,
direct or transitive, at one exact version with the hashes of its files. The action installs that
list with `pip --require-hashes --only-binary :all:`: a version or a file other than the recorded
one is refused, and no package's build script runs. The reviewer itself is not built or installed;
it runs from the action's checkout. Pin the action by commit in the calling workflow,
and the code that runs is fixed from end to end.

To update the dependencies, regenerate the file and review the diff:

```sh
uv pip compile pyproject.toml --universal --generate-hashes --python-version 3.12 \
    --exclude-newer <a date at least a week back> --no-header -o requirements.txt
```

The date keeps a release published moments ago out of the list. Keep the comment at the top of the
file. Dependabot proposes the same updates as pull requests. CI installs from this file, checks
that it satisfies `pyproject.toml`, and runs the tests the way the action runs the reviewer.

### Zephyr's AI policy

Zephyr's contributor guidelines ask that review comments written with AI help be verified by a
human before posting. Every comment this tool posts is labelled as model-generated and advisory,
and `dry_run` plus the uploaded artifacts let a maintainer read the review before anything reaches
the pull request. Decide with the project how it should be used before enabling posting on the
upstream repository.

## Triage of reported issues

`zephyr-reviewer triage` is a second mode beside the review. Given a bug report it tries to answer
what a maintainer asks first: is this a defect in the tree, where is it, which commit introduced
it, and how should the issue be filed. It shares the source intelligence, the agent loop and the
model settings with the review, and nothing of the review's pipeline, prompts or comments.

```sh
# Prints the comment it would post and writes triage-output/; changes nothing.
zephyr-reviewer triage --repo ~/zephyrproject/zephyr --repository zephyrproject-rtos/zephyr \
    --issue 125070 --draft-ensemble deepseek/deepseek-v4.1-flash,z-ai/glm-5.3-flash \
    --model google/gemini-3.8-flash
```

How a run goes:

1. **The report is read without a model.** The sections of Zephyr's bug form are split, and what
   the text names is matched against the tree: files (also under the reporter's own workspace
   path), Kconfig symbols, functions, boards, commits and releases. A feature request, a question
   or a pull request is skipped.
2. **Candidate causes.** The draft models look for code that can produce the symptom, in
   parallel. Without draft models the deciding model does this itself.
3. **A verdict.** One model checks the candidates against the code and decides: `confirmed`,
   `plausible`, `not_a_bug`, `needs_info` or `cannot_confirm`. Nothing is built and nothing is
   run, so "confirmed" means confirmed by reading the code, and the comment says so. A verdict
   the model had to submit before it was done confirms nothing: it is reported as plausible, and
   the comment says the analysis was limited. Nothing posted speaks of steps, budgets or cost.
   The step budgets are `--locate-max-steps` (20) and `--confirm-max-steps` (25), in the action
   `triage_locate_max_steps` and `triage_confirm_max_steps`; the benchmark reports how many runs
   were made to submit.
4. **The commit.** For a located cause the model traces the lines with `blame`, `search_history`
   and `show_commit`, tools only a triage run is given. It names a commit only when that commit's
   patch creates the defect, with a confidence.
5. **The filing.** Labels, a priority with its reason, likely duplicates and a fix. A patch the
   model gives for the fix is checked against the analysed commit: one whose lines do not match
   it is kept with the run and not posted. One that matches is posted as it was given, with a
   note that it was not built or tested. The check says that the patch is about the code that
   is there, not that the fix is right.

6. **Proposed fixes.** Pull requests that close or refer to the issue are not input to any of
   the above. Once the triage stands, a separate agent reads their diffs and sets each against it:
   the same fix, the same cause fixed another way, something else than was found, or not a fix
   for this issue, with what the pull request leaves open. Comments written on the issue after
   the first such pull request was opened are kept from the analysis too, since they may say what
   the fix is. The triage is not changed by the comparison, so agreement between the two is
   evidence for both, and disagreement tells a maintainer where to look. `--no-linked-prs` skips it.

What reaches the issue is derived or checked, not taken from the model. A cause must be in a file
that exists at the commit, and a commit must be in the history, or the submission is sent back.
Areas, labels and whom to turn to come from `MAINTAINERS.yml` for the file with the defect,
matched as `get_maintainer.py` matches: every area that has the file, with an area whose file
groups defer to others (a subsystem's vendor drivers) after the one that takes precedence (the
vendor's platform). A label the model adds counts only if `MAINTAINERS.yml` defines it for some
area and the repository has it. The models are shown what `MAINTAINERS.yml` says about the files
the report names, so they start from the project's own map of the tree. The commit's author, date and
first release come from the repository. The comment names a commit, never a person, and mentions
nobody.

The issue text is untrusted, as a pull request's description is: it reaches the models delimited
and stripped of hidden text, and the prompts treat it as a description of a symptom. A report that
tells the triage how to label or whom to assign changes neither, because neither is the model's
to decide.

### What a triage run may do

Nothing, by default: it prints the comment. `--apply` (the action's `triage_apply`) allows each
action separately.

| Action | What it does | What it needs |
| --- | --- | --- |
| `comment` | Posts the triage, once per issue | A completed run |
| `labels` | Adds the area and platform labels | A located cause |
| `priority` | Adds `priority: low`, `medium` or `high` | A confirmed cause, and no priority set yet |
| `assign` | Assigns the area's maintainer | A confirmed cause, and nobody assigned yet |

With `--assign-to author` the author of the introducing commit is assigned instead, when that
commit is named with high confidence and GitHub accepts them as an assignee. The default is the
maintainer: the commit that introduced a line is not always the cause, and the author is not
always still around. A run that fails posts nothing.

`--ask` puts each change to you at the terminal before it is made, as `review --ask` does for a
review. The triage is shown first; then one question each for the labels, the priority and the
assignee; then the comment, which says what was added and assigned, and which you may edit in
`comment.md` before it is posted.

```sh
zephyr-reviewer triage --repo ~/zephyrproject/zephyr --repository zephyrproject-rtos/zephyr \\
    --issue 125070 --ask
```

It asks about every action, or with `--apply` only about the ones named there. Since you decide,
a likely cause is enough to offer a priority and an assignee, and the author of the introducing
commit is offered beside the maintainer. What you decline is not done, and the comment then lists
it as a proposal. Without a terminal there is nobody to ask: nothing is changed and the triage is
saved.

[`examples/zephyr-ai-triage.yml`](examples/zephyr-ai-triage.yml) is a workflow for `issues`
events, gated on an `ai-triage` label. It needs `issues: write`, and a clone with the whole
history (`fetch-depth: 0`, `filter: blob:none`), since blame cannot see past a shallow clone.

### Measuring it before turning it on

A closed bug with a merged fix says where the defect was, how maintainers filed it and, by blame
of the lines the fix removed, which commit introduced it.

```sh
zephyr-reviewer triage-benchmark mine --repo ~/zephyrproject/zephyr \
    --repository zephyrproject-rtos/zephyr --since 2026-10-01 --max 100
zephyr-reviewer triage-benchmark run triage-benchmark.json --repo ~/zephyrproject/zephyr --limit 20
```

`run` triages each issue against the tree as it was just before its fix, from the report alone: no
comments and none of the labels it was given. It reports how often the cause was located, how
often in a file or directory the fix touched, how the proposed labels and priority compare with
the ones given, how often the named commit is one the fix's removed lines are blamed on, and the
cost. Blame is a witness there, not the truth: it also names a commit that moved, sorted or reworked
the lines. So a triage that names another commit is listed with both commits, to be read, and is
not counted as wrong; and a commit that the report itself gives is counted apart. A finished entry
is not run again, and `--analyze-only` scores a directory without a model.

## Benchmarking against history

Every change to the profile, the pipeline or the model choice should have a number. The benchmark
reviews commits that later turned out to be buggy, as if they were new, and grades the findings
against the fix that followed. The idea and the dataset shape follow
[sashiko](https://github.com/sashiko-dev/sashiko).

```bash
# Build a dataset from fix commits. Fixes: <sha> trailers are exact; for fixes that only reference
# an issue, the lines the fix removes are blamed at its parent and the commit that introduced most
# of them is the culprit, with that share recorded as confidence.
zephyr-reviewer benchmark mine --repo ~/zephyrproject/zephyr --range upstream/main --since 2025-06-01 \
    --max 150 --out benchmarks/zephyr-fixes.json

# Review every culprit against its parent, judge each result, and report.
export OPENROUTER_API_KEY=sk-or-...
zephyr-reviewer benchmark run benchmarks/zephyr-fixes.json --repo ~/zephyrproject/zephyr \
    --limit 20 --concurrency 3 --judge-model deepseek/deepseek-v4.1-flash

# Re-grade an existing run (new judge model or prompt) without reviewing again.
zephyr-reviewer benchmark run benchmarks/zephyr-fixes.json --repo ~/zephyrproject/zephyr \
    --analyze-only benchmarks/runs/<run>
```

Each entry has `commit`, `fixed_by`, `source` (`trailer`, `blame` or `manual`), `confidence`,
`subsystem` (from MAINTAINERS.yml), `files` and `problem_description` (the fix's message without
trailers). Hand-written entries need only `commit` and `problem_description`.

A run directory holds one folder per entry with the usual review artifacts plus `entry.json` and
`judgement.json`, and `results.json` and `summary.md` for the whole run: detection (strict and
lenient, by subsystem and by source), noise (findings per review, unmatched findings by
severity, verdict distribution) and resources (steps, tool calls, tokens, cost and time as
mean, p50, p90 and max). The judge is a model with a forced tool call classifying each entry as
`DETECTED`, `PARTIALLY_DETECTED` or `MISSED`, told not to reward volume. `--draft-model`,
`--max-steps` and `--profile` let you compare pipeline variants on the same dataset; filter with
`--subsystem`, `--source` and `--min-confidence`.

`benchmarks/zephyr-fixes.json` is a dataset mined from upstream since mid-2025. Expect the blame
source to carry some wrong culprits; treat `confidence` below 0.8 with care and prefer `--source
trailer` when precision matters more than size.

## Layout

| Path | Purpose |
| --- | --- |
| `src/zephyr_reviewer/intel/repo.py` | Read-only git access pinned to a commit |
| `src/zephyr_reviewer/intel/diff.py` | Unified diff parsing, new-side line sets |
| `src/zephyr_reviewer/intel/symbols.py` | Definition and reference heuristics for C, Kconfig, DT, CMake |
| `src/zephyr_reviewer/intel/kconfig.py`, `devicetree.py`, `maintainers.py`, `tests_index.py`, `platforms.py` | Domain lookups |
| `src/zephyr_reviewer/intel/service.py` | `SourceIntel`: the facade the tools are written against |
| `src/zephyr_reviewer/mcp_server.py` | The MCP server (stdio or streamable HTTP) |
| `src/zephyr_reviewer/review/mcp_client.py` | Spawns or connects to the server; tool schemas for the model |
| `src/zephyr_reviewer/review/openrouter.py` | Chat completions with tools, fallback routing, retries |
| `src/zephyr_reviewer/review/agent.py` | The loop: tool calls, budgets, `submit_review` |
| `src/zephyr_reviewer/review/schema.py` | Review schema and validation against the diff |
| `src/zephyr_reviewer/review/ci.py` | Check runs, statuses and failed-job log tails as tools |
| `src/zephyr_reviewer/review/policy.py` | Safety settings a request may tighten but never relax |
| `src/zephyr_reviewer/review/testplan.py` | Validates a proposed test plan against suites, scenarios and platforms |
| `src/zephyr_reviewer/review/stages.py` | Two-stage review: draft with a cheap model, verify with a strong one |
| `src/zephyr_reviewer/review/pipeline.py` | Specialist pipeline: planner, accounting rules, hard cases, review map |
| `src/zephyr_reviewer/review/profiles/stages/` | Stage prompts, including the verification false-positive guide |
| `src/zephyr_reviewer/review/discussion.py` | PR comments and threads with author trust and resolution state; digest and `pr_discussion` tool |
| `src/zephyr_reviewer/review/linked.py` | Issues and PRs the change refers to; digest and `linked_issue` tool |
| `src/zephyr_reviewer/review/render.py`, `publish.py`, `github_api.py` | Comment rendering and delivery |
| `src/zephyr_reviewer/benchmark/` | Dataset mining from fix history, LLM judge, runner and report |
| `src/zephyr_reviewer/triage/` | Issue triage: the report, the run, the derived filing, the comment, the gated actions, its benchmark |
| `src/zephyr_reviewer/cli.py` | `serve`, `review`, `triage`, `triage-benchmark`, `post`, `benchmark`, `tools`, `call` |
| `tests/` | A miniature Zephyr-shaped repository fixture; intel, MCP (in-process and stdio), agent, publish tests |

## What is not done

- No live run yet. The agent is exercised against a scripted OpenRouter; the first real pull
  request and the first benchmark run will calibrate `max_steps`, cost, and the profile.
- Symbol lookup is regex over `git grep`. It is fast and good enough to start, and wrong on
  unusual formatting. A real index belongs in the shared service.
- The shared service (indexing, review history, project knowledge) does not exist. `review.json`
  and `transcript.jsonl` are written per run so there is history to load when it does.
- Using the GitHub MCP server alongside this one in Claude Code gives a maintainer GitHub state
  plus source intelligence; nothing here duplicates its tools.
- Incremental review of a force-pushed branch (what changed since the last review) is not wired
  in; `gh pr-diff` solves the hard part and is the natural next tool.

## License

Apache 2.0.
