# `large-pr-code-review` GitLab Support Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Extend `large-pr-code-review` to support GitLab Merge Requests (on `gitlab.com` and self-hosted GitLab instances, including nested subgroups) via `glab api`, with full parity to the existing GitHub PR triage and coffee-talk review workflow.

**Architecture:** Auto-detect GitHub PR URLs and GitLab MR URLs in `scripts/triage_pr.py`, normalize GitLab REST API v4 data fetched through `glab api --hostname <host>` into the existing triage JSON/Markdown/diff-bucket schema, and update `SKILL.md`, `references/report-template.md`, `evals/evals.json`, and repository docs to cover both platforms.

**Tech Stack:** Python 3.8+ standard library (`urllib.parse`, `json`, `re`, `subprocess`, `tempfile`, `unittest`), `gh` CLI (GitHub), `glab` CLI (GitLab), Markdown.

**Spec:** [docs/design/2026-12-29-large-pr-code-review-gitlab-design.md](../design/2026-12-29-large-pr-code-review-gitlab-design.md)

## Global Constraints

- Python 3.8+ standard library only in `skills/large-pr-code-review/scripts/triage_pr.py` (no external Python packages).
- Never write any file inside `skills/large-pr-code-review/` at runtime; `validate_output_dir` must continue rejecting any path inside the skill root.
- Preserve full backward compatibility for GitHub PR URLs (`https://github.com/<owner>/<repo>/pull/<n>`).
- Read-only by default across both GitHub and GitLab (never post comments, approve, or modify PR/MR code unless explicitly asked).
- Remote-only mode must work for GitLab MRs without requiring a local git checkout (`glab api --hostname <host>`).
- Clear, actionable errors when `glab` is missing or unauthenticated (`glab auth login` / `glab auth login --hostname <host>`).

## Review Focus

1. **Nested GitLab subgroups (`org/team/subteam/app`):** URL parsing must preserve the full `project_path`, URL-encode `/` as `%2F` for `glab api`, and match SSH/HTTPS git remotes with nested paths. (Pinned in Task 1 & Task 2 tests.)
2. **Self-hosted GitLab hosts (including SSH port remotes like `ssh://git@gitlab.corp.internal:2222/platform/api.git`):** URL parsing and `_remote_matches` must match host + project path without hardcoding `gitlab.com`, and `glab api` must pass `--hostname <host>`. (Pinned in Task 1 & Task 2 tests.)
3. **Paginated `glab api --paginate` concatenated JSON arrays (`[...][...]`):** `_parse_json_stream` must decode and merge sequential JSON arrays without raising `JSONDecodeError`. (Pinned in Task 2 tests.)
4. **GitLab system notes & renamed/deleted/binary diffs:** System notes (`"system": true`) must be filtered out of `comments`, and renamed/deleted/new/binary `/diffs` entries must reconstruct valid `diff --git` headers so `split_and_cap_diff` classifies them accurately. (Pinned in Task 2 tests.)
5. **Failed GitLab CI pipelines:** `head_pipeline.status` of `"failed"` or `"canceled"` must normalize into `statusCheckRollup` so `detect_signals()` emits `failing_ci_checks`. (Pinned in Task 2 tests.)

---

### Task 1: Multi-Platform URL Parsing, GitLab CI Bucketing & Remote Matching

**Files:**
- Modify: `skills/large-pr-code-review/scripts/triage_pr.py`
- Modify: `tests/test_large_pr_triage.py`

**Interfaces:**
- Consumes: existing `classify_file`, `_remote_matches`, `detect_local_repo`, `parse_pr_url` in `skills/large-pr-code-review/scripts/triage_pr.py`.
- Produces:
  - `parse_review_url(url: str) -> dict[str, Any]` returning `{"platform": "github" | "gitlab", "host": str, "project_path": str, "owner": str, "repo": str, "number": int, "canonical_url": str}`.
  - `parse_pr_url(url: str) -> tuple[str, str, int]` kept for backward compatibility (delegates to `parse_review_url` and raises `ValueError` for non-GitHub URLs).
  - `classify_file(path: str) -> str` classifying `.gitlab-ci.yml`, `.gitlab-ci.yaml`, and `.gitlab/*` as `"critical"`.
  - `_remote_matches(remote_output: str, owner: str, repo: str, host: str = "github.com", project_path: str | None = None) -> bool` and `detect_local_repo(owner: str, repo: str, search_path: Path, host: str = "github.com", project_path: str | None = None) -> dict[str, Any]`.

