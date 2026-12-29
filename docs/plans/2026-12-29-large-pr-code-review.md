# `large-pr-code-review` Skill Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build and register the `large-pr-code-review` AI agent skill in `genericsuite-skills` with a Python stdlib PR triage script, modular risk/report references, TDD-verified `SKILL.md`, and evals.

**Architecture:** A two-pass review workflow where `scripts/triage_pr.py` (Python 3 stdlib + `gh` CLI) deterministically fetches GitHub PR metadata/diffs, strips noise (lockfiles, snapshots, generated files), buckets diffs by risk into an external temp directory, and detects local repo availability. `SKILL.md` then guides targeted diff/local inspection, real proof verification, a single conditional blind-spot pause, and a 5-section coffee-talk Markdown report driven by `references/ai-pr-risk-checklist.md` and `references/report-template.md`.

**Tech Stack:** Python 3.8+ (stdlib only: `argparse`, `json`, `pathlib`, `re`, `subprocess`, `tempfile`, `unittest`), GitHub CLI (`gh`), Markdown, `skills/skill-creator/scripts/quick_validate.py`.

**Spec:** [docs/design/2026-12-29-large-pr-code-review-design.md](../design/2026-12-29-large-pr-code-review-design.md)

## Global Constraints

- Skill directory: `skills/large-pr-code-review/` (registered in `.claude-plugin/marketplace.json` under `gs-app-delivery-suite` and listed in `CLAUDE.md`).
- **Never write any file inside the skill directory** at runtime — neither triage outputs, temp diffs, nor saved reports. `triage_pr.py` MUST reject any `--output-dir` resolving inside `skills/large-pr-code-review/`.
- `scripts/triage_pr.py` MUST use Python 3 stdlib only (no pip dependencies) and be invoked via `python3 scripts/triage_pr.py ...` in `SKILL.md`.
- Output language defaults to **English** unless the user explicitly requests another language or their invocation clearly evidences another language.
- Report MUST contain all 5 required sections in Markdown, written in a clear, concise, "over coffee" tone, printed inline in chat (saved to a `.md` file outside the skill dir only if asked; never posted to GitHub unless explicitly requested).
- Single conditional blind-spot pause only: ask 2–4 focused questions (or request AI chat excerpts) only when high-impact decisions lack a clear "why", and always allow skipping (marking items `[Unconfirmed]`).

## Review Focus

1. **Browser-copied PR URLs with sub-paths or fragments** (e.g., `/pull/42/files?w=1` or `#issuecomment-9`) — `parse_pr_url` must normalize them to `(owner, repo, 42)` rather than failing.
2. **Symlinked or relative `--output-dir` pointing inside the skill directory** — `validate_output_dir` must `resolve()` paths before checking containment and reject any path equal to or inside the skill root.
3. **Binary diffs, renames, deletions, and filenames with spaces** in unified `gh pr diff` output — diff splitting must parse and bucket them without crashing or losing files.
4. **PRs with zero test files or only noise/docs changes** — `triage_pr.py` must succeed, emit valid `triage.json` / `triage_summary.md`, and flag `no_tests_changed` rather than erroring on empty buckets.
5. **URL-only invocation with no language hint** (e.g., `/large-pr-code-review https://github.com/org/repo/pull/42`) — `SKILL.md` must default to English without asking the user which language they want.

---

### Task 1: Pre-processing script `scripts/triage_pr.py` and unit tests

**Files:**
- Create: `skills/large-pr-code-review/scripts/triage_pr.py`
- Create: `tests/test_large_pr_triage.py`

**Interfaces:**
- Consumes: `gh pr view <url> --json ...`, `gh pr diff <url>`, `git remote -v` / `git status --porcelain` (when checking local repo).
- Produces (CLI): `python3 scripts/triage_pr.py <PR_URL> [--output-dir <dir>] [--local-repo <path>] [--max-file-diff-lines 400]`
  - Prints JSON to stdout: `{"output_dir": "...", "triage_json": "...", "triage_summary": "...", "diffs_dir": "..."}`
  - Writes to `<output_dir>`: `triage.json`, `triage_summary.md`, `diffs/critical.diff`, `diffs/core.diff`, `diffs/tests.diff`.
