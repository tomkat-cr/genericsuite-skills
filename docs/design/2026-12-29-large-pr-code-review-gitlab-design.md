# Design: Add GitLab Support to `large-pr-code-review`

**Date:** 2026-12-29
**Status:** Approved
**Target Skill:** `skills/large-pr-code-review/`

## Intent & Why

Developers using GitLab (on `gitlab.com` or self-hosted instances, including nested subgroups) need the same 5-question, coffee-talk review workflow for large AI-generated Merge Requests that `large-pr-code-review` currently provides only for GitHub Pull Requests.

## Goals, Non-Goals, and Anti-Goals

- **Goals:**
  - Auto-detect GitHub PR URLs (`https://github.com/<owner>/<repo>/pull/<n>`) and GitLab MR URLs (`https://<host>/<group>[/<subgroup>...]/<repo>/-/merge_requests/<iid>`), including self-hosted GitLab hosts and nested subgroups.
  - Fetch GitLab MR metadata, diffs, commits, user comments (filtering out system notes), and CI pipeline status via `glab api --hostname <host>` (handling `--paginate` concatenated JSON arrays in stdlib Python).
  - Normalize GitLab MR data into the same `triage.json`, `triage_summary.md`, and `diffs/{critical,core,tests}.diff` schema used for GitHub, adding a `platform` field (`github` | `gitlab`) and `host`.
  - Recognize `.gitlab-ci.yml` / `.gitlab/` in the `critical` bucket, and match GitLab HTTPS/SSH remotes (including self-hosted hosts and nested subgroups) in local repo detection.
  - Update `SKILL.md`, `references/report-template.md`, `evals/evals.json`, `tests/test_large_pr_triage.py`, `CLAUDE.md`, `README.md`, and `.claude-plugin/marketplace.json` to cover both GitHub PRs and GitLab MRs.
- **Non-Goals:**
  - Bitbucket or Azure DevOps support.
  - `GITLAB_TOKEN` / raw `urllib` fallback when `glab` is absent.
  - Posting comments, approving, or modifying GitLab MRs without explicit user permission.
- **Anti-Goals:**
  - Breaking existing GitHub PR parsing, triage output structure, or unit tests.
  - Writing any artifact inside `skills/large-pr-code-review/`.
  - Requiring a local git checkout for `glab` commands to work (remote-only mode must work cleanly).

## Constraints

- Python 3.8+ standard library only in `scripts/triage_pr.py`; external dependency is `gh` (for GitHub) or `glab` (for GitLab).
- Clear, actionable errors when `glab` is missing or unauthenticated (e.g., `glab auth login` / `glab auth login --hostname <host>`).
- Read-only by default across both platforms.

## Approaches Considered

1. **`glab` CLI via `glab api --hostname <host>` *(Selected)*:** Mirrors `gh`, supports `gitlab.com`, self-hosted GitLab hosts, and nested subgroups, works in remote-only mode without a local git repo, and requires zero extra Python packages. Trade-off: requires `glab` installed and authenticated.
2. **`glab` CLI + `GITLAB_TOKEN` REST API fallback:** Adds token-based `urllib` fallback when `glab` is missing, at the cost of maintaining two auth/fetch paths.
3. **REST API v4 only (`urllib` + `GITLAB_TOKEN`):** Avoids `glab`, but breaks CLI parity with `gh` and requires managing env-var tokens.

## Decisions Made

- **User decision:** Approach 1 (`glab` CLI with `gitlab.com`, self-hosted GitLab, and subgroup support).
- **Agent calls (reviewable defaults):**
  - Use `glab api --hostname <host> projects/<url-encoded-path>/merge_requests/<iid>[/diffs|/commits|/notes]` instead of `glab mr view`/`glab mr diff` so triage works identically in remote-only mode (no local git repo needed) and avoids ANSI formatting differences.
  - Parse `glab api --paginate` output with a stdlib `json.JSONDecoder().raw_decode()` loop so multi-page JSON arrays (`[...][...]`) merge reliably without `jq`.
  - Use `!{iid}` in GitLab MR headers/summaries (keeping `#{number}` for GitHub) and `Local repo + GitLab` / `Local repo + GitHub` in the report template.
  - Keep `triage_pr.py` filename and CLI flags unchanged (`python3 -B <skill-dir>/scripts/triage_pr.py "<PR_OR_MR_URL>"`).

## Left to Planning & Implementation

- Unit tests in `tests/test_large_pr_triage.py` covering GitLab URL parsing (gitlab.com, self-hosted, nested subgroups, trailing `/diffs`), `.gitlab-ci.yml` bucketing, GitLab SSH/HTTPS remote matching, paginated `glab api` diff reconstruction, and missing/unauthenticated `glab` errors.
- Skill TDD verification (`writing-skills`) and `quick_validate` check.
