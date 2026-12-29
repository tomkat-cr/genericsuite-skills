# Design: `large-pr-code-review` Skill

**Date:** 2026-12-29
**Status:** Draft — awaiting user approval
**Target Repository:** `genericsuite-skills` (`skills/large-pr-code-review/`)

## 1. Intent & Why

AI coding agents routinely produce large pull requests spanning dozens or hundreds of files. Traditional file-by-file code reviews break down at this scale: reviewers drown in diffs, miss silent architectural decisions (new tables, migrations, dependencies), overlook subtle failure modes (double submits, client-tampered payloads, race conditions), and end up rubber-stamping "all tests pass" without truly understanding what they are about to own in production.

`large-pr-code-review` gives software developers a fast, clear, coffee-talk review of an AI-generated PR from its GitHub URL, organized around the five questions that determine whether a developer actually understands and can own the change in production.

## 2. Goals, Non-Goals, and Anti-Goals

### Goals
- Accept a GitHub PR URL and triage large diffs deterministically without blowing up agent context.
- Produce a clear, concise, developer-friendly Markdown report ("explaining it over coffee") structured around 5 fixed questions:
  1. What does the app do now that it didn't before? (behavior, not a file list)
  2. What decisions did the AI agent make, and why? (new tables, migrations, dependencies, architectural choices)
  3. Where can this break? (double submission, client-tampered data, concurrency, edge cases)
  4. What proof shows it doesn't break? (concrete evidence the dev can see or run, never just "all tests pass")
  5. Am I ready to own this change in production? (explicit readiness verdict + actionable pre-merge/rollback checklist)
- Support a **single conditional pause** when genuine blind spots exist, asking 2–4 targeted questions or requesting excerpts from the AI conversation that generated the PR (with an easy skip that marks those points as unconfirmed).
- Default to **English** unless the user specifies another language or their invocation clearly evidences another language.
- Leverage the local git repository when available for deeper context and real test execution, falling back cleanly to remote-only mode when not cloned locally.

### Non-Goals
- Multi-platform VCS support (GitLab, Bitbucket) in v1 — GitHub via `gh` CLI only.
- Auto-fixing code, pushing commits, or posting PR comments on GitHub without explicit user permission.
- Line-by-line style/lint nitpicking.

### Anti-Goals (what would make this a failure)
- Producing a file-by-file changelog disguised as a behavioral summary.
- Saying "all tests pass" as proof without inspecting what the tests actually verify or giving runnable evidence.
- Guessing or fabricating the "why" behind an AI agent's decision instead of flagging it as inferred/unconfirmed or asking the developer.
- Interrupting the developer with questions when the PR already explains its decisions, or pausing multiple times.

## 3. Approaches Considered

1. **Two-pass triage in `SKILL.md` + modular `references/` (no scripts):** Lightweight and follows `privacy-policy-checker`, but relies entirely on the agent to filter lockfiles/generated noise and split huge diffs manually.
2. **Python stdlib pre-processing script + `SKILL.md` + modular `references/` *(Selected)*:** Adds `scripts/triage_pr.py` (Python 3 stdlib only) to fetch PR metadata and diffs via `gh`, strip noise (lockfiles, snapshots, generated/vendor files), bucket files by risk (`critical`, `core`, `tests`, `docs`, `noise`), and write compact triage artifacts before the agent reads any diff. Saves significant context tokens on 50–200+ file PRs and guarantees deterministic classification.
3. **Single self-contained `SKILL.md`:** Simplest footprint, but forces trimming the AI failure-mode checklist and report rubric to stay within token budgets.

## 4. Architecture & File Layout

```
skills/large-pr-code-review/
├── SKILL.md                           # Main workflow, hard constraints, language & pause rules
├── scripts/
│   └── triage_pr.py                   # Stdlib Python CLI: gh fetch + noise filter + risk bucketing
├── references/
│   ├── ai-pr-risk-checklist.md        # Failure-mode taxonomy for AI-generated PRs (Q3 & Q4)
│   └── report-template.md             # Exact 5-section Markdown structure, tone & verdict rubric
└── evals/
    └── evals.json                     # Evaluation scenarios and assertions
```

Repository integration:
- Register `./skills/large-pr-code-review` in `.claude-plugin/marketplace.json` under `gs-app-delivery-suite`.
- Add `skills/large-pr-code-review` to the skills table in `CLAUDE.md`.

## 5. Detailed Design

### 5.1 Pre-Processing Script (`scripts/triage_pr.py`)
- **Invocation:** `python3 scripts/triage_pr.py <PR_URL> [--output-dir <dir>] [--local-repo <path>]`
- **Dependencies:** Python 3.8+ stdlib only + `gh` CLI (and `git` for local repo detection).
- **Inputs & Validation:**
  - Parses `https://github.com/<owner>/<repo>/pull/<number>`.
  - Verifies `gh` is installed and authenticated; exits with structured error message if not.
- **Data Fetched:**
  - `gh pr view` JSON: `number`, `title`, `body`, `author`, `baseRefName`, `headRefName`, `commits`, `files`, `comments`, `reviews`, `statusCheckRollup`, `additions`, `deletions`, `changedFiles`.
  - `gh pr diff` raw unified diff.
- **Local Repo Detection:**
  - Checks if `--local-repo` (or cwd) is a git repo whose remote matches `<owner>/<repo>`, whether the PR branch/commit is present locally, and whether the working tree is clean.
