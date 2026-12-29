# Report Template & Style Contract

Use this exact structure and voice for every `large-pr-code-review` report.

---

## Language Rule

- **Default to English** when the user does not specify a language and their invocation does not clearly evidence another language (for example, pasting only a PR URL or using an English prompt).
- **Match the user's language** when they explicitly request one or invoke the skill in another language (e.g., Spanish prompt -> Spanish report, with the 5 section headings translated naturally).

---

## Tone & Voice ("Over Coffee")

Write as a sharp, pragmatic senior teammate explaining the PR to a fellow developer over coffee:
- Plain, direct, human language — short paragraphs, concrete scenarios, zero corporate filler.
- Explain *what happens in real life* ("If someone double-clicks Pay, we'll charge their card twice") rather than abstract labels ("Potential idempotency violation detected").
- Cite exact `path:line` pointers whenever referencing code, migrations, or tests so the developer can jump straight there.
- Keep it concise: aim for high signal over length. A developer should be able to read the whole report in 2–3 minutes and know whether to merge, test, or push back.

---

## Required Markdown Structure

Produce the report inline in Markdown using the exact 5-section layout below (only save to a `.md` file outside the skill directory if the user explicitly asks).

```markdown
# PR Review: #<number> — <PR title>        # (GitHub)
# MR Review: !<number> — <MR title>        # (GitLab)

- **PR / MR:** <github-pr-or-gitlab-mr-url> (`<head>` -> `<base>`)
- **Scope:** <total> files changed (<noise> noise skipped, <critical> critical, <core> core, <tests> tests, <docs> docs)
- **Review mode:** `Local repo + GitHub` | `Local repo + GitLab` | `Remote-only` *(note if `local_checkout_mismatch` was detected)*
- **Context notes:** *(Optional — mention if the developer provided extra context/chat excerpts, if blind spots were left unconfirmed, or if `diff_incomplete` left specific files uninspected)*

---

## 1. What does the app do now that it didn't before?

Explain the observable behavior change end-to-end: what users, API callers, background jobs, or operators can do now (or what behaves differently) compared to before this PR.

- Group by user-facing or system capability, **never** by file list.
- Mention any new endpoints, UI flows, scheduled jobs, or changed side effects in plain terms.

## 2. What decisions did the AI agent make, and why?

List the non-trivial technical choices the AI agent made: new database tables/columns, migrations, new or upgraded dependencies, auth/config changes, architectural patterns, or trade-offs.

For each decision, include:
- **What it chose** (with `path:line`)
- **Why** — tagged explicitly as one of:
  - `[Confirmed]` — backed by PR description, commit messages, PR comments, or developer/chat context
  - `[Inferred]` — reasonable technical inference from the code (state the basis briefly)
  - `[Unconfirmed]` — no rationale found in the PR/code and not confirmed by the developer

## 3. Where can this break?

List the concrete ways this change could fail in production, ordered from highest to lowest risk (e.g., double submission, client-tampered data, concurrency/race conditions, migration lock/rollback hazard, partial failures, auth gaps).

For each risk:
- **Scenario:** What actually goes wrong in plain language
- **Where:** `path:line`
- **Impact:** What the user or system experiences

If a major risk area was inspected and looks solid (e.g., idempotency key or DB transaction is properly in place), briefly note it so the developer knows it was checked.

## 4. What proof shows it doesn't break?

Show concrete evidence the developer can see or run — **never** write "all tests pass" as the answer.

- **Verified evidence:** Exact test/check commands executed locally (with observed result) and/or specific test cases inspected in `diffs/tests.diff` (`path:line`) explaining *what* they actually assert.
- **What is NOT proven yet (coverage gaps):** Explicitly call out mocked-away logic, missing failure-path tests (especially for the risks in Section 3), or unexecuted checks.
- **How to verify yourself:** Exact, copy-pasteable command(s) or manual steps the developer can run right now (label clearly as **Executed** or **Not executed**).

## 5. Am I ready to own this change in production?

Start with a bold, unambiguous verdict using one of three labels:
- **Verdict: Ready** — Behavior is clear, decisions are understood, no blocking failure modes, and proof covers the risky paths.
- **Verdict: Ready with caveats** — Core behavior looks sound, but 1–3 specific checks, confirmations, or small follow-ups are needed before (or right after) merge.
- **Verdict: Not ready** — Blocking production risk, unverified critical path, or major unexplained decision that the developer cannot safely own yet.

Follow the verdict with a short, practical checklist:
- **Before merging:** 1–4 concrete actions (things to fix, test, or confirm).
- **If it breaks in prod (rollback):** One or two sentences on whether a simple `git revert` is safe or if a migration/dependency/env change complicates rollback.
```
