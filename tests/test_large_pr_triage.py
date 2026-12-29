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
            "additions": 21000,
            "deletions": 500,
            "changedFiles": 310,
            "commits": [{"messageHeadline": "feat: huge"}],
            "files": [{"path": "src/app.ts", "additions": 20, "deletions": 5}],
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


if __name__ == "__main__":
    unittest.main()