- [ ] **Step 1: Write failing unit tests in `tests/test_large_pr_triage.py`**

Add tests:
- `test_parse_review_url_github_and_gitlab_variants`: asserts `parse_review_url` parses:
  - `https://github.com/acme/web/pull/42/files?w=1` -> `platform="github"`, `host="github.com"`, `project_path="acme/web"`, `owner="acme"`, `repo="web"`, `number=42`, `canonical_url="https://github.com/acme/web/pull/42"`.
  - `https://gitlab.com/acme/web/-/merge_requests/42` -> `platform="gitlab"`, `host="gitlab.com"`, `project_path="acme/web"`, `owner="acme"`, `repo="web"`, `number=42`, `canonical_url="https://gitlab.com/acme/web/-/merge_requests/42"`.
  - `https://gitlab.com/acme/platform/subteam/web/-/merge_requests/99/diffs#note_1` -> `platform="gitlab"`, `host="gitlab.com"`, `project_path="acme/platform/subteam/web"`, `owner="acme/platform/subteam"`, `repo="web"`, `number=99`.
  - `https://gitlab.corp.internal/platform/api/-/merge_requests/12?tab=commits` -> `platform="gitlab"`, `host="gitlab.corp.internal"`, `project_path="platform/api"`, `number=12`.
  - Invalid URLs (`https://github.com/acme/web/issues/42`, `https://gitlab.com/acme/web/-/issues/42`, `https://bitbucket.org/acme/web/pull-requests/1`) raise `ValueError`.
- Extend `test_classify_file_buckets` with `.gitlab-ci.yml`, `.gitlab-ci.yaml`, and `.gitlab/ci/deploy.yml` -> `"critical"`.
- `test_detect_local_repo_matches_gitlab_subgroups_and_self_hosted`: asserts `detect_local_repo` matches `git@gitlab.com:acme/platform/subteam/web.git`, `https://gitlab.com/acme/platform/subteam/web.git`, `ssh://git@gitlab.corp.internal:2222/platform/api.git`, and rejects a different host (`github.com/platform/api.git`) when `host="gitlab.corp.internal"`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m unittest tests/test_large_pr_triage.py -v`
Expected: FAIL (`AttributeError: module 'triage_pr' has no attribute 'parse_review_url'`).

- [ ] **Step 3: Implement URL parsing, `.gitlab-ci` classification, and host/subgroup remote matching in `skills/large-pr-code-review/scripts/triage_pr.py`**

- Add `GITLAB_MR_URL_RE` matching `^https?://(?P<host>[^/\s]+)/(?P<project_path>.+?)/-/merge_requests/(?P<number>\d+)(?:/.*|\?.*|#.*)?$`.
- Implement `parse_review_url(url: str) -> dict[str, Any]` (check GitHub first, then GitLab; split `project_path` on last `/` into `owner` and `repo`; raise `ValueError` mentioning both GitHub PR and GitLab MR URL formats).
- Add `.gitlab/` to `CRITICAL_DIR_MARKERS` and `.gitlab-ci.yml` / `.gitlab-ci.yaml` to the `critical` check in `classify_file`.
- Update `_remote_matches` and `detect_local_repo` to accept optional `host: str = "github.com"` and `project_path: str | None = None`, matching `https://<host>/<target>`, `git@<host>:<target>`, and `ssh://git@<host>[:port]/<target>` (case-insensitive, stripping trailing `.git`).

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m unittest tests/test_large_pr_triage.py -v`
Expected: PASS (all existing + new Task 1 tests).

- [ ] **Step 5: Commit**

```bash
git add skills/large-pr-code-review/scripts/triage_pr.py tests/test_large_pr_triage.py
git commit -m "feat(large-pr-code-review): add GitLab URL parsing, CI bucketing, and remote matching"
```

---

### Task 2: GitLab `glab api` Fetching, Diff Reconstruction & End-to-End Triage

**Files:**
- Modify: `skills/large-pr-code-review/scripts/triage_pr.py`
- Modify: `tests/test_large_pr_triage.py`

**Interfaces:**
- Consumes: `parse_review_url`, `classify_file`, `split_and_cap_diff`, `detect_signals`, `detect_local_repo`, `validate_output_dir` from Task 1.
- Produces:
  - `_parse_json_stream(raw: str) -> list[Any]`
  - `_run_glab(args: list[str], host: str = "gitlab.com") -> str`
  - `_build_gitlab_unified_diff(diff_entries: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]], int, int]`
  - `_fetch_gitlab_mr(parsed: dict[str, Any]) -> tuple[dict[str, Any], str]`
  - `split_and_cap_diff(raw_diff: str, max_lines_per_file: int = 400, platform: str = "github") -> dict[str, str]`
  - `run_triage(pr_url: str, output_dir: Path | None = None, local_repo: Path | None = None, max_lines: int = 400, skill_root: Path = SKILL_ROOT) -> dict[str, str]` supporting both GitHub PRs and GitLab MRs.

- [ ] **Step 1: Write failing unit tests in `tests/test_large_pr_triage.py`**

Add tests:
- `test_parse_json_stream_handles_single_and_paginated_arrays`: asserts `_parse_json_stream` merges `'[{"a": 1}][{"a": 2}, {"a": 3}]'` into `[{"a": 1}, {"a": 2}, {"a": 3}]`, handles single array `'[{"a": 1}]'`, and handles empty string `""` -> `[]`.
- `test_build_gitlab_unified_diff_handles_added_deleted_renamed_and_counts`: asserts `_build_gitlab_unified_diff` builds valid `diff --git` chunks for a new file (`new_file: True`), deleted file (`deleted_file: True`), and renamed file (`renamed_file: True`), counts additions/deletions accurately (ignoring `+++`/`---` lines), and feeds cleanly into `split_and_cap_diff(..., platform="gitlab")` with truncation hint mentioning `glab mr diff`.
- `test_run_triage_end_to_end_mocked_glab`: mocks `glab api` calls for a self-hosted nested-subgroup MR (`https://gitlab.corp.internal/acme/platform/web/-/merge_requests/17`) with:
  - MR metadata (`iid=17`, `title`, `description=""`, `author={"username": "dev1"}`, `target_branch="main"`, `source_branch="feat/billing"`, `head_pipeline={"status": "failed"}`)
  - paginated `/diffs` (`[...][...]`) containing `.gitlab-ci.yml`, `src/billing.py`, and `package-lock.json`
  - `/commits`
  - `/notes` containing one `"system": true` note and one human comment
  Asserts `glab api --hostname gitlab.corp.internal` and URL-encoded `acme%2Fplatform%2Fweb` are passed; `triage.json` has `platform == "gitlab"`, `host == "gitlab.corp.internal"`, `number == 17`, only the human comment in `comments`, signals include `empty_pr_description`, `failing_ci_checks`, and `no_tests_changed`; `triage_summary.md` contains `MR Triage Summary: !17`; `diffs/critical.diff` contains `.gitlab-ci.yml`; and zero files are written inside `skills/large-pr-code-review/`.
