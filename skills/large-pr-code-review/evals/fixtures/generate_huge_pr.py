#!/usr/bin/env python3
"""Generate a deterministic >300-file GitHub PR fixture (meta JSON + unified diff) for offline evals.

Python 3.8+ standard library only.
"""

from __future__ import annotations

import json
from pathlib import Path

FIXTURES_DIR = Path(__file__).resolve().parent


def generate_huge_pr_fixture(
    out_dir: Path = FIXTURES_DIR,
    pr_number: int = 350,
    total_files: int = 320,
) -> tuple[Path, Path]:
    """Generate a deterministic PR fixture with >300 files and matching meta/diff line counts."""
    assert total_files > 300, "Huge PR fixture must contain more than 300 files"

    entries: list[tuple[str, list[str]]] = [
        (
            "migrations/20261230_add_audit_log.sql",
            [
                "CREATE TABLE audit_log (",
                "  id UUID PRIMARY KEY,",
                "  actor_id UUID NOT NULL,",
                "  action TEXT NOT NULL",
                ");",
            ],
        ),
        (
            "src/auth/tokenGuard.ts",
            [
                "export function verifyToken(token: string): boolean {",
                "  return Boolean(token && token.length > 16);",
                "}",
            ],
        ),
        (
            "tests/auditLog.test.ts",
            [
                "test('verifies token guard rejects empty tokens', () => {",
                "  expect(verifyToken('')).toBe(false);",
                "});",
            ],
        ),
        (
            "docs/audit-log.md",
            [
                "# Audit Log",
                "Records high-risk mutations across services.",
            ],
        ),
        (
            "package-lock.json",
            [
                '{"lockfileVersion": 3}',
            ],
        ),
    ]

    remaining = total_files - len(entries)
    for idx in range(remaining):
        entries.append(
            (
                f"src/modules/mod_{idx:03d}.ts",
                [
                    f"export function handleModule{idx:03d}(input: string): string {{",
                    f"  return `mod_{idx:03d}:${{input}}`;",
                    "}",
                ],
            )
        )

    diff_chunks: list[str] = []
    meta_files: list[dict[str, object]] = []
    total_add = 0

    for rel_path, lines in entries:
        add_count = len(lines)
        total_add += add_count
        meta_files.append(
            {
                "path": rel_path,
                "additions": add_count,
                "deletions": 0,
            }
        )
        body = "\n".join(f"+{line}" for line in lines)
        diff_chunks.append(
            f"diff --git a/{rel_path} b/{rel_path}\n"
            "new file mode 100644\n"
            "--- /dev/null\n"
            f"+++ b/{rel_path}\n"
            f"@@ -0,0 +1,{add_count} @@\n"
            f"{body}"
        )

    meta = {
        "number": pr_number,
        "title": f"Large-scale modular refactor ({total_files} files)",
        "body": (
            "Splits legacy monolith handlers into modular TypeScript files, adds an "
            "audit_log migration and token guard, and updates unit tests and docs."
        ),
        "author": {"login": "ai-refactor-bot"},
        "baseRefName": "main",
        "headRefName": "feat/modular-refactor-350",
        "headRefOid": "e5f60718293a4b5c6d7e8f901234567890abcdef",
        "isCrossRepository": False,
        "additions": total_add,
        "deletions": 0,
        "changedFiles": len(meta_files),
        "commits": [{"messageHeadline": f"refactor: split {total_files} modules"}],
        "files": meta_files,
        "comments": [],
        "reviews": [],
        "statusCheckRollup": [
            {"name": "ci/unit", "status": "COMPLETED", "conclusion": "SUCCESS"}
        ],
    }

    meta_path = out_dir / f"pr-{pr_number}-meta.json"
    diff_path = out_dir / f"pr-{pr_number}.diff"
    meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    diff_path.write_text("\n".join(diff_chunks) + "\n", encoding="utf-8")
    return meta_path, diff_path


if __name__ == "__main__":
    generate_huge_pr_fixture()