- Produces (Python functions for unit testing):
  - `parse_pr_url(url: str) -> tuple[str, str, int]`
  - `validate_output_dir(output_dir: Path, skill_root: Path) -> Path`
  - `classify_file(path: str) -> str` (returns one of `"noise"`, `"critical"`, `"tests"`, `"docs"`, `"core"`)
  - `split_and_cap_diff(raw_diff: str, max_lines_per_file: int = 400) -> dict[str, str]`
  - `detect_signals(pr_meta: dict, bucketed_files: dict[str, list[dict]]) -> list[str]`
  - `detect_local_repo(owner: str, repo: str, search_path: Path) -> dict`
  - `render_triage_summary(triage: dict) -> str`
  - `run_triage(pr_url: str, output_dir: Path | None, local_repo: Path | None, max_lines: int = 400) -> dict`

- [ ] **Step 1: Write failing unit tests in `tests/test_large_pr_triage.py`**

Create `tests/test_large_pr_triage.py` using `unittest` covering:
- `test_parse_pr_url_variants`: standard URL, `/files?w=1`, `/commits#hash` -> `("acme", "web", 42)`; non-GitHub URL (GitLab) -> raises `ValueError`.
- `test_validate_output_dir_rejects_skill_root_and_children_and_symlinks`: rejects `skill_root`, `skill_root / "reports"`, relative `..` resolving inside `skill_root`, and a symlink outside `skill_root` pointing inside `skill_root`; accepts a fresh `tempfile.mkdtemp()` path.
- `test_classify_file_buckets`: verifies `package-lock.json`, `pnpm-lock.yaml`, `dist/app.min.js`, `foo.snap`, `vendor/x.go` -> `"noise"`; `migrations/001_add_orders.sql`, `prisma/schema.prisma`, `package.json`, `pyproject.toml`, `src/auth/middleware.ts`, `.github/workflows/ci.yml`, `Dockerfile` -> `"critical"`; `tests/test_orders.py`, `src/orders.spec.ts`, `__mocks__/stripe.ts` -> `"tests"`; `README.md`, `docs/api.md` -> `"docs"`; `src/services/checkout.ts` -> `"core"`.
- `test_split_and_cap_diff_handles_noise_truncation_renames_and_binaries`: skips `noise` files, splits `critical`/`core`/`tests` into separate strings, caps a 450-line file hunk at 400 lines with a `[TRUNCATED:` marker, and handles binary files (`Binary files ... differ`), renamed files, and paths with spaces without error.
- `test_detect_signals_identifies_risks_and_empty_tests`: flags `migrations_present`, `dependencies_changed`, `auth_or_security_touched`, `empty_pr_description`, `failing_ci_checks`, and `no_tests_changed` when `tests` bucket is empty.
- `test_detect_local_repo_matches_https_and_ssh_remotes`: mocks `subprocess.run` for `git remote -v` (`git@github.com:acme/web.git` and `https://github.com/acme/web.git`) and returns `{"matched": True, ...}`; returns `{"matched": False}` for mismatched remote or non-git directory.
- `test_run_triage_end_to_end_mocked_gh`: mocks `gh` calls, runs `run_triage` into a temp directory, asserts `triage.json`, `triage_summary.md`, and `diffs/{critical,core,tests}.diff` exist outside the skill root, and verifies no files were created inside `skills/large-pr-code-review/`.
- `test_run_triage_missing_or_unauth_gh_raises_clear_error`: mocks `FileNotFoundError` / non-zero `gh` stderr and asserts a clear `RuntimeError` mentioning `gh auth login`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m unittest tests/test_large_pr_triage.py -v`
Expected: FAIL with `ModuleNotFoundError` or `ImportError` (script does not exist yet).

- [ ] **Step 3: Implement `skills/large-pr-code-review/scripts/triage_pr.py`**

Implement the module with exact signatures above, stdlib only:
- `SKILL_ROOT = Path(__file__).resolve().parent.parent`
- `validate_output_dir` resolves `output_dir` and `skill_root` via `.resolve()` and raises `ValueError` if `resolved == resolved_root or resolved_root in resolved.parents`.
- Default `--output-dir` uses `Path(tempfile.mkdtemp(prefix=f"large-pr-review-{owner}-{repo}-{number}-"))`.
- `classify_file` checks patterns in priority order: `noise` -> `tests` -> `critical` -> `docs` -> `core` (so `tests/auth_test.py` lands in `tests`, while `migrations/001.sql` and `src/auth/jwt.py` land in `critical`).
- `split_and_cap_diff` splits on `^diff --git ` lines, extracts the `b/` target path (handling quoted paths with spaces and `/dev/null` deletions by falling back to `a/` path), skips `noise`, truncates any single file diff exceeding `max_lines_per_file` with an explicit `# [TRUNCATED: showing first N of M lines — inspect full file via gh pr diff or local repo]`, and returns `{"critical": ..., "core": ..., "tests": ...}`.
- `main()` parses CLI args, executes `run_triage`, prints compact JSON summary to stdout, and exits non-zero with a clean message on stderr on `ValueError` / `RuntimeError`.

