import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILL_ROOT = REPO_ROOT / "skills" / "large-pr-code-review"
SCRIPT_PATH = SKILL_ROOT / "scripts" / "triage_pr.py"


def load_triage_module():
    if not SCRIPT_PATH.exists():
        raise ModuleNotFoundError(f"Script not found at {SCRIPT_PATH}")
    spec = importlib.util.spec_from_file_location("triage_pr", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class TestTriagePR(unittest.TestCase):
    def setUp(self):
        self.mod = load_triage_module()

    def test_parse_pr_url_variants(self):
        self.assertEqual(
            self.mod.parse_pr_url("https://github.com/acme/web/pull/42"),
            ("acme", "web", 42),
        )
        self.assertEqual(
            self.mod.parse_pr_url("https://github.com/acme/web/pull/42/files?w=1"),
            ("acme", "web", 42),
        )
        self.assertEqual(
            self.mod.parse_pr_url("https://github.com/acme/web/pull/42/commits#issuecomment-9"),
            ("acme", "web", 42),
        )
        with self.assertRaises(ValueError):
            self.mod.parse_pr_url("https://gitlab.com/acme/web/-/merge_requests/42")
        with self.assertRaises(ValueError):
            self.mod.parse_pr_url("https://github.com/acme/web/issues/42")

    def test_parse_review_url_github_and_gitlab_variants(self):
        gh = self.mod.parse_review_url("https://github.com/acme/web/pull/42/files?w=1")
        self.assertEqual(
            gh,
            {
                "platform": "github",
                "host": "github.com",
                "project_path": "acme/web",
                "owner": "acme",
                "repo": "web",
                "number": 42,
                "canonical_url": "https://github.com/acme/web/pull/42",
            },
        )

        gl = self.mod.parse_review_url("https://gitlab.com/acme/web/-/merge_requests/42")
        self.assertEqual(
            gl,
            {
                "platform": "gitlab",
                "host": "gitlab.com",
                "project_path": "acme/web",
                "owner": "acme",
                "repo": "web",
                "number": 42,
                "canonical_url": "https://gitlab.com/acme/web/-/merge_requests/42",
            },
        )

        gl_sub = self.mod.parse_review_url(
            "https://gitlab.com/acme/platform/subteam/web/-/merge_requests/99/diffs#note_1"
        )
        self.assertEqual(gl_sub["platform"], "gitlab")
        self.assertEqual(gl_sub["host"], "gitlab.com")
        self.assertEqual(gl_sub["project_path"], "acme/platform/subteam/web")
        self.assertEqual(gl_sub["owner"], "acme/platform/subteam")
        self.assertEqual(gl_sub["repo"], "web")
        self.assertEqual(gl_sub["number"], 99)
        self.assertEqual(
            gl_sub["canonical_url"],
            "https://gitlab.com/acme/platform/subteam/web/-/merge_requests/99",
        )

        gl_self = self.mod.parse_review_url(
            "https://gitlab.corp.internal/platform/api/-/merge_requests/12?tab=commits"
        )
        self.assertEqual(gl_self["platform"], "gitlab")
        self.assertEqual(gl_self["host"], "gitlab.corp.internal")
        self.assertEqual(gl_self["project_path"], "platform/api")
        self.assertEqual(gl_self["owner"], "platform")
        self.assertEqual(gl_self["repo"], "api")
        self.assertEqual(gl_self["number"], 12)
        self.assertEqual(
            gl_self["canonical_url"],
            "https://gitlab.corp.internal/platform/api/-/merge_requests/12",
        )

        for bad in (
            "https://github.com/acme/web/issues/42",
            "https://gitlab.com/acme/web/-/issues/42",
            "https://bitbucket.org/acme/web/pull-requests/1",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    self.mod.parse_review_url(bad)

    def test_validate_output_dir_rejects_skill_root_and_children_and_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fake_skill_root = tmp_path / "skill-dir"
            fake_skill_root.mkdir()

            # Reject skill root itself
            with self.assertRaises(ValueError):
                self.mod.validate_output_dir(fake_skill_root, fake_skill_root)

            # Reject child inside skill root
            with self.assertRaises(ValueError):
                self.mod.validate_output_dir(fake_skill_root / "reports", fake_skill_root)

            # Reject relative path resolving inside skill root
            with self.assertRaises(ValueError):
                self.mod.validate_output_dir(
                    tmp_path / "other" / ".." / "skill-dir" / "out", fake_skill_root
                )

            # Reject symlink outside skill root pointing inside skill root
            link_path = tmp_path / "sneaky-link"
            os.symlink(fake_skill_root, link_path)
            with self.assertRaises(ValueError):
                self.mod.validate_output_dir(link_path / "nested", fake_skill_root)

            # Accept external directory
            valid_out = tmp_path / "external-out"
            resolved = self.mod.validate_output_dir(valid_out, fake_skill_root)
            self.assertEqual(resolved, valid_out.resolve())

    def test_classify_file_buckets(self):
        cases = {
            "package-lock.json": "noise",
            "frontend/pnpm-lock.yaml": "noise",
            "dist/app.min.js": "noise",
            "src/__snapshots__/App.test.tsx.snap": "noise",
            "vendor/github.com/pkg/errors/errors.go": "noise",
            "migrations/001_add_orders.sql": "critical",
            "prisma/schema.prisma": "critical",
            "package.json": "critical",
            "backend/pyproject.toml": "critical",
            "src/auth/middleware.ts": "critical",
            ".github/workflows/ci.yml": "critical",
            ".gitlab-ci.yml": "critical",
            ".gitlab-ci.yaml": "critical",
            ".gitlab/ci/deploy.yml": "critical",
            "Dockerfile": "critical",
            "tests/test_orders.py": "tests",
            "src/orders.spec.ts": "tests",
            "__mocks__/stripe.ts": "tests",
            "tests/auth_test.py": "tests",
            "README.md": "docs",
            "docs/api.md": "docs",
            "src/services/checkout.ts": "core",
        }
        for path, expected in cases.items():
            with self.subTest(path=path):
                self.assertEqual(self.mod.classify_file(path), expected)

    def test_split_and_cap_diff_handles_noise_truncation_renames_and_binaries(self):
        big_core_lines = "\n".join(f"+line {i}" for i in range(450))
        raw_diff = (
            "diff --git a/package-lock.json b/package-lock.json\n"
            "--- a/package-lock.json\n"
            "+++ b/package-lock.json\n"
            "+noise line\n"
            "diff --git a/migrations/001.sql b/migrations/001.sql\n"
            "--- /dev/null\n"
            "+++ b/migrations/001.sql\n"
            "+CREATE TABLE orders (id INT);\n"
            'diff --git "a/src/my service.ts" "b/src/my service.ts"\n'
            '--- "a/src/my service.ts"\n'
            '+++ "b/src/my service.ts"\n'
            f"{big_core_lines}\n"
            "diff --git a/assets/logo.png b/assets/logo.png\n"
            "Binary files a/assets/logo.png and b/assets/logo.png differ\n"
            "diff --git a/src/old_name.py b/src/new_name.py\n"
            "similarity index 90%\n"
            "rename from src/old_name.py\n"
            "rename to src/new_name.py\n"
            "+def renamed(): pass\n"
            "diff --git a/tests/test_checkout.py b/tests/test_checkout.py\n"
            "--- a/tests/test_checkout.py\n"
            "+++ b/tests/test_checkout.py\n"
            "+def test_ok(): assert True\n"
        )
        buckets = self.mod.split_and_cap_diff(raw_diff, max_lines_per_file=400)
        self.assertNotIn("package-lock.json", buckets["critical"])
        self.assertNotIn("package-lock.json", buckets["core"])
        self.assertNotIn("package-lock.json", buckets["tests"])
        self.assertIn("CREATE TABLE orders", buckets["critical"])
        self.assertIn("[TRUNCATED:", buckets["core"])
        self.assertIn("src/new_name.py", buckets["core"])
        self.assertIn("test_checkout.py", buckets["tests"])

    def test_detect_signals_identifies_risks_and_empty_tests(self):
        pr_meta = {
            "body": "",
            "statusCheckRollup": [
                {"name": "ci/test", "conclusion": "FAILURE", "status": "COMPLETED"}
            ],
        }
        bucketed = {
            "critical": [
                {"path": "migrations/001_orders.sql", "additions": 30, "deletions": 0},
                {"path": "package.json", "additions": 2, "deletions": 0},
                {"path": "src/auth/jwt.ts", "additions": 15, "deletions": 5},
            ],
            "core": [{"path": "src/checkout.ts", "additions": 80, "deletions": 10}],
            "tests": [],
            "docs": [],
            "noise": [{"path": "package-lock.json", "additions": 900, "deletions": 100}],
        }
        signals = self.mod.detect_signals(pr_meta, bucketed)
        for expected in [
            "migrations_present",
            "dependencies_changed",
            "auth_or_security_touched",
            "empty_pr_description",
            "failing_ci_checks",
            "no_tests_changed",
        ]:
            self.assertIn(expected, signals)

    def test_detect_local_repo_matches_https_and_ssh_remotes(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            # SSH match
            with mock.patch.object(self.mod.subprocess, "run") as m_run:
                m_run.side_effect = [
                    subprocess.CompletedProcess(["git"], 0, stdout="origin\tgit@github.com:acme/web.git (fetch)\n", stderr=""),
                    subprocess.CompletedProcess(["git"], 0, stdout="feature/checkout\n", stderr=""),
                    subprocess.CompletedProcess(["git"], 0, stdout="abc1234567890\n", stderr=""),
                    subprocess.CompletedProcess(["git"], 0, stdout="", stderr=""),
                ]
                res = self.mod.detect_local_repo(
                    "acme",
                    "web",
                    tmp_path,
                    head_ref_name="feature/checkout",
                    head_ref_oid="abc1234567890",
                )
                self.assertTrue(res["matched"])
                self.assertEqual(res["current_branch"], "feature/checkout")
                self.assertEqual(res["head_commit"], "abc1234567890")
                self.assertTrue(res["branch_matches_pr"])
                self.assertTrue(res["commit_matches_pr"])
                self.assertTrue(res["clean_working_tree"])

            # HTTPS match (different commit/branch)
            with mock.patch.object(self.mod.subprocess, "run") as m_run:
                m_run.side_effect = [
                    subprocess.CompletedProcess(["git"], 0, stdout="origin\thttps://github.com/acme/web.git (fetch)\n", stderr=""),
                    subprocess.CompletedProcess(["git"], 0, stdout="main\n", stderr=""),
                    subprocess.CompletedProcess(["git"], 0, stdout="deadbeef\n", stderr=""),
                    subprocess.CompletedProcess(["git"], 0, stdout=" M src/app.ts\n", stderr=""),
                ]
                res = self.mod.detect_local_repo(
                    "acme",
                    "web",
                    tmp_path,
                    head_ref_name="feature/checkout",
                    head_ref_oid="abc1234567890",
                )
                self.assertTrue(res["matched"])
                self.assertFalse(res["branch_matches_pr"])
                self.assertFalse(res["commit_matches_pr"])
                self.assertFalse(res["clean_working_tree"])

            # Mismatch
            with mock.patch.object(self.mod.subprocess, "run") as m_run:
                m_run.return_value = subprocess.CompletedProcess(
                    ["git"], 0, stdout="origin\thttps://github.com/other/repo.git (fetch)\n", stderr=""
                )
                res = self.mod.detect_local_repo("acme", "web", tmp_path)
                self.assertFalse(res["matched"])

    def test_detect_local_repo_matches_gitlab_subgroups_and_self_hosted(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            # GitLab SSH nested subgroup
            with mock.patch.object(self.mod.subprocess, "run") as m_run:
                m_run.side_effect = [
                    subprocess.CompletedProcess(
                        ["git"],
                        0,
                        stdout="origin\tgit@gitlab.com:acme/platform/subteam/web.git (fetch)\n",
                        stderr="",
                    ),
                    subprocess.CompletedProcess(["git"], 0, stdout="feat/mr\n", stderr=""),
                    subprocess.CompletedProcess(["git"], 0, stdout="1111aaaa\n", stderr=""),
                    subprocess.CompletedProcess(["git"], 0, stdout="", stderr=""),
                ]
                res = self.mod.detect_local_repo(
                    "acme/platform/subteam",
                    "web",
                    tmp_path,
                    host="gitlab.com",
                    project_path="acme/platform/subteam/web",
                )
                self.assertTrue(res["matched"])
                self.assertEqual(res["current_branch"], "feat/mr")

            # GitLab HTTPS nested subgroup
            with mock.patch.object(self.mod.subprocess, "run") as m_run:
                m_run.side_effect = [
                    subprocess.CompletedProcess(
                        ["git"],
                        0,
                        stdout="origin\thttps://gitlab.com/acme/platform/subteam/web.git (fetch)\n",
                        stderr="",
                    ),
                    subprocess.CompletedProcess(["git"], 0, stdout="main\n", stderr=""),
                    subprocess.CompletedProcess(["git"], 0, stdout="2222bbbb\n", stderr=""),
                    subprocess.CompletedProcess(["git"], 0, stdout="", stderr=""),
                ]
                res = self.mod.detect_local_repo(
                    "acme/platform/subteam",
                    "web",
                    tmp_path,
                    host="gitlab.com",
                    project_path="acme/platform/subteam/web",
                )
                self.assertTrue(res["matched"])

            # Self-hosted GitLab SSH with custom port
            with mock.patch.object(self.mod.subprocess, "run") as m_run:
                m_run.side_effect = [
                    subprocess.CompletedProcess(
                        ["git"],
                        0,
                        stdout="origin\tssh://git@gitlab.corp.internal:2222/platform/api.git (fetch)\n",
                        stderr="",
                    ),
                    subprocess.CompletedProcess(["git"], 0, stdout="feat/api\n", stderr=""),
                    subprocess.CompletedProcess(["git"], 0, stdout="3333cccc\n", stderr=""),
                    subprocess.CompletedProcess(["git"], 0, stdout="", stderr=""),
                ]
                res = self.mod.detect_local_repo(
                    "platform",
                    "api",
                    tmp_path,
                    host="gitlab.corp.internal",
                    project_path="platform/api",
                )
                self.assertTrue(res["matched"])

            # Wrong host rejected even with identical project_path
            with mock.patch.object(self.mod.subprocess, "run") as m_run:
                m_run.return_value = subprocess.CompletedProcess(
                    ["git"],
                    0,
                    stdout="origin\thttps://github.com/platform/api.git (fetch)\n",
                    stderr="",
                )
                res = self.mod.detect_local_repo(
                    "platform",
                    "api",
                    tmp_path,
                    host="gitlab.corp.internal",
                    project_path="platform/api",
                )
                self.assertFalse(res["matched"])

    def test_run_triage_end_to_end_mocked_gh(self):
        pr_meta = {
            "number": 42,
            "title": "Add express checkout",
            "body": "AI generated express checkout.",
            "author": {"login": "dev1"},
            "baseRefName": "main",
            "headRefName": "feat/checkout",
            "additions": 120,
            "deletions": 10,
            "changedFiles": 3,
            "commits": [{"messageHeadline": "feat: add checkout"}],
            "files": [
                {"path": "migrations/001.sql", "additions": 20, "deletions": 0},
                {"path": "src/checkout.ts", "additions": 90, "deletions": 10},
                {"path": "package-lock.json", "additions": 10, "deletions": 0},
            ],
            "comments": [],
            "reviews": [],
            "statusCheckRollup": [],
        }
        raw_diff = (
            "diff --git a/migrations/001.sql b/migrations/001.sql\n"
            "+++ b/migrations/001.sql\n"
            "+CREATE TABLE checkout_sessions (id TEXT);\n"
            "diff --git a/src/checkout.ts b/src/checkout.ts\n"
            "+++ b/src/checkout.ts\n"
            "+export function pay(price: number) { return price; }\n"
            "diff --git a/package-lock.json b/package-lock.json\n"
            "+++ b/package-lock.json\n"
            "+{}\n"
        )
        before_skill_files = set(SKILL_ROOT.rglob("*")) if SKILL_ROOT.exists() else set()
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "triage-out"
            with mock.patch.object(self.mod.subprocess, "run") as m_run:
                m_run.side_effect = [
                    subprocess.CompletedProcess(["gh"], 0, stdout=json.dumps(pr_meta), stderr=""),
                    subprocess.CompletedProcess(["gh"], 0, stdout=raw_diff, stderr=""),
                    subprocess.CompletedProcess(["git"], 128, stdout="", stderr="not a git repo"),
                ]
                result = self.mod.run_triage(
                    "https://github.com/acme/web/pull/42",
                    output_dir=out_dir,
                    local_repo=Path(tmp),
                )
            self.assertTrue(Path(result["triage_json"]).exists())
            self.assertTrue(Path(result["triage_summary"]).exists())
            self.assertTrue((Path(result["diffs_dir"]) / "critical.diff").exists())
            self.assertTrue((Path(result["diffs_dir"]) / "core.diff").exists())
            self.assertTrue((Path(result["diffs_dir"]) / "tests.diff").exists())
            triage_data = json.loads(Path(result["triage_json"]).read_text())
            self.assertEqual(triage_data["pr"]["number"], 42)
            self.assertIn("no_tests_changed", triage_data["signals"])
            after_skill_files = set(SKILL_ROOT.rglob("*")) if SKILL_ROOT.exists() else set()
            self.assertEqual(before_skill_files, after_skill_files)

    def test_run_triage_missing_or_unauth_gh_raises_clear_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(self.mod.subprocess, "run", side_effect=FileNotFoundError("gh")):
                with self.assertRaises(RuntimeError) as ctx:
                    self.mod.run_triage("https://github.com/acme/web/pull/42", output_dir=Path(tmp) / "o1")
                self.assertIn("gh", str(ctx.exception).lower())

            with mock.patch.object(
                self.mod.subprocess,
                "run",
                return_value=subprocess.CompletedProcess(
                    ["gh"], 1, stdout="", stderr="To get started with GitHub CLI, please run: gh auth login"
                ),
            ):
                with self.assertRaises(RuntimeError) as ctx:
                    self.mod.run_triage("https://github.com/acme/web/pull/42", output_dir=Path(tmp) / "o2")
                self.assertIn("gh auth login", str(ctx.exception))

    def test_parse_json_stream_handles_single_and_paginated_arrays(self):
        self.assertEqual(self.mod._parse_json_stream(""), [])
        self.assertEqual(self.mod._parse_json_stream('[{"a": 1}]'), [{"a": 1}])
        self.assertEqual(
            self.mod._parse_json_stream('[{"a": 1}][{"a": 2}, {"a": 3}]'),
            [{"a": 1}, {"a": 2}, {"a": 3}],
        )

    def test_build_gitlab_unified_diff_handles_added_deleted_renamed_and_counts(self):
        big_lines = "\n".join(f"+line {i}" for i in range(420))
        entries = [
            {
                "old_path": "migrations/002.sql",
                "new_path": "migrations/002.sql",
                "new_file": True,
                "renamed_file": False,
                "deleted_file": False,
                "diff": "@@ -0,0 +1,2 @@\n+CREATE TABLE invoices (id INT);\n+CREATE INDEX idx ON invoices(id);\n",
            },
            {
                "old_path": "src/legacy.py",
                "new_path": "src/legacy.py",
                "new_file": False,
                "renamed_file": False,
                "deleted_file": True,
                "diff": "@@ -1,2 +0,0 @@\n-def old():\n-    return 1\n",
            },
            {
                "old_path": "src/old_billing.py",
                "new_path": "src/billing.py",
                "new_file": False,
                "renamed_file": True,
                "deleted_file": False,
                "diff": f"@@ -1,1 +1,421 @@\n-old\n{big_lines}\n",
            },
        ]
        unified, files, additions, deletions = self.mod._build_gitlab_unified_diff(entries)
        self.assertEqual(len(files), 3)
        self.assertEqual(additions, 422)
        self.assertEqual(deletions, 3)
        self.assertIn("--- /dev/null", unified)
        self.assertIn("+++ /dev/null", unified)
        self.assertIn("rename to src/billing.py", unified)

        buckets = self.mod.split_and_cap_diff(unified, max_lines_per_file=400, platform="gitlab")
        self.assertIn("CREATE TABLE invoices", buckets["critical"])
        self.assertIn("glab mr diff", buckets["critical"])
        self.assertIn("src/legacy.py", buckets["core"])

    def test_run_triage_end_to_end_mocked_glab(self):
        mr_meta = {
            "iid": 17,
            "title": "Add billing webhooks",
            "description": "",
            "author": {"username": "dev1"},
            "target_branch": "main",
            "source_branch": "feat/billing",
            "head_pipeline": {"status": "failed", "web_url": "https://gitlab.corp.internal/p/1"},
        }
        diffs_page1 = [
            {
                "old_path": ".gitlab-ci.yml",
                "new_path": ".gitlab-ci.yml",
                "new_file": False,
                "renamed_file": False,
                "deleted_file": False,
                "diff": "@@ -1 +1,2 @@\n stages:\n+  - billing\n",
            },
            {
                "old_path": "src/billing.py",
                "new_path": "src/billing.py",
                "new_file": True,
                "renamed_file": False,
                "deleted_file": False,
                "diff": "@@ -0,0 +1,2 @@\n+def charge(amount):\n+    return amount\n",
            },
        ]
        diffs_page2 = [
            {
                "old_path": "package-lock.json",
                "new_path": "package-lock.json",
                "new_file": False,
                "renamed_file": False,
                "deleted_file": False,
                "diff": "@@ -1 +1 @@\n-{}\n+{\"lock\": true}\n",
            }
        ]
        commits = [{"id": "abc1234", "title": "feat: add billing", "message": "feat: add billing\n"}]
        notes = [
            {"body": "assigned to @dev1", "author": {"username": "dev1"}, "system": True},
            {"body": "Please double-check idempotency.", "author": {"username": "rev1"}, "system": False},
        ]
        before_skill_files = set(SKILL_ROOT.rglob("*")) if SKILL_ROOT.exists() else set()
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "glab-out"
            with mock.patch.object(self.mod.subprocess, "run") as m_run:
                m_run.side_effect = [
                    subprocess.CompletedProcess(["glab"], 0, stdout=json.dumps(mr_meta), stderr=""),
                    subprocess.CompletedProcess(
                        ["glab"], 0, stdout=json.dumps(diffs_page1) + json.dumps(diffs_page2), stderr=""
                    ),
                    subprocess.CompletedProcess(["glab"], 0, stdout=json.dumps(commits), stderr=""),
                    subprocess.CompletedProcess(["glab"], 0, stdout=json.dumps(notes), stderr=""),
                    subprocess.CompletedProcess(["git"], 128, stdout="", stderr="not a git repo"),
                ]
                result = self.mod.run_triage(
                    "https://gitlab.corp.internal/acme/platform/web/-/merge_requests/17",
                    output_dir=out_dir,
                    local_repo=Path(tmp),
                )
                first_call_cmd = m_run.call_args_list[0][0][0]
                self.assertIn("--hostname", first_call_cmd)
                self.assertIn("gitlab.corp.internal", first_call_cmd)
                self.assertTrue(
                    any("acme%2Fplatform%2Fweb" in arg for arg in first_call_cmd),
                    f"Expected URL-encoded project path in {first_call_cmd}",
                )
                for idx in range(4):
                    call_cmd = m_run.call_args_list[idx][0][0]
                    self.assertIn("--hostname", call_cmd)
                    self.assertIn("gitlab.corp.internal", call_cmd)
                    self.assertTrue(
                        any("acme%2Fplatform%2Fweb" in arg for arg in call_cmd),
                        f"Expected URL-encoded project path in call {idx}: {call_cmd}",
                    )

            triage_data = json.loads(Path(result["triage_json"]).read_text())
            summary_text = Path(result["triage_summary"]).read_text()
            critical_diff = (Path(result["diffs_dir"]) / "critical.diff").read_text()
            core_diff = (Path(result["diffs_dir"]) / "core.diff").read_text()

            self.assertEqual(triage_data["pr"]["platform"], "gitlab")
            self.assertEqual(triage_data["pr"]["host"], "gitlab.corp.internal")
            self.assertEqual(triage_data["pr"]["number"], 17)
            self.assertEqual(len(triage_data["pr"]["comments"]), 1)
            self.assertEqual(triage_data["pr"]["comments"][0]["body"], "Please double-check idempotency.")
            self.assertEqual(
                triage_data["counts"],
                {"critical": 2, "core": 0, "tests": 0, "docs": 0, "noise": 1},
            )
            for sig in ("empty_pr_description", "failing_ci_checks", "no_tests_changed"):
                self.assertIn(sig, triage_data["signals"])
            self.assertIn("MR Triage Summary: !17", summary_text)
            self.assertIn(".gitlab-ci.yml", critical_diff)
            self.assertIn("src/billing.py", critical_diff)
            self.assertNotIn("package-lock.json", core_diff)
            after_skill_files = set(SKILL_ROOT.rglob("*")) if SKILL_ROOT.exists() else set()
            self.assertEqual(before_skill_files, after_skill_files)

    def test_build_gitlab_unified_diff_marks_omitted_and_binary_diffs(self):
        entries = [
            {
                "old_path": "migrations/009_huge.sql",
                "new_path": "migrations/009_huge.sql",
                "new_file": True,
                "renamed_file": False,
                "deleted_file": False,
                "too_large": True,
                "collapsed": False,
                "diff": "",
            },
            {
                "old_path": "src/big_service.py",
                "new_path": "src/big_service.py",
                "new_file": False,
                "renamed_file": False,
                "deleted_file": False,
                "too_large": False,
                "collapsed": True,
                "diff": "",
            },
            {
                "old_path": "src/model.wasm",
                "new_path": "src/model.wasm",
                "new_file": True,
                "renamed_file": False,
                "deleted_file": False,
                "diff": "",
            },
            {
                "old_path": "assets/logo.png",
                "new_path": "assets/logo.png",
                "new_file": True,
                "renamed_file": False,
                "deleted_file": False,
                "diff": "",
            },
        ]
        unified, files, additions, deletions = self.mod._build_gitlab_unified_diff(entries)
        self.assertEqual(len(files), 4)
        self.assertEqual(additions, 0)
        self.assertEqual(deletions, 0)
        buckets = self.mod.split_and_cap_diff(unified, max_lines_per_file=400, platform="gitlab")
        self.assertIn("GITLAB DIFF OMITTED", buckets["critical"])
        self.assertIn("too_large=True", buckets["critical"])
        self.assertIn("GITLAB DIFF OMITTED", buckets["core"])
        self.assertIn("collapsed=True", buckets["core"])
        self.assertIn("EMPTY OR BINARY DIFF", buckets["core"])
        self.assertNotIn("logo.png", buckets["core"])
        self.assertNotIn("logo.png", buckets["critical"])

    def test_gitlab_custom_http_port_uses_env_and_matches_ssh_remote_and_canceled_pipeline(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            # SSH remote matches bare hostname when MR URL has custom HTTPS port
            with mock.patch.object(self.mod.subprocess, "run") as m_run:
                m_run.side_effect = [
                    subprocess.CompletedProcess(
                        ["git"],
                        0,
                        stdout="origin\tssh://git@gitlab.corp.internal:2222/platform/api.git (fetch)\n",
                        stderr="",
                    ),
                    subprocess.CompletedProcess(["git"], 0, stdout="feat/port\n", stderr=""),
                    subprocess.CompletedProcess(["git"], 0, stdout="4444dddd\n", stderr=""),
                    subprocess.CompletedProcess(["git"], 0, stdout="", stderr=""),
                ]
                res = self.mod.detect_local_repo(
                    "platform",
                    "api",
                    tmp_path,
                    host="gitlab.corp.internal:8443",
                    project_path="platform/api",
                )
                self.assertTrue(res["matched"])

            # glab api uses GITLAB_HOST env var (not --hostname host:port) and detects canceled pipeline
            mr_meta = {
                "iid": 12,
                "title": "Port test",
                "description": "Detailed description of the change.",
                "author": {"username": "dev1"},
                "target_branch": "main",
                "source_branch": "feat/port",
                "head_pipeline": {"status": "canceled", "web_url": "https://gitlab.corp.internal:8443/p/2"},
            }
            with mock.patch.object(self.mod.subprocess, "run") as m_run:
                m_run.side_effect = [
                    subprocess.CompletedProcess(["glab"], 0, stdout=json.dumps(mr_meta), stderr=""),
                    subprocess.CompletedProcess(["glab"], 0, stdout="[]", stderr=""),
                    subprocess.CompletedProcess(["glab"], 0, stdout="[]", stderr=""),
                    subprocess.CompletedProcess(["glab"], 0, stdout="[]", stderr=""),
                    subprocess.CompletedProcess(["git"], 128, stdout="", stderr="not a git repo"),
                ]
                result = self.mod.run_triage(
                    "https://gitlab.corp.internal:8443/platform/api/-/merge_requests/12",
                    output_dir=tmp_path / "port-out",
                    local_repo=tmp_path,
                )
                for idx in range(4):
                    call_args, call_kwargs = m_run.call_args_list[idx]
                    self.assertNotIn("--hostname", call_args[0])
                    self.assertEqual(
                        (call_kwargs.get("env") or {}).get("GITLAB_HOST"),
                        "gitlab.corp.internal:8443",
                    )

            triage_data = json.loads(Path(result["triage_json"]).read_text())
            self.assertIn("failing_ci_checks", triage_data["signals"])

    def test_run_triage_missing_or_unauth_glab_raises_clear_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(self.mod.subprocess, "run", side_effect=FileNotFoundError("glab")):
                with self.assertRaises(RuntimeError) as ctx:
                    self.mod.run_triage(
                        "https://gitlab.com/acme/web/-/merge_requests/42",
                        output_dir=Path(tmp) / "g1",
                    )
                self.assertIn("glab", str(ctx.exception).lower())
                self.assertIn("glab auth login", str(ctx.exception))

            with mock.patch.object(
                self.mod.subprocess,
                "run",
                return_value=subprocess.CompletedProcess(
                    ["glab"], 1, stdout="", stderr="ERROR: no token found"
                ),
            ):
                with self.assertRaises(RuntimeError) as ctx:
                    self.mod.run_triage(
                        "https://gitlab.corp.internal/acme/web/-/merge_requests/42",
                        output_dir=Path(tmp) / "g2",
                    )
                self.assertIn("no token found", str(ctx.exception))
                self.assertIn("--hostname gitlab.corp.internal", str(ctx.exception))

    def test_classify_sensitive_files_as_critical(self):
        """Finding 3 & 4: camelCase auth, payments, Firebase rules, infra, schemas, agent docs."""
        sensitive_files = [
            "src/authService.ts",
            "src/authentication/index.ts",
            "src/AuthController.cs",
            "app/login.py",
            "lib/payments/charge.ts",
            "src/billing/invoice.ts",
            "firestore.rules",
            "storage.rules",
            "infra/main.tf",
            "serverless.yml",
            "Dockerfile.prod",
            ".gitlab-ci.yml",
            "Jenkinsfile",
            "src/db/schema.ts",
            "db/schema.rb",
            "CLAUDE.md",
            "AGENTS.md",
        ]
        for path in sensitive_files:
            with self.subTest(path=path):
                self.assertEqual(self.mod.classify_file(path), "critical")

        # Ensure camelCase boundary does not false-positive on unrelated words like "author"
        self.assertEqual(self.mod.classify_file("src/author.ts"), "core")

    def test_classify_real_code_in_build_dirs_not_noise_and_dart_generated_is_noise(self):
        """Finding 4 & 7: source files in build/ are not noise; Dart generated files are noise."""
        self.assertNotEqual(self.mod.classify_file("build/deploy.ts"), "noise")
        self.assertNotEqual(self.mod.classify_file("src/build/release.py"), "noise")
        self.assertEqual(self.mod.classify_file("dist/bundle.js"), "noise")
        self.assertEqual(self.mod.classify_file("coverage/lcov.info"), "noise")
        self.assertEqual(self.mod.classify_file("lib/model.g.dart"), "noise")
        self.assertEqual(self.mod.classify_file("lib/x.freezed.dart"), "noise")

    def test_classify_handwritten_js_in_build_dir_not_noise_a1(self):
        """A1: handwritten JS/MJS scripts in build/ must not be hidden as noise."""
        for path in (
            "build/deploy.js",
            "build/webpack.config.js",
            "src/build/release.mjs",
        ):
            with self.subTest(non_noise=path):
                self.assertEqual(self.mod.classify_file(path), "core")

        for path in (
            "dist/bundle.min.js",
            "dist/index.js",
            "build/static/js/main.a1b2c3d4.js",
            "coverage/lcov.info",
            "node_modules/x/index.js",
        ):
            with self.subTest(noise=path):
                self.assertEqual(self.mod.classify_file(path), "noise")

    def test_split_and_cap_diff_writes_docs_bucket_and_promotes_critical_diff_content(self):
        """Finding 3 & 4: docs.diff is saved and core files with critical diff patterns are promoted."""
        raw_diff = (
            "diff --git a/docs/runbook.md b/docs/runbook.md\n"
            "--- a/docs/runbook.md\n"
            "+++ b/docs/runbook.md\n"
            "+## Rollback steps\n"
            "diff --git a/src/utils/helper.py b/src/utils/helper.py\n"
            "--- a/src/utils/helper.py\n"
            "+++ b/src/utils/helper.py\n"
            "+cursor.execute('ALTER TABLE users ADD COLUMN role TEXT')\n"
        )
        buckets = self.mod.split_and_cap_diff(raw_diff, max_lines_per_file=400)
        self.assertIn("docs", buckets)
        self.assertIn("Rollback steps", buckets["docs"])
        self.assertIn("ALTER TABLE users", buckets["critical"])
        self.assertNotIn("src/utils/helper.py", buckets["core"])

    def test_detect_signals_tests_deleted_ci_incomplete_and_local_mismatch(self):
        """Finding 5 & 6: detect tests_deleted, ci_incomplete, and local_checkout_mismatch."""
        pr_meta = {
            "body": "Detailed PR explanation for testing signals.",
            "statusCheckRollup": [
                {"name": "ci/build", "status": "IN_PROGRESS", "conclusion": ""},
                {"name": "ci/lint", "status": "COMPLETED", "conclusion": "CANCELLED"},
            ],
        }
        bucketed = {
            "critical": [],
            "core": [{"path": "src/app.py", "additions": 10, "deletions": 2}],
            "tests": [{"path": "tests/test_app.py", "additions": 0, "deletions": 45}],
            "docs": [],
            "noise": [],
        }
        local_info = {
            "matched": True,
            "current_branch": "main",
            "head_commit": "1111111",
            "pr_head_ref": "feat/x",
            "pr_head_commit": "2222222",
            "branch_matches_pr": False,
            "commit_matches_pr": False,
        }
        signals = self.mod.detect_signals(pr_meta, bucketed, local_info=local_info)
        self.assertIn("tests_deleted", signals)
        self.assertIn("ci_incomplete", signals)
        self.assertIn("local_checkout_mismatch", signals)

    def test_github_huge_pr_406_falls_back_to_paginated_files_api(self):
        """Finding 1: when gh pr diff returns 406 too large, fall back to paginated PR files API."""
        pr_meta = {
            "number": 900,
            "title": "Massive AI refactor",
            "body": "Huge PR exceeding GitHub 300-file diff limit.",
            "author": {"login": "dev1"},
            "baseRefName": "main",
            "headRefName": "feat/massive",
            "headRefOid": "abc999",
            "additions": 25000,
            "deletions": 1000,
            "changedFiles": 350,
            "commits": [{"messageHeadline": "feat: massive"}],
            "files": [{"path": "src/app.ts", "additions": 10, "deletions": 2}],
            "comments": [],
            "reviews": [],
            "statusCheckRollup": [],
        }
        api_files = [
            {
                "filename": "src/authService.ts",
                "status": "modified",
                "additions": 12,
                "deletions": 2,
                "patch": "@@ -1,2 +1,3 @@\n+export function verify() { return true; }",
            },
            {
                "filename": "src/giant_file.ts",
                "status": "modified",
                "additions": 5000,
                "deletions": 0,
                # No patch key -> omitted by GitHub API
            },
        ]
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "huge-out"
            with mock.patch.object(self.mod.subprocess, "run") as m_run:
                m_run.side_effect = [
                    subprocess.CompletedProcess(["gh"], 0, stdout=json.dumps(pr_meta), stderr=""),
                    subprocess.CompletedProcess(
                        ["gh"],
                        1,
                        stdout="",
                        stderr="HTTP 406: Sorry, the diff exceeded the maximum number of files (300).",
                    ),
                    subprocess.CompletedProcess(["gh"], 0, stdout=json.dumps(api_files), stderr=""),
                    subprocess.CompletedProcess(["git"], 128, stdout="", stderr="not a git repo"),
                ]
                result = self.mod.run_triage(
                    "https://github.com/acme/web/pull/900",
                    output_dir=out_dir,
                    local_repo=Path(tmp),
                )
            triage_data = json.loads(Path(result["triage_json"]).read_text())
            summary_text = Path(result["triage_summary"]).read_text()
            critical_diff = (Path(result["diffs_dir"]) / "critical.diff").read_text()
            core_diff = (Path(result["diffs_dir"]) / "core.diff").read_text()

            self.assertTrue(triage_data["diff_fallback"]["used"])
            self.assertEqual(triage_data["diff_fallback"]["strategy"], "github_files_api")
            self.assertIn("src/giant_file.ts", triage_data["diff_fallback"]["omitted_files"])
            self.assertIn("diff_incomplete", triage_data["signals"])
            self.assertIn("src/authService.ts", critical_diff)
            self.assertIn("GITHUB DIFF OMITTED", core_diff)
            self.assertIn("Fallback", summary_text)

    def test_github_huge_pr_falls_back_to_local_git_diff_when_api_fails(self):
        """Finding 1: when both gh pr diff (406) and paginated API fail, fall back to local git diff."""
        pr_meta = {
            "number": 901,
            "title": "Massive PR with local checkout",
            "body": "Exceeds API limits; local checkout available.",
            "author": {"login": "dev1"},
            "baseRefName": "main",
            "headRefName": "feat/huge-local",
            "headRefOid": "cafe1234",
            "additions": 1,
            "deletions": 0,
            "changedFiles": 1,
            "commits": [{"messageHeadline": "feat: huge"}],
            "files": [{"path": "src/app.ts", "additions": 1, "deletions": 0}],
            "comments": [],
            "reviews": [],
            "statusCheckRollup": [],
        }
        local_diff = (
            "diff --git a/src/app.ts b/src/app.ts\n"
            "--- a/src/app.ts\n"
            "+++ b/src/app.ts\n"
            "+export const ok = true;\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "huge-local-out"
            with mock.patch.object(self.mod.subprocess, "run") as m_run:
                m_run.side_effect = [
                    subprocess.CompletedProcess(["gh"], 0, stdout=json.dumps(pr_meta), stderr=""),
                    subprocess.CompletedProcess(
                        ["gh"], 1, stdout="", stderr="HTTP 406: diff is too large"
                    ),
                    subprocess.CompletedProcess(
                        ["gh"], 1, stdout="", stderr="HTTP 422: pagination failed"
                    ),
                    subprocess.CompletedProcess(
                        ["git"], 0, stdout="origin\thttps://github.com/acme/web.git (fetch)\n", stderr=""
                    ),
                    subprocess.CompletedProcess(["git"], 0, stdout=local_diff, stderr=""),
                    subprocess.CompletedProcess(
                        ["git"], 0, stdout="origin\thttps://github.com/acme/web.git (fetch)\n", stderr=""
                    ),
                    subprocess.CompletedProcess(["git"], 0, stdout="feat/huge-local\n", stderr=""),
                    subprocess.CompletedProcess(["git"], 0, stdout="cafe1234\n", stderr=""),
                    subprocess.CompletedProcess(["git"], 0, stdout="", stderr=""),
                ]
                result = self.mod.run_triage(
                    "https://github.com/acme/web/pull/901",
                    output_dir=out_dir,
                    local_repo=Path(tmp),
                )
            triage_data = json.loads(Path(result["triage_json"]).read_text())
            core_diff = (Path(result["diffs_dir"]) / "core.diff").read_text()
            self.assertTrue(triage_data["diff_fallback"]["used"])
            self.assertEqual(triage_data["diff_fallback"]["strategy"], "local_git_diff")
            self.assertFalse(triage_data["diff_fallback"]["incomplete"])
            self.assertTrue(triage_data["local_repo"]["commit_matches_pr"])
            self.assertIn("export const ok = true;", core_diff)

    def test_evals_json_and_fixtures_are_valid_and_present(self):
        """Finding 8: evals/evals.json includes valid fixture files for every eval case."""
        evals_path = SKILL_ROOT / "evals" / "evals.json"
        data = json.loads(evals_path.read_text(encoding="utf-8"))
        self.assertEqual(data["skill_name"], "large-pr-code-review")
        self.assertGreaterEqual(len(data["evals"]), 4)
        for ev in data["evals"]:
            self.assertTrue(ev.get("files"), f"Eval {ev['id']} must include fixture files")
            for rel_path in ev["files"]:
                fixture_path = SKILL_ROOT / rel_path
                self.assertTrue(fixture_path.exists(), f"Missing fixture: {fixture_path}")
                if fixture_path.suffix == ".json":
                    json.loads(fixture_path.read_text(encoding="utf-8"))

    def test_offline_mode_github_and_gitlab_fixtures_a2(self):
        """A2: --from-meta and --from-diff run full triage offline for GitHub and GitLab fixtures."""
        fixtures_dir = SKILL_ROOT / "evals" / "fixtures"

        def forbid_network_cli(cmd, *args, **kwargs):
            if cmd and cmd[0] in {"gh", "glab"}:
                raise AssertionError(f"Offline mode must never invoke {cmd[0]}: {cmd}")
            return subprocess.CompletedProcess(cmd, 128, stdout="", stderr="not a git repo")

        with tempfile.TemporaryDirectory() as tmp:
            gh_out = Path(tmp) / "gh-offline"
            gl_out = Path(tmp) / "gl-offline"
            with mock.patch.object(self.mod.subprocess, "run", side_effect=forbid_network_cli):
                rc_gh = self.mod.main(
                    [
                        "https://github.com/acme/shop/pull/188",
                        "--from-meta",
                        str(fixtures_dir / "pr-188-meta.json"),
                        "--from-diff",
                        str(fixtures_dir / "pr-188.diff"),
                        "--output-dir",
                        str(gh_out),
                        "--local-repo",
                        tmp,
                    ]
                )
                self.assertEqual(rc_gh, 0)
                gh_triage = json.loads((gh_out / "triage.json").read_text(encoding="utf-8"))
                self.assertEqual(gh_triage["pr"]["platform"], "github")
                self.assertEqual(gh_triage["pr"]["number"], 188)
                self.assertEqual(gh_triage["counts"]["critical"], 3)
                self.assertEqual(gh_triage["counts"]["tests"], 1)
                self.assertEqual(gh_triage["counts"]["noise"], 1)
                self.assertIn("migrations_present", gh_triage["signals"])
                self.assertIn("dependencies_changed", gh_triage["signals"])
                self.assertTrue((gh_out / "diffs" / "critical.diff").read_text().strip())

                rc_gl = self.mod.main(
                    [
                        "https://gitlab.com/acme/platform/shop/-/merge_requests/84",
                        "--from-meta",
                        str(fixtures_dir / "mr-84-meta.json"),
                        "--from-diff",
                        str(fixtures_dir / "mr-84-diffs.json"),
                        "--output-dir",
                        str(gl_out),
                        "--local-repo",
                        tmp,
                    ]
                )
                self.assertEqual(rc_gl, 0)
                gl_triage = json.loads((gl_out / "triage.json").read_text(encoding="utf-8"))
                self.assertEqual(gl_triage["pr"]["platform"], "gitlab")
                self.assertEqual(gl_triage["pr"]["number"], 84)
                self.assertEqual(gl_triage["counts"]["critical"], 2)
                self.assertIn("no_tests_changed", gl_triage["signals"])
                self.assertIn("MR Triage Summary: !84", (gl_out / "triage_summary.md").read_text())

    def test_fixture_metadata_counts_match_diffs_a2(self):
        """A2: every GitHub fixture metadata file has additions/deletions matching its diff."""
        fixtures_dir = SKILL_ROOT / "evals" / "fixtures"
        for meta_path in sorted(fixtures_dir.glob("pr-*-meta.json")):
            diff_path = meta_path.with_name(meta_path.name.replace("-meta.json", ".diff"))
            self.assertTrue(diff_path.exists(), f"Missing diff for {meta_path.name}")
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            raw_diff = diff_path.read_text(encoding="utf-8")

            # Count +/- lines per file in unified diff
            diff_counts: dict[str, tuple[int, int]] = {}
            current_file = None
            add_c = del_c = 0
            for line in raw_diff.splitlines():
                if line.startswith("diff --git "):
                    if current_file is not None:
                        diff_counts[current_file] = (add_c, del_c)
                    tokens = line.split()
                    current_file = tokens[-1][2:] if tokens[-1].startswith("b/") else tokens[-1]
                    add_c = del_c = 0
                elif line.startswith("+") and not line.startswith("+++ "):
                    add_c += 1
                elif line.startswith("-") and not line.startswith("--- "):
                    del_c += 1
            if current_file is not None:
                diff_counts[current_file] = (add_c, del_c)

            with self.subTest(fixture=meta_path.name):
                self.assertEqual(meta["changedFiles"], len(diff_counts))
                self.assertEqual(len(meta["files"]), len(diff_counts))
                total_add = 0
                total_del = 0
                for entry in meta["files"]:
                    path = entry["path"]
                    self.assertIn(path, diff_counts)
                    exp_add, exp_del = diff_counts[path]
                    self.assertEqual(entry["additions"], exp_add, f"{meta_path.name}: {path} additions")
                    self.assertEqual(entry["deletions"], exp_del, f"{meta_path.name}: {path} deletions")
                    total_add += exp_add
                    total_del += exp_del
                self.assertEqual(meta["additions"], total_add)
                self.assertEqual(meta["deletions"], total_del)

    def test_huge_pr_fixture_over_300_files_exists_and_runs_offline_a2(self):
        """A2: a code-generated huge PR fixture (>300 files) exists and runs offline."""
        fixtures_dir = SKILL_ROOT / "evals" / "fixtures"
        huge_meta_path = fixtures_dir / "pr-350-meta.json"
        huge_diff_path = fixtures_dir / "pr-350.diff"
        self.assertTrue(huge_meta_path.exists(), "Expected generated huge PR meta fixture")
        self.assertTrue(huge_diff_path.exists(), "Expected generated huge PR diff fixture")

        meta = json.loads(huge_meta_path.read_text(encoding="utf-8"))
        self.assertGreater(meta["changedFiles"], 300)
        self.assertEqual(len(meta["files"]), meta["changedFiles"])

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "huge-offline"
            with mock.patch.object(
                self.mod.subprocess,
                "run",
                return_value=subprocess.CompletedProcess(["git"], 128, stdout="", stderr="not a git repo"),
            ):
                rc = self.mod.main(
                    [
                        "https://github.com/acme/shop/pull/350",
                        "--from-meta",
                        str(huge_meta_path),
                        "--from-diff",
                        str(huge_diff_path),
                        "--output-dir",
                        str(out_dir),
                        "--local-repo",
                        tmp,
                    ]
                )
            self.assertEqual(rc, 0)
            triage_data = json.loads((out_dir / "triage.json").read_text(encoding="utf-8"))
            self.assertEqual(sum(triage_data["counts"].values()), meta["changedFiles"])

    def test_cli_truncation_skill_dir_block_and_invalid_url_rejection_a2(self):
        """A2: CLI enforces max-file-diff-lines truncation, skill-dir write block, and invalid URL rejection."""
        fixtures_dir = SKILL_ROOT / "evals" / "fixtures"
        with tempfile.TemporaryDirectory() as tmp:
            # 1. Invalid URL rejected by CLI
            rc_bad_url = self.mod.main(
                ["https://bitbucket.org/acme/shop/pull-requests/1", "--output-dir", tmp]
            )
            self.assertEqual(rc_bad_url, 1)

            # 2. Output inside skill directory rejected by CLI
            rc_skill_dir = self.mod.main(
                [
                    "https://github.com/acme/shop/pull/188",
                    "--from-meta",
                    str(fixtures_dir / "pr-188-meta.json"),
                    "--from-diff",
                    str(fixtures_dir / "pr-188.diff"),
                    "--output-dir",
                    str(SKILL_ROOT / "forbidden-out"),
                ]
            )
            self.assertEqual(rc_skill_dir, 1)
            self.assertFalse((SKILL_ROOT / "forbidden-out").exists())

            # 3. Long file diff truncated by --max-file-diff-lines
            long_meta = {
                "number": 500,
                "title": "Long file",
                "body": "Testing truncation of long file diffs.",
                "author": {"login": "dev"},
                "baseRefName": "main",
                "headRefName": "feat/long",
                "headRefOid": "1234567890",
                "additions": 60,
                "deletions": 0,
                "changedFiles": 1,
                "commits": [],
                "files": [{"path": "src/long.py", "additions": 60, "deletions": 0}],
                "comments": [],
                "reviews": [],
                "statusCheckRollup": [],
            }
            long_diff = (
                "diff --git a/src/long.py b/src/long.py\n"
                "--- /dev/null\n"
                "+++ b/src/long.py\n"
                "@@ -0,0 +1,60 @@\n"
                + "".join(f"+x_{i} = {i}\n" for i in range(60))
            )
            meta_file = Path(tmp) / "long-meta.json"
            diff_file = Path(tmp) / "long.diff"
            meta_file.write_text(json.dumps(long_meta), encoding="utf-8")
            diff_file.write_text(long_diff, encoding="utf-8")
            out_dir = Path(tmp) / "long-out"
            with mock.patch.object(
                self.mod.subprocess,
                "run",
                return_value=subprocess.CompletedProcess(["git"], 128, stdout="", stderr="not a git repo"),
            ):
                rc_trunc = self.mod.main(
                    [
                        "https://github.com/acme/shop/pull/500",
                        "--from-meta",
                        str(meta_file),
                        "--from-diff",
                        str(diff_file),
                        "--output-dir",
                        str(out_dir),
                        "--local-repo",
                        tmp,
                        "--max-file-diff-lines",
                        "20",
                    ]
                )
            self.assertEqual(rc_trunc, 0)
            core_diff = (out_dir / "diffs" / "core.diff").read_text(encoding="utf-8")
            self.assertIn("[TRUNCATED: showing first 20 of", core_diff)

    def test_local_git_diff_rejects_mismatched_remote_and_raises_original_error_b1(self):
        """B1: a foreign local repo with matching branch names must never supply diff code."""
        pr_meta = {
            "number": 902,
            "title": "Huge PR in acme/web",
            "body": "Testing foreign repo rejection.",
            "author": {"login": "dev1"},
            "baseRefName": "main",
            "headRefName": "feat/shared-branch",
            "headRefOid": "deadbeef1234",
            "additions": 500,
            "deletions": 10,
            "changedFiles": 320,
            "commits": [],
            "files": [],
            "comments": [],
            "reviews": [],
            "statusCheckRollup": [],
        }
        git_diff_called = False

        def fake_run(cmd, *args, **kwargs):
            nonlocal git_diff_called
            if cmd[:3] == ["gh", "pr", "view"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(pr_meta), stderr="")
            if cmd[:3] == ["gh", "pr", "diff"]:
                return subprocess.CompletedProcess(
                    cmd, 1, stdout="", stderr="HTTP 406: diff exceeded maximum number of files (300)"
                )
            if cmd[:2] == ["gh", "api"]:
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="HTTP 422: pagination failed")
            if cmd[0] == "git" and "remote" in cmd:
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    stdout="origin\thttps://github.com/other-org/unrelated-repo.git (fetch)\n",
                    stderr="",
                )
            if cmd[0] == "git" and "diff" in cmd:
                git_diff_called = True
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    stdout="diff --git a/secret.py b/secret.py\n+++ b/secret.py\n+FOREIGN_CODE = 1\n",
                    stderr="",
                )
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="unexpected")

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(self.mod.subprocess, "run", side_effect=fake_run):
                with self.assertRaises(RuntimeError) as ctx:
                    self.mod.run_triage(
                        "https://github.com/acme/web/pull/902",
                        output_dir=Path(tmp) / "out",
                        local_repo=Path(tmp),
                    )
            self.assertFalse(git_diff_called, "git diff must NOT run when remote does not match PR repo")
            self.assertIn("406", str(ctx.exception))

    def test_local_git_diff_branch_fallback_marks_incomplete_b1(self):
        """B1: falling back to branch names when headRefOid is unavailable marks incomplete=True."""
        pr_meta = {
            "number": 903,
            "title": "Huge PR branch-only fallback",
            "body": "Commit OID missing locally; branch exists.",
            "author": {"login": "dev1"},
            "baseRefName": "main",
            "headRefName": "feat/huge",
            "headRefOid": "missingoid999",
            "additions": 1,
            "deletions": 0,
            "changedFiles": 1,
            "commits": [],
            "files": [],
            "comments": [],
            "reviews": [],
            "statusCheckRollup": [],
        }
        local_diff = (
            "diff --git a/src/app.ts b/src/app.ts\n"
            "--- a/src/app.ts\n"
            "+++ b/src/app.ts\n"
            "+export const v = 1;\n"
        )

        def fake_run(cmd, *args, **kwargs):
            if cmd[:3] == ["gh", "pr", "view"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(pr_meta), stderr="")
            if cmd[:3] == ["gh", "pr", "diff"]:
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="HTTP 406: diff is too large")
            if cmd[:2] == ["gh", "api"]:
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="HTTP 500: api error")
            if cmd[0] == "git" and "remote" in cmd:
                return subprocess.CompletedProcess(
                    cmd, 0, stdout="origin\thttps://github.com/acme/web.git (fetch)\n", stderr=""
                )
            if cmd[0] == "git" and "diff" in cmd:
                spec = cmd[-1]
                if "missingoid999" in spec:
                    return subprocess.CompletedProcess(cmd, 128, stdout="", stderr="bad revision")
                return subprocess.CompletedProcess(cmd, 0, stdout=local_diff, stderr="")
            if cmd[0] == "git" and "--abbrev-ref" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="feat/huge\n", stderr="")
            if cmd[0] == "git" and "rev-parse" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="differentoid\n", stderr="")
            if cmd[0] == "git" and "status" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="unexpected")

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(self.mod.subprocess, "run", side_effect=fake_run):
                res = self.mod.run_triage(
                    "https://github.com/acme/web/pull/903",
                    output_dir=Path(tmp) / "out",
                    local_repo=Path(tmp),
                )
            triage_data = json.loads(Path(res["triage_json"]).read_text(encoding="utf-8"))
            self.assertTrue(triage_data["diff_fallback"]["used"])
            self.assertEqual(triage_data["diff_fallback"]["strategy"], "local_git_diff")
            self.assertTrue(triage_data["diff_fallback"]["incomplete"])
            self.assertIn("diff_incomplete", triage_data["signals"])

    def test_local_git_diff_reconstructs_files_and_counts_from_diff_b1(self):
        """B1: local git diff reconstructs file list and +/- counts from the diff itself."""
        pr_meta = {
            "number": 904,
            "title": "Huge PR local reconstruction",
            "body": "Reconstruct file list from local git diff.",
            "author": {"login": "dev1"},
            "baseRefName": "main",
            "headRefName": "feat/reconstruct",
            "headRefOid": "exactoid777",
            "additions": 6,
            "deletions": 1,
            "changedFiles": 3,
            "commits": [],
            "files": [{"path": "src/only_one.ts", "additions": 1, "deletions": 0}],
            "comments": [],
            "reviews": [],
            "statusCheckRollup": [],
        }
        local_diff = (
            "diff --git a/migrations/001.sql b/migrations/001.sql\n"
            "--- /dev/null\n"
            "+++ b/migrations/001.sql\n"
            "+CREATE TABLE t (id INT);\n"
            "+CREATE INDEX i ON t(id);\n"
            "diff --git a/src/service.ts b/src/service.ts\n"
            "--- a/src/service.ts\n"
            "+++ b/src/service.ts\n"
            "-export const old = 1;\n"
            "+export const fresh = 2;\n"
            "+export const extra = 3;\n"
            "diff --git a/tests/service.test.ts b/tests/service.test.ts\n"
            "--- /dev/null\n"
            "+++ b/tests/service.test.ts\n"
            "+test('works', () => {\n"
            "+  expect(true).toBe(true);\n"
            "+});\n"
        )

        def fake_run(cmd, *args, **kwargs):
            if cmd[:3] == ["gh", "pr", "view"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(pr_meta), stderr="")
            if cmd[:3] == ["gh", "pr", "diff"]:
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="HTTP 406: diff too large")
            if cmd[:2] == ["gh", "api"]:
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="HTTP 422: failed")
            if cmd[0] == "git" and "remote" in cmd:
                return subprocess.CompletedProcess(
                    cmd, 0, stdout="origin\thttps://github.com/acme/web.git (fetch)\n", stderr=""
                )
            if cmd[0] == "git" and "diff" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout=local_diff, stderr="")
            if cmd[0] == "git" and "--abbrev-ref" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="feat/reconstruct\n", stderr="")
            if cmd[0] == "git" and "rev-parse" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="exactoid777\n", stderr="")
            if cmd[0] == "git" and "status" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="unexpected")

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(self.mod.subprocess, "run", side_effect=fake_run):
                res = self.mod.run_triage(
                    "https://github.com/acme/web/pull/904",
                    output_dir=Path(tmp) / "out",
                    local_repo=Path(tmp),
                )
            triage_data = json.loads(Path(res["triage_json"]).read_text(encoding="utf-8"))
            self.assertEqual(triage_data["counts"]["critical"], 1)
            self.assertEqual(triage_data["counts"]["core"], 1)
            self.assertEqual(triage_data["counts"]["tests"], 1)
            self.assertEqual(triage_data["buckets"]["core"][0], {"path": "src/service.ts", "additions": 2, "deletions": 1, "status": "modified"})
            self.assertNotIn("no_tests_changed", triage_data["signals"])
            self.assertFalse(triage_data["diff_fallback"]["incomplete"])

    def _make_150_file_fixture(self, diff_file_count: int = 150):
        first_100 = [
            {"path": f"src/mod_{i:03d}.ts", "additions": 1, "deletions": 0} for i in range(100)
        ]
        all_150_api = [
            {
                "filename": f"src/mod_{i:03d}.ts",
                "status": "added",
                "additions": 1,
                "deletions": 0,
            }
            for i in range(149)
        ] + [
            {
                "filename": "tests/test_billing.py",
                "status": "added",
                "additions": 2,
                "deletions": 0,
            }
        ]
        diff_chunks = []
        for idx in range(min(diff_file_count, 149)):
            p = f"src/mod_{idx:03d}.ts"
            diff_chunks.append(
                f"diff --git a/{p} b/{p}\n--- /dev/null\n+++ b/{p}\n+export const x{idx} = {idx};\n"
            )
        if diff_file_count >= 150:
            diff_chunks.append(
                "diff --git a/tests/test_billing.py b/tests/test_billing.py\n"
                "--- /dev/null\n"
                "+++ b/tests/test_billing.py\n"
                "+def test_billing():\n"
                "+    assert True\n"
            )
        pr_meta = {
            "number": 150,
            "title": "Refactor 150 modules with test",
            "body": "Refactors 149 modules and adds a regression test.",
            "author": {"login": "dev1"},
            "baseRefName": "main",
            "headRefName": "feat/150-files",
            "headRefOid": "150150150abc",
            "additions": 151,
            "deletions": 0,
            "changedFiles": 150,
            "commits": [{"messageHeadline": "refactor: 150 files"}],
            "files": first_100,
            "comments": [],
            "reviews": [],
            "statusCheckRollup": [],
        }
        return pr_meta, all_150_api, "".join(diff_chunks)

    def test_github_150_files_paginates_files_api_and_finds_test_b2(self):
        """B2: when changedFiles (150) > gh pr view files (100), paginate /files API."""
        pr_meta, all_150_api, raw_diff = self._make_150_file_fixture(150)

        def fake_run(cmd, *args, **kwargs):
            if cmd[:3] == ["gh", "pr", "view"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(pr_meta), stderr="")
            if cmd[:3] == ["gh", "pr", "diff"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=raw_diff, stderr="")
            if cmd[:2] == ["gh", "api"] and "pulls/150/files" in " ".join(cmd):
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(all_150_api), stderr="")
            return subprocess.CompletedProcess(cmd, 128, stdout="", stderr="not a git repo")

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(self.mod.subprocess, "run", side_effect=fake_run):
                res = self.mod.run_triage(
                    "https://github.com/acme/web/pull/150",
                    output_dir=Path(tmp) / "out",
                    local_repo=Path(tmp),
                )
            triage_data = json.loads(Path(res["triage_json"]).read_text(encoding="utf-8"))
            self.assertEqual(sum(triage_data["counts"].values()), 150)
            self.assertEqual(triage_data["counts"]["tests"], 1)
            self.assertNotIn("no_tests_changed", triage_data["signals"])
            self.assertNotIn("diff_incomplete", triage_data["signals"])

    def test_github_150_files_reconstructs_from_diff_when_files_api_fails_b2(self):
        """B2: if paginated /files API fails, reconstruct the 150-file list from the diff."""
        pr_meta, _, raw_diff = self._make_150_file_fixture(150)

        def fake_run(cmd, *args, **kwargs):
            if cmd[:3] == ["gh", "pr", "view"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(pr_meta), stderr="")
            if cmd[:3] == ["gh", "pr", "diff"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=raw_diff, stderr="")
            if cmd[:2] == ["gh", "api"]:
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="HTTP 500: api error")
            return subprocess.CompletedProcess(cmd, 128, stdout="", stderr="not a git repo")

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(self.mod.subprocess, "run", side_effect=fake_run):
                res = self.mod.run_triage(
                    "https://github.com/acme/web/pull/150",
                    output_dir=Path(tmp) / "out",
                    local_repo=Path(tmp),
                )
            triage_data = json.loads(Path(res["triage_json"]).read_text(encoding="utf-8"))
            self.assertEqual(sum(triage_data["counts"].values()), 150)
            self.assertEqual(triage_data["counts"]["tests"], 1)
            self.assertNotIn("no_tests_changed", triage_data["signals"])
            self.assertNotIn("diff_incomplete", triage_data["signals"])

    def test_github_150_files_marks_diff_incomplete_if_still_missing_files_b2(self):
        """B2: if files are still missing after API failure and diff reconstruction, flag diff_incomplete."""
        pr_meta, _, partial_diff = self._make_150_file_fixture(120)

        def fake_run(cmd, *args, **kwargs):
            if cmd[:3] == ["gh", "pr", "view"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(pr_meta), stderr="")
            if cmd[:3] == ["gh", "pr", "diff"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=partial_diff, stderr="")
            if cmd[:2] == ["gh", "api"]:
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="HTTP 500: api error")
            return subprocess.CompletedProcess(cmd, 128, stdout="", stderr="not a git repo")

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(self.mod.subprocess, "run", side_effect=fake_run):
                res = self.mod.run_triage(
                    "https://github.com/acme/web/pull/150",
                    output_dir=Path(tmp) / "out",
                    local_repo=Path(tmp),
                )
            triage_data = json.loads(Path(res["triage_json"]).read_text(encoding="utf-8"))
            self.assertEqual(sum(triage_data["counts"].values()), 120)
            self.assertTrue(triage_data["diff_fallback"]["incomplete"])
            self.assertIn("diff_incomplete", triage_data["signals"])

    def test_fork_detection_github_and_gitlab_b3(self):
        """B3: detect forks via isCrossRepository (GitHub) and source/target project IDs (GitLab)."""
        self.assertIn("isCrossRepository", self.mod.GH_VIEW_FIELDS.split(","))

        # GitHub fork PR
        gh_fork_meta = {
            "number": 77,
            "title": "Community fork PR",
            "body": "Contributes a helper from an external fork.",
            "author": {"login": "external-dev"},
            "baseRefName": "main",
            "headRefName": "feat/fork-change",
            "headRefOid": "fork1234",
            "isCrossRepository": True,
            "additions": 1,
            "deletions": 0,
            "changedFiles": 1,
            "commits": [],
            "files": [{"path": "src/util.py", "additions": 1, "deletions": 0}],
            "comments": [],
            "reviews": [],
            "statusCheckRollup": [],
        }
        gh_diff = "diff --git a/src/util.py b/src/util.py\n--- /dev/null\n+++ b/src/util.py\n+x = 1\n"

        # GitLab fork MR vs same-project MR
        gl_fork_meta = {
            "iid": 88,
            "title": "Fork MR",
            "description": "MR opened from a fork project.",
            "author": {"username": "contrib"},
            "target_branch": "main",
            "source_branch": "feat/fork",
            "source_project_id": 999,
            "target_project_id": 100,
        }
        gl_same_meta = {
            "iid": 89,
            "title": "Internal MR",
            "description": "MR opened from the same project.",
            "author": {"username": "internal"},
            "target_branch": "main",
            "source_branch": "feat/internal",
            "source_project_id": 100,
            "target_project_id": 100,
        }
        gl_diffs = [
            {
                "old_path": "src/app.py",
                "new_path": "src/app.py",
                "new_file": False,
                "renamed_file": False,
                "deleted_file": False,
                "diff": "@@ -1 +1,2 @@\n a = 1\n+b = 2\n",
            }
        ]

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            # GitHub fork (mocked gh)
            with mock.patch.object(self.mod.subprocess, "run") as m_run:
                m_run.side_effect = [
                    subprocess.CompletedProcess(["gh"], 0, stdout=json.dumps(gh_fork_meta), stderr=""),
                    subprocess.CompletedProcess(["gh"], 0, stdout=gh_diff, stderr=""),
                    subprocess.CompletedProcess(["git"], 128, stdout="", stderr="not a git repo"),
                ]
                res_gh = self.mod.run_triage(
                    "https://github.com/acme/web/pull/77",
                    output_dir=tmp_path / "gh-fork",
                    local_repo=tmp_path,
                )
            gh_data = json.loads(Path(res_gh["triage_json"]).read_text(encoding="utf-8"))
            self.assertIs(gh_data["pr"]["is_fork"], True)
            self.assertIn("from_fork", gh_data["signals"])

            # GitLab fork (mocked glab)
            with mock.patch.object(self.mod.subprocess, "run") as m_run:
                m_run.side_effect = [
                    subprocess.CompletedProcess(["glab"], 0, stdout=json.dumps(gl_fork_meta), stderr=""),
                    subprocess.CompletedProcess(["glab"], 0, stdout=json.dumps(gl_diffs), stderr=""),
                    subprocess.CompletedProcess(["glab"], 0, stdout="[]", stderr=""),
                    subprocess.CompletedProcess(["glab"], 0, stdout="[]", stderr=""),
                    subprocess.CompletedProcess(["git"], 128, stdout="", stderr="not a git repo"),
                ]
                res_gl_fork = self.mod.run_triage(
                    "https://gitlab.com/acme/web/-/merge_requests/88",
                    output_dir=tmp_path / "gl-fork",
                    local_repo=tmp_path,
                )
            gl_fork_data = json.loads(Path(res_gl_fork["triage_json"]).read_text(encoding="utf-8"))
            self.assertIs(gl_fork_data["pr"]["is_fork"], True)
            self.assertIn("from_fork", gl_fork_data["signals"])

            # GitLab same-project (mocked glab)
            with mock.patch.object(self.mod.subprocess, "run") as m_run:
                m_run.side_effect = [
                    subprocess.CompletedProcess(["glab"], 0, stdout=json.dumps(gl_same_meta), stderr=""),
                    subprocess.CompletedProcess(["glab"], 0, stdout=json.dumps(gl_diffs), stderr=""),
                    subprocess.CompletedProcess(["glab"], 0, stdout="[]", stderr=""),
                    subprocess.CompletedProcess(["glab"], 0, stdout="[]", stderr=""),
                    subprocess.CompletedProcess(["git"], 128, stdout="", stderr="not a git repo"),
                ]
                res_gl_same = self.mod.run_triage(
                    "https://gitlab.com/acme/web/-/merge_requests/89",
                    output_dir=tmp_path / "gl-same",
                    local_repo=tmp_path,
                )
            gl_same_data = json.loads(Path(res_gl_same["triage_json"]).read_text(encoding="utf-8"))
            self.assertIs(gl_same_data["pr"]["is_fork"], False)
            self.assertNotIn("from_fork", gl_same_data["signals"])

        skill_md = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("from_fork", skill_md)


if __name__ == "__main__":
    unittest.main()