- **File Bucketing (deterministic):**
  - `noise`: lockfiles (`package-lock.json`, `yarn.lock`, `pnpm-lock.yaml`, `poetry.lock`, `uv.lock`, `Cargo.lock`, `go.sum`, `Gemfile.lock`), compiled/minified (`*.min.*`, `*.map`, `dist/`, `build/`), snapshots (`*.snap`), vendor/generated (`vendor/`, `node_modules/`, `*.pb.go`, `*_pb2.py`), binary assets. Excluded from bucketed diffs; counted in summary.
  - `critical`: DB migrations & schemas (`migrations/`, `alembic/`, `prisma/`, `*.sql`, schema/model files), dependency manifests (`package.json`, `pyproject.toml`, `requirements*.txt`, `go.mod`, `Cargo.toml`, `Gemfile`), auth/security/middleware/permissions, infra/CI/Docker/env config (`.github/workflows/`, `Dockerfile`, `terraform/`, `.env*`).
  - `core`: application source files (routes, controllers, services, components, utilities).
  - `tests`: test/spec/fixture/mock files.
  - `docs`: markdown/documentation files.
- **Outputs written to `--output-dir` (default: system temp dir printed to stdout; script MUST reject any `--output-dir` that resolves inside the skill directory):**
  - `triage.json` — full structured manifest, detected risk signals (new deps, migrations, auth changes, empty PR description, failing/missing CI checks), and local repo info.
  - `triage_summary.md` — concise overview table and signals for fast agent orientation.
  - `diffs/critical.diff`, `diffs/core.diff`, `diffs/tests.diff` — filtered diffs with a per-file line cap (e.g., 400 lines per file with explicit truncation marker showing how to inspect the remainder).

### 5.2 Skill Workflow (`SKILL.md`)
1. **Determine Output Language:** Default to English. Switch to another language only if explicitly requested or clearly evidenced by the user's invocation language.
2. **Run Triage Script (Pass 1):** Execute `python3 scripts/triage_pr.py <PR_URL>`. Read `triage_summary.md` (and `triage.json` if needed) to understand PR scope, risk signals, and local repo availability.
3. **Targeted Diff & Context Inspection (Pass 2):**
   - Read `diffs/critical.diff`, `diffs/core.diff`, and `diffs/tests.diff`.
   - When a matching local repo is available, read full surrounding files/callers for high-risk areas instead of guessing from isolated hunks.
   - Cross-check against `references/ai-pr-risk-checklist.md`.
4. **Verify Proof (Q4):**
   - Audit test diffs for false confidence (mocked-out core logic, missing negative/concurrency cases, tautological assertions).
   - If local repo is available and safe (read-only/isolated test suite, no destructive DB commands), run targeted test commands and capture exact command + observed result.
   - Otherwise, provide exact, runnable verification commands or manual test steps and mark them as *not executed*.
5. **Single Conditional Blind-Spot Pause:**
   - Trigger **only** if high-impact AI decisions lack a clear "why" in the PR body, commits, comments, or code (e.g., unexplained new table/migration, non-obvious dependency, surprising auth/security relaxation, unclear product trade-off).
   - Ask 2–4 concise, concrete questions in a single turn, inviting the developer to answer or paste relevant excerpts from the AI chat that created the PR, and explicitly letting them skip (in which case those items are marked `[Unconfirmed]` in the report).
   - Never pause more than once.
6. **Generate Markdown Report:**
   - Follow `references/report-template.md`.
   - Deliver directly in chat as Markdown. Save to a `.md` file only if the user requests it. Never post to GitHub unless explicitly asked.

### 5.3 Hard Constraints
- **Never write any file inside the skill directory.** Neither triage artifacts, temporary diffs, nor saved reports may ever be written under the skill's directory (enforced in both `SKILL.md` and `scripts/triage_pr.py`). Triage outputs go to the OS temp directory (or a user-provided path outside the skill directory); optional saved reports go to a user-specified path outside the skill directory.
- Never fabricate the reason behind an AI decision — label it as **Confirmed** (from PR/chat/code), **Inferred** (with reasoning), or **Unconfirmed**.
- Never list files as the answer to Question 1; explain observable user/system behavior.
- Never answer Question 4 with "all tests pass" — cite specific test cases/assertions, executed commands + output, or exact steps the dev can run, plus explicit coverage gaps.
- Never run destructive commands against local databases or external services while verifying tests.
- Never comment on or modify the GitHub PR unless explicitly instructed.

### 5.4 Report Structure (`references/report-template.md`)
- Short header with PR title, link, scope summary (e.g., `42 files changed — 18 noise skipped, 6 critical, 12 core, 6 tests`), and mode (`local + GitHub` or `remote-only`).
- 5 required sections with conversational, plain-spoken ("over coffee") explanations:
  1. **What does the app do now that it didn't before?**
  2. **What decisions did the AI agent make, and why?**
  3. **Where can this break?** (with `file:line` references)
  4. **What proof shows it doesn't break?** (runnable evidence + test quality check)
  5. **Am I ready to own this change in production?** (explicit verdict: `Ready` / `Ready with caveats` / `Not ready` + concrete pre-merge & rollback checklist)

## 6. Decisions Made by Agent (Reviewable Defaults)
- **Report delivery:** Printed inline in chat as Markdown; written to a local `.md` file only if requested; never posted as a GitHub PR comment without explicit permission.
- **Marketplace group:** Registered under `gs-app-delivery-suite` in `.claude-plugin/marketplace.json`.
- **Script output directory:** Defaults to a temp directory so it does not pollute the user's working tree.

## 7. Left to Implementation / Planning
- Exact regex/glob rules in `scripts/triage_pr.py` and unit tests for `triage_pr.py` (with mocked `gh` output).
- TDD skill verification (RED baseline without skill -> GREEN with skill -> REFACTOR) per `writing-skills` and `skill-creator` validation (`quick_validate`).