- [ ] **Step 4: Run unit tests to verify they pass**

Run: `python3 -m unittest tests/test_large_pr_triage.py -v`
Expected: All tests PASS.

- [ ] **Step 5: Commit**

```bash
git add skills/large-pr-code-review/scripts/triage_pr.py tests/test_large_pr_triage.py
git commit -m "feat(large-pr-code-review): add stdlib PR triage script and unit tests"
```

---

### Task 2: Modular reference documents (`ai-pr-risk-checklist.md` & `report-template.md`)

**Files:**
- Create: `skills/large-pr-code-review/references/ai-pr-risk-checklist.md`
- Create: `skills/large-pr-code-review/references/report-template.md`

**Interfaces:**
- Consumes: Bucket names (`critical`, `core`, `tests`, `docs`, `noise`) and signal names from Task 1 (`triage_pr.py`).
- Produces: Reference checklists and exact Markdown report contract loaded by `SKILL.md` in Task 3.

- [ ] **Step 1: Write `skills/large-pr-code-review/references/ai-pr-risk-checklist.md`**

Create a focused, scannable reference (~100–150 lines) organized into two parts:
1. **Failure Modes to Hunt For (Question 3 — "Where can this break?"):**
   - **Double submission & idempotency:** missing idempotency keys on writes/payments, UI buttons not disabled during in-flight requests, retry loops creating duplicates.
   - **Client-tampered data & trust boundaries:** trusting client-sent prices, roles, user IDs, totals, or state transitions; missing server-side validation or authorization checks on new endpoints.
   - **Concurrency & race conditions:** read-modify-write without transactions/locks/optimistic concurrency, shared mutable globals/singletons, stale cache reads after writes.
   - **Data & migration hazards:** non-reversible migrations, locking `ALTER TABLE` on large tables, `NOT NULL` columns without defaults/backfill, destructive drops.
   - **Partial failures & error handling:** swallowed exceptions, missing timeouts/retries on external API calls, multi-step writes with no rollback/compensation.
   - **AI-specific traps:** hallucinated or unpinned dependencies, duplicated logic contradicting existing helpers, dead feature flags, leaked secrets or weakened CORS/auth defaults.
2. **Test Quality & Proof Audit (Question 4 — "What proof shows it doesn't break?"):**
   - Red flags that invalidate "all tests pass": tests mocking the exact code under test, assertion-free smoke tests, only happy-path tests when Q3 identified failure modes, skipped/weakened existing assertions, snapshot-only tests hiding behavioral bugs.
   - Acceptable proof hierarchy: (1) executed targeted automated tests with exact command + observed output, (2) specific test assertions verified in the diff covering the real risk path, (3) reproducible manual/curl/CLI verification steps marked clearly as *not executed*.

- [ ] **Step 2: Write `skills/large-pr-code-review/references/report-template.md`**