- `test_run_triage_missing_or_unauth_glab_raises_clear_error`: asserts `FileNotFoundError` raises `RuntimeError` mentioning `glab` and `glab auth login`, and non-zero exit raises `RuntimeError` surfacing stderr and `--hostname` guidance for self-hosted hosts.

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m unittest tests/test_large_pr_triage.py -v`
Expected: FAIL (`AttributeError: module 'triage_pr' has no attribute '_parse_json_stream'`).

- [ ] **Step 3: Implement GitLab `glab api` fetching, normalization, and summary rendering in `skills/large-pr-code-review/scripts/triage_pr.py`**

- Implement `_parse_json_stream(raw: str) -> list[Any]` using `json.JSONDecoder().raw_decode()` in a loop, extending lists or appending dicts.
- Implement `_run_glab(args: list[str], host: str = "gitlab.com") -> str` calling `["glab", *args]` and raising actionable `RuntimeError` on missing binary or non-zero exit (mentioning `glab auth login --hostname <host>` when `host != "gitlab.com"`).
- Implement `_build_gitlab_unified_diff(diff_entries)` constructing `diff --git a/<old> b/<new>`, `rename from`/`rename to` (for renames), `--- /dev/null` or `--- a/<old>`, `+++ /dev/null` or `+++ b/<new>`, and counting `+`/`-` diff body lines.
- Implement `_fetch_gitlab_mr(parsed)` calling `glab api --hostname <host>` on `projects/<encoded>/merge_requests/<iid>`, `.../diffs --paginate`, `.../commits --paginate`, and `.../notes --paginate` (filtering `not n.get("system")`); map `head_pipeline.status` into `statusCheckRollup` (`FAILURE` for `failed`/`canceled`) so `detect_signals()` works uniformly.
- Update `split_and_cap_diff` to accept `platform: str = "github"` and choose `glab mr diff` vs `gh pr diff` in truncation markers.
- Update `render_triage_summary` to display `# MR Triage Summary: !<number> — <title>` for GitLab and `# PR Triage Summary: #<number> — <title>` for GitHub, and update `run_triage` + `argparse` help text to accept GitHub PR or GitLab MR URLs and record `platform` and `host` in `triage["pr"]`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m unittest tests/test_large_pr_triage.py -v`
Expected: PASS (all unit tests green).

