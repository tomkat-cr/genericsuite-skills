---
name: large-pr-code-review
description: Use when a developer needs to review a large AI-generated pull request or merge request (especially one touching many files) from its GitHub PR URL or GitLab MR URL (gitlab.com or self-hosted) to understand what the app does now, what decisions the AI agent made and why, where it can break, what concrete proof shows it works, and whether they are ready to own the change in production.
argument-hint: "<github-pr-or-gitlab-mr-url>"
---

# Large PR Code Review

Turn a large, multi-file AI-generated GitHub Pull Request or GitLab Merge Request
into a clear, concise, "over coffee" Markdown report answering the five
questions a developer needs before owning a change in production.

Bundled resources — **READ the references before writing the report**:
- `scripts/triage_pr.py` — stdlib Python pre-processor that fetches the PR/MR
  via `gh` (GitHub) or `glab` (GitLab, including `gitlab.com`, self-hosted
  hosts, and nested subgroups), strips lockfile/generated noise, buckets diffs
  by risk, detects local repo availability, and writes artifacts strictly
  outside the skill directory.
- `references/ai-pr-risk-checklist.md` — concrete AI-PR failure modes (Q3) and
  test-quality / false-confidence audit rules (Q4).
- `references/report-template.md` — required 5-section Markdown layout,
  coffee-talk tone, language rule, evidence tags, and production verdict rubric.

## Hard Constraints

1. **Never write any file inside the skill directory.** Triage outputs, temp
   diffs, and optional saved reports MUST always be written outside
   `skills/large-pr-code-review/` (use the OS temp directory by default for
   triage, and a user-specified external path if the user asks to save the
   report).
2. **Default to English.** Write the report in **English** unless the user
   explicitly specifies another language or their invocation clearly evidences
   another language (e.g., a Spanish prompt -> Spanish report; a bare PR URL ->
   English report).
3. **Never list files as the answer to Question 1.** Describe observable
   end-to-end behavior for users, API callers, jobs, or operators.
4. **Never fabricate the "why" behind an AI decision.** Tag every decision in
   Question 2 as `[Confirmed]`, `[Inferred]` (with brief basis), or
   `[Unconfirmed]`.
5. **Never accept "all tests pass" as proof.** Inspect what the tests actually
   assert, run safe targeted checks when a matching local repo is available,
   call out coverage gaps, and provide exact runnable verification steps.
6. **Single conditional blind-spot pause only.** Pause at most once, and ONLY
   when high-impact AI decisions have no clear rationale in the PR or code.
   Always let the developer skip and proceed with `[Unconfirmed]` markers.
7. **Read-only by default.** Never run destructive commands against local
   databases/services, never modify PR/MR code, and never post comments to
   GitHub or GitLab unless the user explicitly asks.

## Workflow

### Step 1 — Resolve Language & Run Triage (Pass 1)

1. Determine the report language from the user's message (English by default).
2. Run the bundled triage script via its interpreter from the skill directory
   (omit `--output-dir` so it writes to a fresh OS temp directory, or pass a
   path strictly outside the skill directory):
   ```bash
   python3 -B <skill-dir>/scripts/triage_pr.py "<PR_OR_MR_URL>"
   ```
   - If `gh` (for GitHub) or `glab` (for GitLab) is missing or unauthenticated,
     report the exact error clearly (e.g., run `gh auth login`,
     `glab auth login`, or `glab auth login --hostname <host>` for self-hosted
     GitLab) and stop.
   - If the URL is neither a GitHub PR URL (`.../pull/<n>`) nor a GitLab MR URL
     (`.../-/merge_requests/<iid>`), tell the user this skill supports GitHub
     PR URLs via `gh` and GitLab MR URLs via `glab`, and stop.
3. Read `<output_dir>/triage_summary.md` (and `<output_dir>/triage.json` for
   PR/MR body, commits, comments, reviews, and CI check/pipeline details).

### Step 2 — Targeted Inspection (Pass 2)

1. Read `references/ai-pr-risk-checklist.md`.
2. Inspect the filtered diffs in priority order:
   - `<output_dir>/diffs/critical.diff` (migrations, schemas, dependencies,
     auth/security, infra/CI, env templates)
   - `<output_dir>/diffs/core.diff` (application logic, endpoints, services, UI)
   - `<output_dir>/diffs/tests.diff` (tests, fixtures, mocks)
   - If any file hunk has a `# [TRUNCATED: ...]` marker and is high-risk, read
     the full file from the local repo (if `local_repo.matched` is `true`) or
     inspect that specific file with `gh pr diff` (GitHub) or `glab mr diff`
     (GitLab).
3. When `local_repo.matched` is `true`, read surrounding callers/models in the
   local checkout for high-risk areas (auth, DB writes, shared state) rather
   than guessing from isolated hunks.

### Step 3 — Audit & Verify Proof (Question 4)

1. Evaluate `diffs/tests.diff` against Part 2 of
   `references/ai-pr-risk-checklist.md`: identify mocked-away core logic,
   missing negative/concurrency/tampering tests, weakened assertions, or
   `no_tests_changed`.
2. If `local_repo.matched` is `true`, the PR branch/changes are checked out
   locally, and the repo has safe, isolated unit/integration tests (no
   destructive migrations or calls to live external services), run targeted
   test commands and record the exact command + observed result.
3. If remote-only or tests cannot be executed safely locally, prepare exact,
   copy-pasteable verification commands or manual steps the developer can run
   and mark them clearly as **Not executed**.

### Step 4 — Single Conditional Blind-Spot Pause

Check whether any high-impact AI decision has **no clear rationale** in the PR
body, commits, comments, or code (for example: a new DB table or risky
migration, an unexpected new dependency, a relaxed auth/validation check, or an
ambiguous product trade-off).

- **If the PR and code already explain the decisions:** skip this step and go
  straight to Step 5.
- **If genuine blind spots exist:** pause **once** and ask **2–4 short,
  specific questions** in the resolved language. Invite the developer to either
  answer directly or paste relevant excerpts from the AI coding conversation
  that generated the PR, and include an explicit skip option:
  > "If you don't have this context handy or prefer to skip, just say so and
  > I'll generate the full report marking those decisions as `[Unconfirmed]`."
- After the developer replies (whether with context or a skip), proceed
  immediately to Step 5. Never pause a second time.

### Step 5 — Generate the Coffee-Talk Markdown Report

1. Read `references/report-template.md` and follow its exact 5-section
   structure, tone, evidence tags, and verdict rubric.
2. Output the complete Markdown report directly in chat.
3. Only write the report to a `.md` file if the user explicitly asked for a
   file — and verify the target path is outside the skill directory before
   writing.