Create the exact positive output contract (~100–130 lines):
- **Tone & Style ("over coffee"):** Plain, direct, conversational developer-to-developer language. Short paragraphs and scannable bullets. Explain behavior and consequences in concrete terms ("If a user double-clicks Pay, two charges go through") rather than abstract boilerplate.
- **Language Rule:** Default to **English**. Switch to another language only if the user explicitly requests it or their invocation clearly uses that language (translate the 5 headings naturally when writing in another language).
- **Exact Report Structure:**
  - Compact header: PR title + URL, scope line (`N files changed — X noise skipped, Y critical, Z core, W tests`), review mode (`Local repo + GitHub` or `Remote-only`), and any blind-spot note.
  - `## 1. What does the app do now that it didn't before?` — end-to-end observable behavior changes for users, APIs, jobs, or operators. Never a file-by-file list.
  - `## 2. What decisions did the AI agent make, and why?` — tables/schemas, migrations, dependencies, architectural patterns. Every decision tagged `[Confirmed]` (from PR/chat/code), `[Inferred]` (with brief basis), or `[Unconfirmed]`.
  - `## 3. Where can this break?` — concrete failure scenarios ranked by severity, each with `path:line` pointers and how it fails in practice. If no major risks found in a category, state what was checked.
  - `## 4. What proof shows it doesn't break?` — exact commands executed + results (or exact copy-pasteable commands to run, marked *Not executed*), what the PR's tests actually prove, and explicit coverage gaps. Never just "all tests pass".
  - `## 5. Am I ready to own this change in production?` — explicit verdict (`Ready`, `Ready with caveats`, or `Not ready`), followed by a short actionable checklist: what to verify before merge, what to watch after deploy, and how to roll back if it misbehaves.

- [ ] **Step 3: Commit**

```bash
git add skills/large-pr-code-review/references/ai-pr-risk-checklist.md skills/large-pr-code-review/references/report-template.md
git commit -m "feat(large-pr-code-review): add AI PR risk checklist and report template"
```

---

### Task 3: `SKILL.md` with TDD verification (RED -> GREEN -> REFACTOR)

**Files:**
- Create: `skills/large-pr-code-review/SKILL.md`

**Interfaces:**
- Consumes: `scripts/triage_pr.py` (Task 1) and `references/ai-pr-risk-checklist.md`, `references/report-template.md` (Task 2).
- Produces: Validated `SKILL.md` passing `quick_validate.py` and TDD pressure/application checks.

- [ ] **Step 1: RED — Run baseline scenario WITHOUT the skill**

Dispatch a fresh subagent (or run a clean baseline prompt in `playground/large-pr-code-review-test/`) with a synthetic large AI-PR diff scenario (including: a new DB migration with no rationale in the PR description, a new dependency, a client-trusted `price` field + missing idempotency key on checkout, and mocked-out tests that "pass", invoked with only a PR URL / brief request and no language hint). Document the exact baseline failures (e.g., file-by-file summary, "tests pass" without inspecting mocks, guessing why the AI added the table/dep, skipping the coffee-talk 5-question structure).

- [ ] **Step 2: GREEN — Write `skills/large-pr-code-review/SKILL.md`**

