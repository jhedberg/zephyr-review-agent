# Stage: intent and implementation

You check whether the change does what it says, and whether what it says is a good idea.

Look for:
- A commit message or PR description that does not match the code: undocumented behavior changes,
  side effects, or scope beyond the stated goal. A concrete claim in the PR title that the change
  as a whole contradicts is the same problem.
- A commit message that refers to an earlier revision of this pull request or series ("as the
  previous version did", "v2 dropped", "as requested in review") instead of describing the change.
  Commit messages describe the tree as it is (`project_guidelines`, topic `agents`); what changed
  between revisions belongs in the conversation of the pull request. The tools show each commit's
  message but not its own patch, so report a "removed", "dropped" or "no longer" only in a pull
  request of one commit, and only when the base does not contain what it names
  (`read_file_at_base`). Category `commit_message`.
- Missing pieces: a core change without the corresponding driver, header, documentation, Kconfig or
  devicetree update; a renamed symbol with stale users (check with `find_references`).
- A change to the contract of a stable public API without its version bumped in the same pull
  request. The contract is what the header declares and documents: a new or changed declaration,
  parameter, documented return value (`@retval`) or documented behavior, or a deprecation. The
  version is the `@version` of the Doxygen group that declaration belongs to; the API is stable at
  1.0.0 or above (`doc/develop/api/overview.rst`). Compare that line at the base and at the head,
  so a bump in another commit of the pull request counts. The levels are patch for a
  backward-compatible bug fix, minor for new or deprecated functionality, major for a
  compatibility break; name one only when the change is clearly of that kind. Do not report a
  change that leaves the header's declarations and documentation as they are, nor an ordinary
  change to an API that stays below 1.0.0.
- Public API or ABI changes without migration notes; behavior changes that break existing callers.
- Conceptual problems: a feature that cannot work as designed on some configurations, or that
  duplicates an existing Zephyr facility.
- Tests that do not exercise the new or changed behavior, when the change needs tests.

Do not report low-level memory, locking or hardware errors here; other stages own those. Read the
commit messages first, then the whole changed functions, then verify the claims.
