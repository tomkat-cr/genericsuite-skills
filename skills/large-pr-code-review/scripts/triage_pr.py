#!/usr/bin/env python3
"""Pre-process and triage a GitHub Pull Request or GitLab Merge Request for large-pr-code-review.

Fetches PR/MR metadata and unified diff via `gh` (GitHub) or `glab` (GitLab),
filters generated/lockfile noise, buckets changed files by review priority
(`critical`, `core`, `tests`, `docs`, `noise`), detects risk signals and local
git repository availability, and writes compact triage artifacts strictly
OUTSIDE the skill directory.

Python 3.8+ standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import quote

SKILL_ROOT = Path(__file__).resolve().parent.parent

PR_URL_RE = re.compile(
    r"^https?://github\.com/(?P<owner>[^/\s]+)/(?P<repo>[^/\s]+)/pull/(?P<number>\d+)(?:/.*|\?.*|#.*)?$"
)

GITLAB_MR_URL_RE = re.compile(
    r"^https?://(?P<host>[^/\s]+)/(?P<project_path>.+?)/-/merge_requests/(?P<number>\d+)(?:/.*|\?.*|#.*)?$"
)

GH_VIEW_FIELDS = ",".join(
    [
        "number",
        "title",
        "body",
        "author",
        "baseRefName",
        "headRefName",
        "headRefOid",
        "isCrossRepository",
        "commits",
        "files",
        "comments",
        "reviews",
        "statusCheckRollup",
        "additions",
        "deletions",
        "changedFiles",
    ]
)

NOISE_FILENAMES = {
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "poetry.lock",
    "uv.lock",
    "cargo.lock",
    "gemfile.lock",
    "composer.lock",
    "go.sum",
    "pipfile.lock",
    "podfile.lock",
    "pubspec.lock",
}

NOISE_SUFFIXES = (
    ".min.js",
    ".min.css",
    ".map",
    ".snap",
    ".pb.go",
    "_pb2.py",
    "_pb2_grpc.py",
    ".g.dart",
    ".freezed.dart",
    ".gr.dart",
    ".mocks.dart",
    ".gen.dart",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".ico",
    ".svg",
    ".pdf",
    ".woff",
    ".woff2",
    ".ttf",
    ".eot",
    ".mp4",
    ".zip",
    ".tar.gz",
)

ALWAYS_NOISE_DIR_PARTS = {
    "node_modules",
    ".next",
    ".nuxt",
    ".svelte-kit",
    "__snapshots__",
    "__pycache__",
    ".pytest_cache",
}

GENERATED_OUTPUT_DIR_PARTS = {
    "dist",
    "coverage",
}

GENERATED_BUILD_SUBDIRS = {
    "static",
    "chunks",
    "assets",
}

COMPILED_BUILD_SUFFIXES = (
    ".map",
    ".d.ts",
    ".lcov",
    ".info",
    ".pyc",
    ".pyo",
    ".class",
    ".o",
    ".so",
    ".dylib",
    ".dll",
    ".wasm",
    ".tsbuildinfo",
)

HASHED_ASSET_RE = re.compile(
    r"[.-][0-9a-f]{8,}\.(?:js|mjs|cjs|css|html|json)$",
    re.IGNORECASE,
)

BUILD_ARTIFACT_SUFFIXES = (
    ".js",
    ".mjs",
    ".cjs",
    ".css",
    ".map",
    ".d.ts",
    ".html",
    ".xml",
    ".json",
    ".lcov",
    ".info",
    ".pyc",
    ".pyo",
    ".class",
    ".o",
    ".so",
    ".dylib",
    ".dll",
    ".wasm",
    ".tsbuildinfo",
)

DEP_MANIFEST_NAMES = {
    "package.json",
    "pyproject.toml",
    "setup.py",
    "setup.cfg",
    "cargo.toml",
    "go.mod",
    "gemfile",
    "composer.json",
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
    "pubspec.yaml",
}

CRITICAL_FILENAMES = {
    "dockerfile",
    "docker-compose.yml",
    "docker-compose.yaml",
    ".gitlab-ci.yml",
    ".gitlab-ci.yaml",
    "jenkinsfile",
    "serverless.yml",
    "serverless.yaml",
    "serverless.ts",
    "serverless.js",
    "firestore.rules",
    "storage.rules",
    "database.rules.json",
    "firebase.json",
    "fly.toml",
    "render.yaml",
    "vercel.json",
    "netlify.toml",
    "procfile",
    "claude.md",
    "agents.md",
    "gemini.md",
    ".cursorrules",
    "copilot-instructions.md",
}

CRITICAL_FILENAME_PREFIXES = (
    "dockerfile.",
    "docker-compose.",
    "jenkinsfile.",
    ".env",
)

CRITICAL_SUFFIXES = (
    ".sql",
    ".tf",
    ".tfvars",
    ".hcl",
    ".rules",
)

CRITICAL_DIR_MARKERS = (
    "migrations/",
    "/migrations/",
    "alembic/",
    "/alembic/",
    "prisma/",
    "/prisma/",
    ".github/workflows/",
    ".gitlab/",
    "/.gitlab/",
    "terraform/",
    "/terraform/",
    "infra/",
    "/infra/",
    "infrastructure/",
    "/infrastructure/",
    "k8s/",
    "/k8s/",
    "helm/",
    "/helm/",
    "deploy/",
    "/deploy/",
)

AUTH_SECURITY_TOKENS = {
    "auth",
    "authn",
    "authz",
    "authentication",
    "authorization",
    "oauth",
    "oauth2",
    "oidc",
    "jwt",
    "session",
    "sessions",
    "security",
    "permission",
    "permissions",
    "rbac",
    "acl",
    "guard",
    "guards",
    "middleware",
    "middlewares",
    "cors",
    "csrf",
    "crypto",
    "login",
    "signin",
    "signup",
    "password",
    "passwords",
    "secret",
    "secrets",
    "credential",
    "credentials",
}

PAYMENT_BILLING_TOKENS = {
    "payment",
    "payments",
    "billing",
    "invoice",
    "invoices",
    "stripe",
    "paypal",
    "payout",
    "payouts",
    "refund",
    "refunds",
    "charge",
    "charges",
}

SCHEMA_STEMS = {
    "schema",
    "schemas",
}

DIFF_CRITICAL_RE = re.compile(
    r"\b("
    r"(?:CREATE|ALTER|DROP)\s+(?:TABLE|COLUMN|INDEX|DATABASE|SCHEMA|POLICY|ROLE)"
    r"|jwt\.(?:verify|decode|sign)"
    r"|verify_signature"
    r"|bcrypt|argon2|scrypt|pbkdf2"
    r"|hmac\.new"
    r"|Access-Control-Allow-Origin"
    r"|dangerouslySetInnerHTML"
    r"|stripe\.(?:charges|paymentIntents|checkout|subscriptions|refunds)"
    r"|PaymentIntent"
    r")\b",
    re.IGNORECASE,
)

DIFF_TOO_LARGE_RE = re.compile(
    r"(406|too_large|too large|exceeded|maximum number of files|not acceptable)",
    re.IGNORECASE,
)

TEST_PATH_RE = re.compile(
    r"(^|/)(tests?|specs?|__tests__|__mocks__|fixtures?)(/|$)|(\.|_)(test|spec)\.[^/]+$|(^|/)test_[^/]+\.py$",
    re.IGNORECASE,
)

MIGRATION_PATH_RE = re.compile(
    r"(^|/)(migrations?|alembic|prisma)(/|$)|\.sql$|(^|/)schemas?\.[^/]+$",
    re.IGNORECASE,
)


def _tokenize_path(path: str) -> list[str]:
    """Split a path into lowercase word tokens, preserving camelCase and PascalCase boundaries."""
    normalized = path.replace("\\", "/")
    tokens: list[str] = []
    for raw_part in re.split(r"[/._-]+", normalized):
        if not raw_part:
            continue
        split_camel = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", raw_part)
        split_camel = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", split_camel)
        for tok in split_camel.split("_"):
            if tok:
                tokens.append(tok.lower())
    return tokens


def _has_auth_security_token(path: str) -> bool:
    return any(tok in AUTH_SECURITY_TOKENS for tok in _tokenize_path(path))


def _has_payment_billing_token(path: str) -> bool:
    return any(tok in PAYMENT_BILLING_TOKENS for tok in _tokenize_path(path))


def _chunk_has_critical_diff_content(chunk_lines: list[str]) -> bool:
    """Return True if added/removed diff lines contain high-risk schema, auth, or payment patterns."""
    for line in chunk_lines:
        if (line.startswith("+") and not line.startswith("+++ ")) or (
            line.startswith("-") and not line.startswith("--- ")
        ):
            if DIFF_CRITICAL_RE.search(line[1:]):
                return True
    return False


def parse_review_url(url: str) -> dict[str, Any]:
    """Parse a GitHub PR URL or GitLab MR URL into normalized platform metadata."""
    cleaned = url.strip()
    gh_match = PR_URL_RE.match(cleaned)
    if gh_match:
        owner = gh_match.group("owner")
        repo = gh_match.group("repo")
        number = int(gh_match.group("number"))
        project_path = f"{owner}/{repo}"
        return {
            "platform": "github",
            "host": "github.com",
            "project_path": project_path,
            "owner": owner,
            "repo": repo,
            "number": number,
            "canonical_url": f"https://github.com/{project_path}/pull/{number}",
        }

    gl_match = GITLAB_MR_URL_RE.match(cleaned)
    if gl_match:
        host = gl_match.group("host").lower()
        project_path = gl_match.group("project_path").strip("/")
        if "/" not in project_path:
            raise ValueError(
                f"Unsupported MR URL: {url!r}. GitLab project path must include group/repo."
            )
        owner, repo = project_path.rsplit("/", 1)
        number = int(gl_match.group("number"))
        return {
            "platform": "gitlab",
            "host": host,
            "project_path": project_path,
            "owner": owner,
            "repo": repo,
            "number": number,
            "canonical_url": f"https://{host}/{project_path}/-/merge_requests/{number}",
        }

    raise ValueError(
        f"Unsupported PR/MR URL: {url!r}. Expected a GitHub pull request URL "
        "(https://github.com/<owner>/<repo>/pull/<number>) or a GitLab merge request URL "
        "(https://<host>/<group>/<repo>/-/merge_requests/<iid>)."
    )


def parse_pr_url(url: str) -> tuple[str, str, int]:
    """Parse a GitHub PR URL into (owner, repo, pr_number)."""
    parsed = parse_review_url(url)
    if parsed["platform"] != "github":
        raise ValueError(
            f"Unsupported PR URL: {url!r}. Expected a GitHub pull request URL like "
            "https://github.com/<owner>/<repo>/pull/<number>."
        )
    return parsed["owner"], parsed["repo"], parsed["number"]


def validate_output_dir(output_dir: Path, skill_root: Path = SKILL_ROOT) -> Path:
    """Resolve output_dir and reject any path equal to or inside skill_root."""
    resolved_root = skill_root.resolve()
    resolved_out = output_dir.expanduser().resolve()
    if resolved_out == resolved_root or resolved_root in resolved_out.parents:
        raise ValueError(
            f"Refusing to write inside the skill directory ({resolved_root}). "
            f"Choose an output directory outside the skill folder (got: {output_dir})."
        )
    return resolved_out


def classify_file(path: str) -> str:
    """Classify a repo-relative file path into noise, tests, critical, docs, or core."""
    normalized = re.sub(r"^\./+", "", path.replace("\\", "/"))
    lower = normalized.lower()
    parts = [p for p in lower.split("/") if p]
    name = parts[-1] if parts else lower
    dir_parts = parts[:-1]
    stem = Path(name).stem

    if name in NOISE_FILENAMES or any(p in ALWAYS_NOISE_DIR_PARTS for p in parts):
        return "noise"
    if parts and parts[0] == "vendor":
        return "noise"
    if any(lower.endswith(suffix) for suffix in NOISE_SUFFIXES):
        return "noise"
    if any(p in GENERATED_OUTPUT_DIR_PARTS for p in dir_parts) and any(
        lower.endswith(suffix) for suffix in BUILD_ARTIFACT_SUFFIXES
    ):
        return "noise"
    if "build" in dir_parts:
        build_idx = dir_parts.index("build")
        sub_dirs_after_build = dir_parts[build_idx + 1 :]
        if any(lower.endswith(suffix) for suffix in COMPILED_BUILD_SUFFIXES):
            return "noise"
        if HASHED_ASSET_RE.search(name):
            return "noise"
        if any(sd in GENERATED_BUILD_SUBDIRS for sd in sub_dirs_after_build) and any(
            lower.endswith(suffix) for suffix in BUILD_ARTIFACT_SUFFIXES
        ):
            return "noise"

    if TEST_PATH_RE.search(normalized):
        return "tests"

    if (
        name in DEP_MANIFEST_NAMES
        or (name.startswith("requirements") and name.endswith(".txt"))
        or name in CRITICAL_FILENAMES
        or any(name.startswith(prefix) for prefix in CRITICAL_FILENAME_PREFIXES)
        or any(lower.endswith(suffix) for suffix in CRITICAL_SUFFIXES)
        or stem in SCHEMA_STEMS
        or any(marker in lower for marker in CRITICAL_DIR_MARKERS)
        or _has_auth_security_token(normalized)
        or _has_payment_billing_token(normalized)
    ):
        return "critical"

    if lower.endswith((".md", ".mdx", ".rst", ".txt")) or lower.startswith("docs/"):
        return "docs"

    return "core"


def _extract_diff_path(header_line: str, chunk_lines: list[str]) -> str:
    """Extract target file path from a `diff --git` header and its chunk."""
    # Prefer +++ b/<path> unless deleted (/dev/null), then fall back to --- a/<path> or header.
    plus_path = None
    minus_path = None
    for line in chunk_lines[1:12]:
        if line.startswith("rename to "):
            return line[len("rename to ") :].strip().strip('"')
        if line.startswith("+++ "):
            raw = line[4:].strip().strip('"')
            if raw != "/dev/null":
                plus_path = raw[2:] if raw.startswith("b/") else raw
        elif line.startswith("--- "):
            raw = line[4:].strip().strip('"')
            if raw != "/dev/null":
                minus_path = raw[2:] if raw.startswith("a/") else raw

    if plus_path:
        return plus_path
    if minus_path:
        return minus_path

    # Fallback: parse `diff --git a/... b/...` (handles quoted paths with spaces)
    quoted = re.findall(r'"([^"]+)"', header_line)
    if len(quoted) >= 2:
        raw = quoted[-1]
        return raw[2:] if raw.startswith("b/") else raw
    tokens = header_line.split()
    if len(tokens) >= 4:
        raw = tokens[-1]
        return raw[2:] if raw.startswith("b/") else raw
    return "unknown"


def split_and_cap_diff(
    raw_diff: str,
    max_lines_per_file: int = 400,
    platform: str = "github",
    promoted_paths: set[str] | None = None,
) -> dict[str, str]:
    """Split a unified diff into critical/core/tests/docs buckets, skipping noise and capping huge files."""
    bucket_chunks: dict[str, list[str]] = {"critical": [], "core": [], "tests": [], "docs": []}
    if not raw_diff.strip():
        return {k: "" for k in bucket_chunks}

    inspect_cmd = "glab mr diff" if platform == "gitlab" else "gh pr diff"
    chunks: list[list[str]] = []
    current: list[str] = []
    for line in raw_diff.splitlines():
        if line.startswith("diff --git "):
            if current:
                chunks.append(current)
            current = [line]
        else:
            current.append(line)
    if current:
        chunks.append(current)

    for chunk in chunks:
        if not chunk or not chunk[0].startswith("diff --git "):
            continue
        file_path = _extract_diff_path(chunk[0], chunk)
        bucket = classify_file(file_path)
        if bucket == "core" and _chunk_has_critical_diff_content(chunk):
            bucket = "critical"
            if promoted_paths is not None:
                promoted_paths.add(file_path)
        if bucket not in bucket_chunks:
            continue
        if len(chunk) > max_lines_per_file:
            kept = chunk[:max_lines_per_file]
            kept.append(
                f"# [TRUNCATED: showing first {max_lines_per_file} of {len(chunk)} lines "
                f"for {file_path} — inspect full file via `{inspect_cmd}` or local repo]"
            )
            bucket_chunks[bucket].append("\n".join(kept))
        else:
            bucket_chunks[bucket].append("\n".join(chunk))

    return {k: ("\n\n".join(v) + "\n" if v else "") for k, v in bucket_chunks.items()}


def detect_signals(
    pr_meta: dict[str, Any],
    bucketed_files: dict[str, list[dict[str, Any]]],
    local_info: dict[str, Any] | None = None,
    diff_fallback: dict[str, Any] | None = None,
) -> list[str]:
    """Derive deterministic review/risk signals from PR metadata, file buckets, and local state."""
    signals: list[str] = []
    critical_paths = [f.get("path", "") for f in bucketed_files.get("critical", [])]

    if any(MIGRATION_PATH_RE.search(p) for p in critical_paths):
        signals.append("migrations_present")

    if any(
        Path(p).name.lower() in DEP_MANIFEST_NAMES
        or (Path(p).name.lower().startswith("requirements") and p.lower().endswith(".txt"))
        for p in critical_paths
    ):
        signals.append("dependencies_changed")

    if any(_has_auth_security_token(p) for p in critical_paths):
        signals.append("auth_or_security_touched")

    body = (pr_meta.get("body") or "").strip()
    if len(body) < 20:
        signals.append("empty_pr_description")

    checks = pr_meta.get("statusCheckRollup") or []
    if any(
        (c.get("conclusion") or "").upper() in {"FAILURE", "TIMED_OUT", "ERROR", "ACTION_REQUIRED"}
        or (c.get("state") or "").upper() in {"FAILURE", "ERROR"}
        for c in checks
        if isinstance(c, dict)
    ):
        signals.append("failing_ci_checks")

    if any(
        (c.get("conclusion") or "").upper() in {"CANCELLED", "CANCELED", "STALE", "STARTUP_FAILURE"}
        or (c.get("status") or "").upper()
        in {"IN_PROGRESS", "QUEUED", "PENDING", "WAITING", "REQUESTED", "RUNNING", "CREATED", "MANUAL", "CANCELED", "CANCELLED"}
        or (c.get("state") or "").upper() in {"PENDING", "EXPECTED"}
        for c in checks
        if isinstance(c, dict)
    ):
        signals.append("ci_incomplete")

    test_files = bucketed_files.get("tests") or []
    if not test_files:
        signals.append("no_tests_changed")
    elif any(
        f.get("status") == "removed"
        or bool(f.get("deleted_file"))
        or (f.get("additions", 0) == 0 and f.get("deletions", 0) > 0)
        for f in test_files
    ):
        signals.append("tests_deleted")

    if local_info and local_info.get("matched"):
        commit_match = local_info.get("commit_matches_pr")
        branch_match = local_info.get("branch_matches_pr")
        if commit_match is False or (commit_match is None and branch_match is False):
            signals.append("local_checkout_mismatch")

    if diff_fallback and (diff_fallback.get("incomplete") or diff_fallback.get("omitted_files")):
        signals.append("diff_incomplete")

    if bool(pr_meta.get("isCrossRepository") or pr_meta.get("is_fork")):
        signals.append("from_fork")

    return signals


def _strip_port(host: str) -> str:
    """Return bare hostname without optional :port suffix."""
    host_l = host.lower()
    if ":" in host_l and not host_l.endswith("]"):
        return host_l.rsplit(":", 1)[0]
    return host_l


def _remote_matches(
    remote_output: str,
    owner: str,
    repo: str,
    host: str = "github.com",
    project_path: str | None = None,
) -> bool:
    target = (project_path or f"{owner}/{repo}").strip("/").lower()
    bare_host = _strip_port(host)
    ssh_port_re = re.compile(rf"^ssh://[^@]+@{re.escape(bare_host)}(?::\d+)?/{re.escape(target)}$")
    http_re = re.compile(rf"^https?://(?:[^@/]+@)?{re.escape(bare_host)}(?::\d+)?/{re.escape(target)}$")
    scp_re = re.compile(rf"^(?:[^@]+@)?{re.escape(bare_host)}:{re.escape(target)}$")
    for line in remote_output.splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        url = re.sub(r"\.git$", "", parts[1].strip().lower())
        if http_re.match(url) or scp_re.match(url) or ssh_port_re.match(url):
            return True
    return False


def detect_local_repo(
    owner: str,
    repo: str,
    search_path: Path,
    host: str = "github.com",
    project_path: str | None = None,
    head_ref_name: str | None = None,
    head_ref_oid: str | None = None,
) -> dict[str, Any]:
    """Check whether search_path is a local git clone matching <host>/<project_path> and compare HEAD."""
    result: dict[str, Any] = {
        "matched": False,
        "path": str(search_path.resolve()),
        "current_branch": None,
        "head_commit": None,
        "pr_head_ref": head_ref_name or None,
        "pr_head_commit": head_ref_oid or None,
        "branch_matches_pr": None,
        "commit_matches_pr": None,
        "clean_working_tree": None,
    }
    try:
        remotes = subprocess.run(
            ["git", "-C", str(search_path), "remote", "-v"],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        return result

    if remotes.returncode != 0 or not _remote_matches(
        remotes.stdout, owner, repo, host=host, project_path=project_path
    ):
        return result

    branch_proc = subprocess.run(
        ["git", "-C", str(search_path), "rev-parse", "--abbrev-ref", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    commit_proc = subprocess.run(
        ["git", "-C", str(search_path), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    status_proc = subprocess.run(
        ["git", "-C", str(search_path), "status", "--porcelain"],
        capture_output=True,
        text=True,
        check=False,
    )
    current_branch = branch_proc.stdout.strip() if branch_proc.returncode == 0 else None
    head_commit = commit_proc.stdout.strip() if commit_proc.returncode == 0 else None

    result["matched"] = True
    result["current_branch"] = current_branch
    result["head_commit"] = head_commit
    if current_branch and head_ref_name:
        result["branch_matches_pr"] = current_branch == head_ref_name
    if head_commit and head_ref_oid:
        result["commit_matches_pr"] = head_commit.lower() == head_ref_oid.lower()
    result["clean_working_tree"] = (
        status_proc.stdout.strip() == "" if status_proc.returncode == 0 else None
    )
    return result


def _run_gh(args: list[str]) -> str:
    try:
        proc = subprocess.run(
            ["gh", *args],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(
            "GitHub CLI (`gh`) is not installed or not on PATH. "
            "Install `gh` and authenticate with `gh auth login`."
        ) from exc

    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"`gh {' '.join(args[:2])}` failed: {err}")
    return proc.stdout


def _parse_json_stream(raw: str) -> list[Any]:
    """Decode a single JSON array or concatenated `--paginate` JSON arrays into one list."""
    text = raw.strip()
    if not text:
        return []
    decoder = json.JSONDecoder()
    idx = 0
    items: list[Any] = []
    length = len(text)
    while idx < length:
        while idx < length and text[idx].isspace():
            idx += 1
        if idx >= length:
            break
        obj, end = decoder.raw_decode(text, idx)
        if isinstance(obj, list):
            items.extend(obj)
        else:
            items.append(obj)
        idx = end
    return items


def _run_glab(args: list[str], host: str = "gitlab.com") -> str:
    has_port = _strip_port(host) != host.lower()
    if has_port:
        auth_hint = f"`GITLAB_HOST={host} glab auth login`"
        run_env: dict[str, str] | None = {**os.environ, "GITLAB_HOST": host}
    else:
        auth_hint = (
            f"`glab auth login --hostname {host}`" if host != "gitlab.com" else "`glab auth login`"
        )
        run_env = None
    try:
        proc = subprocess.run(
            ["glab", *args],
            capture_output=True,
            text=True,
            check=False,
            env=run_env,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(
            "GitLab CLI (`glab`) is not installed or not on PATH. "
            f"Install `glab` and authenticate with {auth_hint}."
        ) from exc

    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(
            f"`glab {' '.join(args[:2])}` failed: {err} "
            f"(ensure you are authenticated with {auth_hint})"
        )
    return proc.stdout


def _build_gitlab_unified_diff(
    diff_entries: list[dict[str, Any]],
) -> tuple[str, list[dict[str, Any]], int, int]:
    """Reconstruct standard unified diff text and per-file line counts from GitLab `/diffs`."""
    chunks: list[str] = []
    files: list[dict[str, Any]] = []
    total_add = 0
    total_del = 0

    for entry in diff_entries:
        old_path = entry.get("old_path") or entry.get("new_path") or "unknown"
        new_path = entry.get("new_path") or old_path
        new_file = bool(entry.get("new_file"))
        deleted_file = bool(entry.get("deleted_file"))
        renamed_file = bool(entry.get("renamed_file"))
        body = (entry.get("diff") or "").rstrip("\n")

        add_count = 0
        del_count = 0
        for line in body.splitlines():
            if line.startswith("+") and not line.startswith("+++ "):
                add_count += 1
            elif line.startswith("-") and not line.startswith("--- "):
                del_count += 1

        total_add += add_count
        total_del += del_count
        files.append(
            {
                "path": old_path if deleted_file else new_path,
                "additions": add_count,
                "deletions": del_count,
            }
        )

        header = [f"diff --git a/{old_path} b/{new_path}"]
        if renamed_file and old_path != new_path:
            header.append(f"rename from {old_path}")
            header.append(f"rename to {new_path}")
        header.append("--- /dev/null" if new_file else f"--- a/{old_path}")
        header.append("+++ /dev/null" if deleted_file else f"+++ b/{new_path}")
        if body:
            header.append(body)
        elif entry.get("too_large") or entry.get("collapsed"):
            header.append(
                f"# [GITLAB DIFF OMITTED: too_large={bool(entry.get('too_large'))}, "
                f"collapsed={bool(entry.get('collapsed'))} — inspect via `glab mr diff` or local repo]"
            )
        else:
            header.append(
                "# [EMPTY OR BINARY DIFF: no text patch returned by GitLab — "
                "inspect via `glab mr diff` or local repo]"
            )
        chunks.append("\n".join(header))

    unified = ("\n\n".join(chunks) + "\n") if chunks else ""
    return unified, files, total_add, total_del


def _build_github_api_unified_diff(
    api_files: list[dict[str, Any]],
) -> tuple[str, list[dict[str, Any]], list[str]]:
    """Reconstruct unified diff text, normalized file entries, and omitted paths from GitHub `/files`."""
    chunks: list[str] = []
    files: list[dict[str, Any]] = []
    omitted_files: list[str] = []

    for entry in api_files:
        if not isinstance(entry, dict):
            continue
        new_path = entry.get("filename") or "unknown"
        old_path = entry.get("previous_filename") or new_path
        status = (entry.get("status") or "modified").lower()
        additions = int(entry.get("additions") or 0)
        deletions = int(entry.get("deletions") or 0)
        patch = (entry.get("patch") or "").rstrip("\n")

        files.append(
            {
                "path": new_path,
                "additions": additions,
                "deletions": deletions,
                "status": status,
            }
        )

        header = [f"diff --git a/{old_path} b/{new_path}"]
        if status == "renamed" and old_path != new_path:
            header.append(f"rename from {old_path}")
            header.append(f"rename to {new_path}")
        header.append("--- /dev/null" if status == "added" else f"--- a/{old_path}")
        header.append("+++ /dev/null" if status == "removed" else f"+++ b/{new_path}")
        if patch:
            header.append(patch)
        else:
            if classify_file(new_path) != "noise":
                omitted_files.append(new_path)
            header.append(
                f"# [GITHUB DIFF OMITTED: patch not returned by paginated API for {new_path} "
                "— inspect via local `git diff` or GitHub web UI]"
            )
        chunks.append("\n".join(header))

    unified = ("\n\n".join(chunks) + "\n") if chunks else ""
    return unified, files, omitted_files


def _parse_files_from_unified_diff(raw_diff: str) -> list[dict[str, Any]]:
    """Reconstruct file list with per-file additions/deletions/status from a unified diff."""
    if not raw_diff.strip():
        return []

    chunks: list[list[str]] = []
    current: list[str] = []
    for line in raw_diff.splitlines():
        if line.startswith("diff --git "):
            if current:
                chunks.append(current)
            current = [line]
        else:
            current.append(line)
    if current:
        chunks.append(current)

    files: list[dict[str, Any]] = []
    for chunk in chunks:
        if not chunk or not chunk[0].startswith("diff --git "):
            continue
        file_path = _extract_diff_path(chunk[0], chunk)
        add_count = 0
        del_count = 0
        is_added = False
        is_removed = False
        is_renamed = False
        for line in chunk[1:12]:
            if line == "--- /dev/null":
                is_added = True
            elif line == "+++ /dev/null":
                is_removed = True
            elif line.startswith("rename to "):
                is_renamed = True
        for line in chunk[1:]:
            if line.startswith("+") and not line.startswith("+++ "):
                add_count += 1
            elif line.startswith("-") and not line.startswith("--- "):
                del_count += 1

        if is_added:
            status = "added"
        elif is_removed:
            status = "removed"
        elif is_renamed:
            status = "renamed"
        else:
            status = "modified"

        files.append(
            {
                "path": file_path,
                "additions": add_count,
                "deletions": del_count,
                "status": status,
            }
        )
    return files


def _try_local_git_diff(
    search_path: Path,
    base_ref: str,
    head_ref: str,
    head_oid: str = "",
    owner: str = "",
    repo: str = "",
    host: str = "github.com",
    project_path: str | None = None,
) -> tuple[str, bool] | None:
    """Attempt to generate a unified diff from a verified matching local git checkout.

    Returns (diff_text, used_exact_commit) or None if the local directory is not a
    matching clone or no diff could be produced.
    """
    try:
        remotes = subprocess.run(
            ["git", "-C", str(search_path), "remote", "-v"],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        return None

    if remotes.returncode != 0 or not _remote_matches(
        remotes.stdout, owner, repo, host=host, project_path=project_path
    ):
        return None

    candidates: list[tuple[str, str, bool]] = []
    if base_ref and head_oid:
        candidates.append((f"origin/{base_ref}", head_oid, True))
        candidates.append((base_ref, head_oid, True))
    if base_ref and head_ref:
        candidates.append((f"origin/{base_ref}", f"origin/{head_ref}", False))
        candidates.append((base_ref, head_ref, False))

    for base_spec, head_spec, used_exact_commit in candidates:
        try:
            proc = subprocess.run(
                ["git", "-C", str(search_path), "diff", f"{base_spec}...{head_spec}"],
                capture_output=True,
                text=True,
                check=False,
            )
        except FileNotFoundError:
            return None
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout, used_exact_commit
    return None


def _fetch_github_pr(
    parsed: dict[str, Any], search_path: Path | None = None
) -> tuple[dict[str, Any], str, dict[str, Any]]:
    canonical_url = parsed["canonical_url"]
    meta_raw = _run_gh(["pr", "view", canonical_url, "--json", GH_VIEW_FIELDS])
    pr_meta = json.loads(meta_raw)
    diff_fallback: dict[str, Any] = {
        "used": False,
        "strategy": None,
        "reason": None,
        "omitted_files": [],
        "incomplete": False,
    }
    owner = parsed["owner"]
    repo = parsed["repo"]
    number = parsed["number"]
    try:
        raw_diff = _run_gh(["pr", "diff", canonical_url])
        changed_total = int(pr_meta.get("changedFiles") or 0)
        received_files = pr_meta.get("files") or []
        if changed_total > len(received_files):
            try:
                api_raw = _run_gh(
                    ["api", f"repos/{owner}/{repo}/pulls/{number}/files", "--paginate"]
                )
                api_files = _parse_json_stream(api_raw)
                _, normalized_files, _ = _build_github_api_unified_diff(api_files)
                if len(normalized_files) > len(received_files):
                    pr_meta["files"] = normalized_files
            except RuntimeError:
                diff_files = _parse_files_from_unified_diff(raw_diff)
                if len(diff_files) > len(received_files):
                    pr_meta["files"] = diff_files

            if changed_total > len(pr_meta.get("files") or []):
                diff_fallback["incomplete"] = True
                diff_fallback["reason"] = (
                    f"Incomplete file list: retrieved {len(pr_meta.get('files') or [])} "
                    f"of {changed_total} changed files"
                )
        return pr_meta, raw_diff, diff_fallback
    except RuntimeError as exc:
        err_msg = str(exc)
        if not DIFF_TOO_LARGE_RE.search(err_msg):
            raise

        try:
            api_raw = _run_gh(
                ["api", f"repos/{owner}/{repo}/pulls/{number}/files", "--paginate"]
            )
            api_files = _parse_json_stream(api_raw)
            raw_diff, normalized_files, omitted_files = _build_github_api_unified_diff(api_files)
            if len(normalized_files) >= len(pr_meta.get("files") or []):
                pr_meta["files"] = normalized_files
            changed_total = int(pr_meta.get("changedFiles") or len(normalized_files))
            diff_fallback.update(
                {
                    "used": True,
                    "strategy": "github_files_api",
                    "reason": err_msg,
                    "omitted_files": omitted_files,
                    "incomplete": bool(omitted_files) or changed_total > len(normalized_files),
                }
            )
            return pr_meta, raw_diff, diff_fallback
        except RuntimeError as api_exc:
            if search_path is not None:
                local_result = _try_local_git_diff(
                    search_path,
                    pr_meta.get("baseRefName", ""),
                    pr_meta.get("headRefName", ""),
                    pr_meta.get("headRefOid", ""),
                    owner=owner,
                    repo=repo,
                    host=parsed["host"],
                    project_path=parsed["project_path"],
                )
                if local_result is not None:
                    local_diff, used_exact_commit = local_result
                    local_files = _parse_files_from_unified_diff(local_diff)
                    if local_files:
                        pr_meta["files"] = local_files
                    changed_total = int(pr_meta.get("changedFiles") or len(local_files))
                    diff_fallback.update(
                        {
                            "used": True,
                            "strategy": "local_git_diff",
                            "reason": err_msg,
                            "omitted_files": [],
                            "incomplete": (not used_exact_commit)
                            or (changed_total > len(local_files)),
                        }
                    )
                    return pr_meta, local_diff, diff_fallback
            raise RuntimeError(
                f"{err_msg} (paginated files API fallback failed: {api_exc})"
            ) from api_exc


def _normalize_gitlab_mr(
    mr_meta: dict[str, Any],
    diff_entries: list[dict[str, Any]],
    commits: list[dict[str, Any]],
    comments: list[dict[str, Any]],
    iid: int,
) -> tuple[dict[str, Any], str, dict[str, Any]]:
    """Normalize GitLab MR metadata and `/diffs` entries into the shared triage shape."""
    raw_diff, files, total_add, total_del = _build_gitlab_unified_diff(diff_entries)
    omitted_files = [
        (e.get("new_path") or e.get("old_path") or "unknown")
        for e in diff_entries
        if isinstance(e, dict)
        and not (e.get("diff") or "").strip()
        and (e.get("too_large") or e.get("collapsed"))
        and classify_file(e.get("new_path") or e.get("old_path") or "unknown") != "noise"
    ]
    diff_fallback: dict[str, Any] = {
        "used": False,
        "strategy": None,
        "reason": "GitLab omitted large or collapsed file diffs" if omitted_files else None,
        "omitted_files": omitted_files,
        "incomplete": bool(omitted_files),
    }

    status_checks: list[dict[str, Any]] = []
    head_pipeline = mr_meta.get("head_pipeline") or mr_meta.get("pipeline")
    if isinstance(head_pipeline, dict):
        p_status = (head_pipeline.get("status") or "").lower()
        conclusion = "FAILURE" if p_status in {"failed", "canceled"} else p_status.upper()
        status_checks.append(
            {
                "name": "gitlab-pipeline",
                "status": p_status.upper(),
                "conclusion": conclusion,
                "url": head_pipeline.get("web_url", ""),
            }
        )

    diff_refs = mr_meta.get("diff_refs") or {}
    head_sha = diff_refs.get("head_sha") or mr_meta.get("sha") or ""
    source_project_id = mr_meta.get("source_project_id")
    target_project_id = mr_meta.get("target_project_id")
    is_fork = (
        source_project_id is not None
        and target_project_id is not None
        and source_project_id != target_project_id
    )
    normalized_meta = {
        "number": mr_meta.get("iid", iid),
        "title": mr_meta.get("title", ""),
        "body": mr_meta.get("description") or "",
        "author": {"login": (mr_meta.get("author") or {}).get("username", "")},
        "baseRefName": mr_meta.get("target_branch", ""),
        "headRefName": mr_meta.get("source_branch", ""),
        "headRefOid": head_sha,
        "isCrossRepository": is_fork,
        "additions": total_add,
        "deletions": total_del,
        "changedFiles": len(files),
        "commits": commits,
        "files": files,
        "comments": comments,
        "reviews": [],
        "statusCheckRollup": status_checks,
    }
    return normalized_meta, raw_diff, diff_fallback


def _fetch_gitlab_mr(parsed: dict[str, Any]) -> tuple[dict[str, Any], str, dict[str, Any]]:
    host = parsed["host"]
    has_port = _strip_port(host) != host.lower()
    api_prefix = ["api"] if has_port else ["api", "--hostname", host]
    encoded_path = quote(parsed["project_path"], safe="")
    iid = parsed["number"]
    base_ep = f"projects/{encoded_path}/merge_requests/{iid}"

    mr_raw = _run_glab([*api_prefix, base_ep], host=host)
    mr_meta = json.loads(mr_raw)

    diffs_raw = _run_glab([*api_prefix, f"{base_ep}/diffs", "--paginate"], host=host)
    diff_entries = _parse_json_stream(diffs_raw)

    commits_raw = _run_glab([*api_prefix, f"{base_ep}/commits", "--paginate"], host=host)
    raw_commits = _parse_json_stream(commits_raw)
    commits = [
        {
            "oid": c.get("id", ""),
            "messageHeadline": c.get("title", ""),
            "messageBody": c.get("message", ""),
        }
        for c in raw_commits
        if isinstance(c, dict)
    ]

    notes_raw = _run_glab([*api_prefix, f"{base_ep}/notes", "--paginate"], host=host)
    raw_notes = _parse_json_stream(notes_raw)
    comments = [
        {
            "author": {"login": (n.get("author") or {}).get("username", "")},
            "body": n.get("body", ""),
            "createdAt": n.get("created_at", ""),
        }
        for n in raw_notes
        if isinstance(n, dict) and not n.get("system")
    ]

    return _normalize_gitlab_mr(mr_meta, diff_entries, commits, comments, iid=iid)


def _load_offline_inputs(
    parsed: dict[str, Any],
    from_meta: Path,
    from_diff: Path,
) -> tuple[dict[str, Any], str, dict[str, Any]]:
    """Load PR/MR metadata and diff from local fixture files without invoking gh/glab."""
    meta_path = from_meta.expanduser().resolve()
    diff_path = from_diff.expanduser().resolve()
    if not meta_path.is_file():
        raise ValueError(f"Metadata file not found: {from_meta}")
    if not diff_path.is_file():
        raise ValueError(f"Diff file not found: {from_diff}")

    raw_meta = json.loads(meta_path.read_text(encoding="utf-8"))
    raw_diff_text = diff_path.read_text(encoding="utf-8")

    if parsed["platform"] == "gitlab":
        diff_entries = _parse_json_stream(raw_diff_text)
        return _normalize_gitlab_mr(
            raw_meta, diff_entries, commits=[], comments=[], iid=parsed["number"]
        )

    diff_fallback: dict[str, Any] = {
        "used": False,
        "strategy": None,
        "reason": None,
        "omitted_files": [],
        "incomplete": False,
    }
    return raw_meta, raw_diff_text, diff_fallback


def render_triage_summary(triage: dict[str, Any]) -> str:
    """Render a compact Markdown orientation map for the reviewing agent."""
    pr = triage["pr"]
    counts = triage["counts"]
    local = triage["local_repo"]
    signals = triage["signals"]
    buckets = triage["buckets"]

    is_gitlab = pr.get("platform") == "gitlab"
    heading_label = "MR Triage Summary" if is_gitlab else "PR Triage Summary"
    ref_prefix = "!" if is_gitlab else "#"

    diff_fallback = triage.get("diff_fallback") or {}
    if local.get("matched"):
        checkout_note = f"commit_matches_pr={local.get('commit_matches_pr')}"
        if local.get("commit_matches_pr") is False:
            checkout_note += (
                f" (WARNING: local HEAD `{local.get('head_commit')}` != PR head "
                f"`{local.get('pr_head_commit')}`)"
            )
        review_mode_line = (
            f"- **Review Mode:** Local repo matched (`{local['path']}`, branch `{local['current_branch']}`, "
            f"clean={local['clean_working_tree']}, {checkout_note})"
        )
    else:
        review_mode_line = "- **Review Mode:** Remote-only (no matching local git repo detected)"

    lines = [
        f"# {heading_label}: {ref_prefix}{pr['number']} — {pr['title']}",
        "",
        f"- **URL:** {pr['url']}",
        f"- **Branch:** `{pr['headRefName']}` -> `{pr['baseRefName']}`",
        f"- **Scope:** {pr['changedFiles']} files changed (+{pr['additions']} / -{pr['deletions']})",
        (
            f"- **Buckets:** {counts['critical']} critical, {counts['core']} core, "
            f"{counts['tests']} tests, {counts['docs']} docs, {counts['noise']} noise skipped"
        ),
        review_mode_line,
        f"- **Signals:** {', '.join(signals) if signals else 'none'}",
    ]

    if diff_fallback.get("used") or diff_fallback.get("incomplete"):
        omitted = diff_fallback.get("omitted_files") or []
        strategy = diff_fallback.get("strategy") or "platform_omission"
        lines.append(
            f"- **Diff Fallback / Completeness:** strategy=`{strategy}`, "
            f"incomplete={bool(diff_fallback.get('incomplete'))}, "
            f"omitted_files={len(omitted)}"
            + (f" ({', '.join(omitted[:10])})" if omitted else "")
        )

    lines.append("")

    for bucket_name in ("critical", "core", "tests", "docs", "noise"):
        items = buckets.get(bucket_name, [])
        lines.append(f"## {bucket_name.capitalize()} ({len(items)})")
        if not items:
            lines.append("- _(none)_")
        else:
            for item in items[:50]:
                lines.append(
                    f"- `{item['path']}` (+{item.get('additions', 0)} / -{item.get('deletions', 0)})"
                )
            if len(items) > 50:
                lines.append(f"- _...and {len(items) - 50} more files_")
        lines.append("")

    return "\n".join(lines)


def run_triage(
    pr_url: str,
    output_dir: Path | None = None,
    local_repo: Path | None = None,
    max_lines: int = 400,
    skill_root: Path = SKILL_ROOT,
    from_meta: Path | None = None,
    from_diff: Path | None = None,
) -> dict[str, str]:
    """Fetch (or load offline), classify, and materialize PR/MR triage artifacts outside the skill directory."""
    if (from_meta is None) != (from_diff is None):
        raise ValueError("Both --from-meta and --from-diff must be provided together.")

    parsed = parse_review_url(pr_url)
    platform = parsed["platform"]
    host = parsed["host"]
    project_path = parsed["project_path"]
    owner = parsed["owner"]
    repo = parsed["repo"]
    number = parsed["number"]
    canonical_url = parsed["canonical_url"]

    if output_dir is None:
        safe_slug = re.sub(r"[^A-Za-z0-9._-]+", "-", project_path).strip("-")
        resolved_out = Path(
            tempfile.mkdtemp(prefix=f"large-pr-review-{safe_slug}-{number}-")
        ).resolve()
    else:
        resolved_out = validate_output_dir(output_dir, skill_root=skill_root)
        resolved_out.mkdir(parents=True, exist_ok=True)

    search_path = local_repo if local_repo is not None else Path.cwd()
    if from_meta is not None and from_diff is not None:
        pr_meta, raw_diff, diff_fallback = _load_offline_inputs(parsed, from_meta, from_diff)
    elif platform == "gitlab":
        pr_meta, raw_diff, diff_fallback = _fetch_gitlab_mr(parsed)
    else:
        pr_meta, raw_diff, diff_fallback = _fetch_github_pr(parsed, search_path=search_path)

    promoted_paths: set[str] = set()
    split_diffs = split_and_cap_diff(
        raw_diff,
        max_lines_per_file=max_lines,
        platform=platform,
        promoted_paths=promoted_paths,
    )

    buckets: dict[str, list[dict[str, Any]]] = {
        "critical": [],
        "core": [],
        "tests": [],
        "docs": [],
        "noise": [],
    }
    for file_info in pr_meta.get("files") or []:
        path = file_info.get("path", "")
        bucket = classify_file(path)
        if bucket == "core" and path in promoted_paths:
            bucket = "critical"
        entry: dict[str, Any] = {
            "path": path,
            "additions": file_info.get("additions", 0),
            "deletions": file_info.get("deletions", 0),
        }
        if file_info.get("status"):
            entry["status"] = file_info["status"]
        buckets[bucket].append(entry)

    local_info = detect_local_repo(
        owner,
        repo,
        search_path,
        host=host,
        project_path=project_path,
        head_ref_name=pr_meta.get("headRefName", ""),
        head_ref_oid=pr_meta.get("headRefOid", ""),
    )
    signals = detect_signals(
        pr_meta, buckets, local_info=local_info, diff_fallback=diff_fallback
    )

    triage_payload = {
        "pr": {
            "platform": platform,
            "host": host,
            "url": canonical_url,
            "project_path": project_path,
            "owner": owner,
            "repo": repo,
            "number": pr_meta.get("number", number),
            "title": pr_meta.get("title", ""),
            "body": pr_meta.get("body", ""),
            "author": (pr_meta.get("author") or {}).get("login", ""),
            "baseRefName": pr_meta.get("baseRefName", ""),
            "headRefName": pr_meta.get("headRefName", ""),
            "headRefOid": pr_meta.get("headRefOid", ""),
            "is_fork": bool(pr_meta.get("isCrossRepository") or pr_meta.get("is_fork")),
            "additions": pr_meta.get("additions", 0),
            "deletions": pr_meta.get("deletions", 0),
            "changedFiles": pr_meta.get("changedFiles", len(pr_meta.get("files") or [])),
            "commits": pr_meta.get("commits") or [],
            "comments": pr_meta.get("comments") or [],
            "reviews": pr_meta.get("reviews") or [],
            "statusCheckRollup": pr_meta.get("statusCheckRollup") or [],
        },
        "counts": {k: len(v) for k, v in buckets.items()},
        "signals": signals,
        "local_repo": local_info,
        "diff_fallback": diff_fallback,
        "promoted_from_diff": sorted(promoted_paths),
        "buckets": buckets,
    }

    diffs_dir = resolved_out / "diffs"
    diffs_dir.mkdir(parents=True, exist_ok=True)
    for bucket_name, content in split_diffs.items():
        (diffs_dir / f"{bucket_name}.diff").write_text(content, encoding="utf-8")

    triage_json_path = resolved_out / "triage.json"
    triage_summary_path = resolved_out / "triage_summary.md"
    triage_json_path.write_text(json.dumps(triage_payload, indent=2), encoding="utf-8")
    triage_summary_path.write_text(render_triage_summary(triage_payload), encoding="utf-8")

    return {
        "output_dir": str(resolved_out),
        "triage_json": str(triage_json_path),
        "triage_summary": str(triage_summary_path),
        "diffs_dir": str(diffs_dir),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Triage a GitHub Pull Request or GitLab Merge Request into risk buckets "
            "outside the skill directory."
        )
    )
    parser.add_argument(
        "pr_url",
        nargs="?",
        default=None,
        help="GitHub pull request URL or GitLab merge request URL (optional when using --from-meta/--from-diff)",
    )
    parser.add_argument(
        "--from-meta",
        type=Path,
        default=None,
        help="Offline mode: path to PR/MR metadata JSON fixture (requires --from-diff)",
    )
    parser.add_argument(
        "--from-diff",
        type=Path,
        default=None,
        help="Offline mode: path to unified diff or GitLab diffs JSON fixture (requires --from-meta)",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Directory outside the skill folder for triage outputs (default: OS temp dir)",
    )
    parser.add_argument(
        "--local-repo",
        type=Path,
        default=None,
        help="Path to check for a matching local git checkout (default: current working directory)",
    )
    parser.add_argument(
        "--max-file-diff-lines",
        type=int,
        default=400,
        help="Maximum diff lines kept per file before truncating (default: 400)",
    )
    args = parser.parse_args(argv)

    pr_url = args.pr_url
    if not pr_url:
        if args.from_meta is not None and args.from_diff is not None:
            try:
                raw_meta = json.loads(args.from_meta.expanduser().resolve().read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                print(f"ERROR: Failed to read --from-meta: {exc}", file=sys.stderr)
                return 1
            if "iid" in raw_meta and "number" not in raw_meta:
                pr_url = f"https://gitlab.com/offline/repo/-/merge_requests/{raw_meta['iid']}"
            else:
                pr_url = f"https://github.com/offline/repo/pull/{raw_meta.get('number', 1)}"
        else:
            print(
                "ERROR: pr_url is required unless both --from-meta and --from-diff are provided.",
                file=sys.stderr,
            )
            return 1

    try:
        result = run_triage(
            pr_url,
            output_dir=args.output_dir,
            local_repo=args.local_repo,
            max_lines=args.max_file_diff_lines,
            from_meta=args.from_meta,
            from_diff=args.from_diff,
        )
    except (ValueError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