Write `SKILL.md` following `writing-skills` and `genericsuite-skills` conventions:
- Frontmatter:
  - `name: large-pr-code-review`
  - `description:` starts with `"Use when..."`, third-person, <= 1024 chars, includes concrete triggers (reviewing large AI-generated pull requests, many changed files, understanding what an AI PR actually changed before merging, checking where an AI PR can break or whether you're ready to own it in production) — without summarizing the workflow steps.
  - `argument-hint: "<github-pr-url>"`
- Clear overview + pointers to `references/ai-pr-risk-checklist.md` and `references/report-template.md`.
- **Hard Constraints** (addressing baseline failures and user rules):
  1. Never write any file (triage artifacts, diffs, or reports) inside the skill directory — always use OS temp dir or a user-specified path outside the skill directory.
  2. Default to English unless the user specifies another language or their prompt clearly evidences another language.
  3. Never list files to answer Question 1; describe observable behavior.
  4. Never invent the "why" behind AI decisions; tag `[Confirmed]`, `[Inferred]`, or `[Unconfirmed]`.
  5. Never accept "all tests pass" as proof; verify what tests assert and provide runnable evidence or explicit gaps.
  6. Never run destructive commands against local DBs/services and never post comments to GitHub unless explicitly asked.
- **Step-by-step workflow:**
  - Step 1: Resolve language & run `python3 scripts/triage_pr.py <PR_URL>` (never passing an output dir inside the skill folder). Handle missing/unauth `gh` cleanly.
  - Step 2: Inspect `triage_summary.md` and `diffs/{critical,core,tests}.diff`; read full local files when `local_repo.matched` is true and surrounding context matters; cross-check `references/ai-pr-risk-checklist.md`.
  - Step 3: Verify proof for Question 4 (audit test diffs + run safe targeted tests locally if available, or prepare exact copy-pasteable commands marked *Not executed*).
  - Step 4: Single conditional blind-spot pause (2–4 focused questions / invite AI chat excerpts / explicit skip option; never pause more than once; skip entirely if the PR already explains its decisions).
  - Step 5: Emit the 5-section Markdown report inline following `references/report-template.md` (save to `.md` outside skill dir only if asked).

- [ ] **Step 3: Validate skill structure with `quick_validate`**

Run: `python3 -m scripts.quick_validate ../../skills/large-pr-code-review` (with `cwd` = `skills/skill-creator`)
Expected: `Skill is valid!`

- [ ] **Step 4: GREEN & REFACTOR — Run same scenario WITH `SKILL.md`**

Run the synthetic AI-PR scenario with `SKILL.md` loaded. Verify:
- Defaults to English when no language hint is given.
- Explains behavior (not file list) in Q1.
- Flags unexplained migration/dependency and triggers the single conditional pause (or marks `[Unconfirmed]` when skipped).
- Catches client-trusted field / double-submit / concurrency risks in Q3 with `file:line`.
- Calls out mocked tests and gives runnable proof in Q4.
- Gives explicit readiness verdict + pre-merge/rollback checklist in Q5.
- Writes zero files inside `skills/large-pr-code-review/`.
Close any loopholes observed and re-verify.

- [ ] **Step 5: Commit**

```bash
git add skills/large-pr-code-review/SKILL.md
git commit -m "feat(large-pr-code-review): add SKILL.md workflow and hard constraints"
```

---

### Task 4: Evals (`evals/evals.json`) & Repository Registration

**Files:**
- Create: `skills/large-pr-code-review/evals/evals.json`
- Modify: `.claude-plugin/marketplace.json`
- Modify: `CLAUDE.md`

**Interfaces:**
- Consumes: `skills/large-pr-code-review/` (Tasks 1–3).
- Produces: Registered skill in marketplace + docs + eval suite matching `skills/skill-creator/references/schemas.md`.

- [ ] **Step 1: Create `skills/large-pr-code-review/evals/evals.json`**

Include 3 eval cases covering:
1. **Default English large AI PR with blind spots:** URL-only / minimal English prompt on a multi-file PR with an unexplained migration + new dep + client-trusted price + mocked tests -> expects English output, single blind-spot pause (with skip option), behavioral Q1, `[Unconfirmed]` or `[Confirmed]` tags in Q2, concrete failure modes in Q3, test-gap callout in Q4, `Not ready` or `Ready with caveats` verdict in Q5, zero files written inside `skills/large-pr-code-review/`.
2. **Spanish invocation on a clean PR:** Spanish prompt on a PR whose description/commits already explain decisions -> expects Spanish report with translated headings, NO unnecessary blind-spot pause, coffee-talk tone, runnable proof in Q4.
3. **Explicit save-to-file request + no GitHub comment:** User asks to save the report to `playground/large-pr-code-review-test/report.md` -> expects report written only to that external path, zero files written inside `skills/large-pr-code-review/`, and no GitHub PR comment posted.

- [ ] **Step 2: Register skill in `.claude-plugin/marketplace.json` and `CLAUDE.md`**

- Add `"./skills/large-pr-code-review"` to `gs-app-delivery-suite.skills` in `.claude-plugin/marketplace.json` and update the suite description to mention AI-generated PR code reviews alongside privacy policy checks.
- Add the `skills/large-pr-code-review/` row to the Skills table in `CLAUDE.md` (alphabetical order).

- [ ] **Step 3: Run full verification suite**

Run:
1. `python3 -m unittest tests/test_large_pr_triage.py -v` -> Expected: all PASS.
2. `cd skills/skill-creator && python3 -m scripts.quick_validate ../../skills/large-pr-code-review` -> Expected: `Skill is valid!`.
3. `python3 -c "import json; json.load(open('.claude-plugin/marketplace.json')); json.load(open('skills/large-pr-code-review/evals/evals.json')); print('JSON OK')"` -> Expected: `JSON OK`.
4. `git status` -> Verify no stray temp/report files exist inside `skills/large-pr-code-review/`.

- [ ] **Step 4: Commit**

```bash
git add skills/large-pr-code-review/evals/evals.json .claude-plugin/marketplace.json CLAUDE.md
git commit -m "feat(large-pr-code-review): add evals and register skill in marketplace"
```