- [ ] **Step 5: Commit**

```bash
git add skills/large-pr-code-review/scripts/triage_pr.py tests/test_large_pr_triage.py
git commit -m "feat(large-pr-code-review): fetch and triage GitLab MRs via glab api"
```

---

### Task 3: Update Skill Docs, Report Template, Evals & Repo Registry + Validate

**Files:**
- Modify: `skills/large-pr-code-review/SKILL.md`
- Modify: `skills/large-pr-code-review/references/report-template.md`
- Modify: `skills/large-pr-code-review/evals/evals.json`
- Modify: `CLAUDE.md`
- Modify: `README.md`
- Modify: `.claude-plugin/marketplace.json`

**Interfaces:**
- Consumes: `scripts/triage_pr.py` supporting both GitHub PR and GitLab MR URLs from Tasks 1–2.
- Produces: Updated skill instructions, report template, GitLab eval case, and repository documentation passing `quick_validate` and JSON checks.

- [ ] **Step 1: Update `skills/large-pr-code-review/SKILL.md`**

- Update frontmatter `description` (keep under 1024 chars, starts with `Use when...`) to cover both GitHub Pull Request and GitLab Merge Request URLs (`gitlab.com` or self-hosted).
- Update `argument-hint` to `"<github-pr-or-gitlab-mr-url>"`.
- Update bundled resources note, Hard Constraint 7 ("never post comments to GitHub or GitLab"), Step 1 (`gh` or `glab` error guidance, `gh auth login` / `glab auth login`), and Step 2 (`gh pr diff` or `glab mr diff` for truncated hunks).

- [ ] **Step 2: Update `skills/large-pr-code-review/references/report-template.md`**

- Update header template to support both `# PR Review: #<number> — <title>` (GitHub) and `# MR Review: !<number> — <title>` (GitLab), `- **PR / MR:** <url> (\`<head>\` -> \`<base>\`)`, and `- **Review mode:** \`Local repo + GitHub\` | \`Local repo + GitLab\` | \`Remote-only\``.

- [ ] **Step 3: Add a GitLab MR eval to `skills/large-pr-code-review/evals/evals.json`**

- Add eval `id: 4` with a GitLab MR URL (including nested subgroup, e.g. `https://gitlab.com/acme/platform/shop/-/merge_requests/84`) verifying English default, `triage_pr.py` invocation outside the skill dir, `!84` MR header, `Local repo + GitLab` / `Remote-only` mode, 5 sections, no GitLab comment posted, and zero files written inside `skills/large-pr-code-review/`.

- [ ] **Step 4: Update `CLAUDE.md`, `README.md`, and `.claude-plugin/marketplace.json`**

- Update the `large-pr-code-review` description in `CLAUDE.md`, `README.md` (add a GitLab MR usage example alongside the GitHub PR example), and `.claude-plugin/marketplace.json` (`gs-app-sdlc-suite` description) to mention GitHub PRs and GitLab MRs.

- [ ] **Step 5: Run full validation suite**

Run:
1. `python3 -m unittest tests/test_large_pr_triage.py -v` -> Expected: all tests PASS.
2. `cd skills/skill-creator && python3 -m scripts.quick_validate ../../skills/large-pr-code-review` -> Expected: `Skill is valid!`.
3. `python3 -c "import json; json.load(open('.claude-plugin/marketplace.json')); json.load(open('skills/large-pr-code-review/evals/evals.json')); print('JSON OK')"` -> Expected: `JSON OK`.
4. `git status -s` -> Expected: no stray files inside `skills/large-pr-code-review/`.

- [ ] **Step 6: Commit**

```bash
git add skills/large-pr-code-review/SKILL.md skills/large-pr-code-review/references/report-template.md skills/large-pr-code-review/evals/evals.json CLAUDE.md README.md .claude-plugin/marketplace.json
git commit -m "docs(large-pr-code-review): add GitLab MR instructions, template, eval, and registry updates"
```
