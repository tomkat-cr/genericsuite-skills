#!/usr/bin/env python3
"""Pre-process and triage a GitHub Pull Request for large-pr-code-review.

Fetches PR metadata and unified diff via `gh`, filters generated/lockfile noise,
buckets changed files by review priority (`critical`, `core`, `tests`, `docs`,
`noise`), detects risk signals and local git repository availability, and writes
compact triage artifacts strictly OUTSIDE the skill directory.

Python 3.8+ standard library only.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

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

NOISE_DIR_PARTS = {
    "node_modules",
    "vendor",
    "dist",
    "build",
    ".next",
    "coverage",
    "__snapshots__",
}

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
    "k8s/",
    "/k8s/",
    "helm/",
    "/helm/",
)

AUTH_SECURITY_RE = re.compile(
    r"(^|/)(auth|oauth|jwt|session|security|permission|permissions|rbac|acl|guard|guards|middleware|middlewares|cors|csrf|crypto)(/|\.|_|-)",
    re.IGNORECASE,
)

TEST_PATH_RE = re.compile(
    r"(^|/)(tests?|specs?|__tests__|__mocks__|fixtures?)(/|$)|(\.|_)(test|spec)\.[^/]+$|(^|/)test_[^/]+\.py$",
    re.IGNORECASE,
)

MIGRATION_PATH_RE = re.compile(
    r"(^|/)(migrations?|alembic|prisma)(/|$)|\.sql$|schema\.prisma$",
    re.IGNORECASE,
)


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

    if name in NOISE_FILENAMES or any(p in NOISE_DIR_PARTS for p in parts):
        return "noise"
    if any(lower.endswith(suffix) for suffix in NOISE_SUFFIXES):
        return "noise"

    if TEST_PATH_RE.search(normalized):
        return "tests"

    if (
        name in DEP_MANIFEST_NAMES
        or name.startswith("requirements")
        and name.endswith(".txt")
        or name in {
            "dockerfile",
            "docker-compose.yml",
            "docker-compose.yaml",
            ".gitlab-ci.yml",
            ".gitlab-ci.yaml",
        }
        or name.startswith(".env")
        or lower.endswith(".sql")
        or any(marker in lower for marker in CRITICAL_DIR_MARKERS)
        or AUTH_SECURITY_RE.search(normalized)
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


def split_and_cap_diff(raw_diff: str, max_lines_per_file: int = 400) -> dict[str, str]:
    """Split a unified diff into critical/core/tests buckets, skipping noise and capping huge files."""
    bucket_chunks: dict[str, list[str]] = {"critical": [], "core": [], "tests": []}
    if not raw_diff.strip():
        return {k: "" for k in bucket_chunks}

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
        if bucket not in bucket_chunks:
            continue
        if len(chunk) > max_lines_per_file:
            kept = chunk[:max_lines_per_file]
            kept.append(
                f"# [TRUNCATED: showing first {max_lines_per_file} of {len(chunk)} lines "
                f"for {file_path} — inspect full file via `gh pr diff` or local repo]"
            )
            bucket_chunks[bucket].append("\n".join(kept))
        else:
            bucket_chunks[bucket].append("\n".join(chunk))

    return {k: ("\n\n".join(v) + "\n" if v else "") for k, v in bucket_chunks.items()}


def detect_signals(
    pr_meta: dict[str, Any], bucketed_files: dict[str, list[dict[str, Any]]]
) -> list[str]:
    """Derive deterministic review/risk signals from PR metadata and file buckets."""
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

    if any(AUTH_SECURITY_RE.search(p) for p in critical_paths):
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

    if not bucketed_files.get("tests"):
        signals.append("no_tests_changed")

    return signals


def _remote_matches(
    remote_output: str,
    owner: str,
    repo: str,
    host: str = "github.com",
    project_path: str | None = None,
) -> bool:
    target = (project_path or f"{owner}/{repo}").strip("/").lower()
    host_l = host.lower()
    ssh_port_re = re.compile(rf"^ssh://[^@]+@{re.escape(host_l)}(?::\d+)?/{re.escape(target)}$")
    http_re = re.compile(rf"^https?://(?:[^@/]+@)?{re.escape(host_l)}(?::\d+)?/{re.escape(target)}$")
    scp_re = re.compile(rf"^(?:[^@]+@)?{re.escape(host_l)}:{re.escape(target)}$")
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
) -> dict[str, Any]:
    """Check whether search_path is a local git clone matching <host>/<project_path>."""
    result: dict[str, Any] = {
        "matched": False,
        "path": str(search_path.resolve()),
        "current_branch": None,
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
    status_proc = subprocess.run(
        ["git", "-C", str(search_path), "status", "--porcelain"],
        capture_output=True,
        text=True,
        check=False,
    )
    result["matched"] = True
    result["current_branch"] = branch_proc.stdout.strip() if branch_proc.returncode == 0 else None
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


def render_triage_summary(triage: dict[str, Any]) -> str:
    """Render a compact Markdown orientation map for the reviewing agent."""
    pr = triage["pr"]
    counts = triage["counts"]
    local = triage["local_repo"]
    signals = triage["signals"]
    buckets = triage["buckets"]

    lines = [
        f"# PR Triage Summary: #{pr['number']} — {pr['title']}",
        "",
        f"- **URL:** {pr['url']}",
        f"- **Branch:** `{pr['headRefName']}` -> `{pr['baseRefName']}`",
        f"- **Scope:** {pr['changedFiles']} files changed (+{pr['additions']} / -{pr['deletions']})",
        (
            f"- **Buckets:** {counts['critical']} critical, {counts['core']} core, "
            f"{counts['tests']} tests, {counts['docs']} docs, {counts['noise']} noise skipped"
        ),
        (
            f"- **Review Mode:** Local repo matched (`{local['path']}`, branch `{local['current_branch']}`, "
            f"clean={local['clean_working_tree']})"
            if local.get("matched")
            else "- **Review Mode:** Remote-only (no matching local git repo detected)"
        ),
        f"- **Signals:** {', '.join(signals) if signals else 'none'}",
        "",
    ]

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
) -> dict[str, str]:
    """Fetch, classify, and materialize PR triage artifacts outside the skill directory."""
    owner, repo, number = parse_pr_url(pr_url)
    canonical_url = f"https://github.com/{owner}/{repo}/pull/{number}"

    if output_dir is None:
        resolved_out = Path(
            tempfile.mkdtemp(prefix=f"large-pr-review-{owner}-{repo}-{number}-")
        ).resolve()
    else:
        resolved_out = validate_output_dir(output_dir, skill_root=skill_root)
        resolved_out.mkdir(parents=True, exist_ok=True)

    meta_raw = _run_gh(["pr", "view", canonical_url, "--json", GH_VIEW_FIELDS])
    pr_meta = json.loads(meta_raw)
    raw_diff = _run_gh(["pr", "diff", canonical_url])

    buckets: dict[str, list[dict[str, Any]]] = {
        "critical": [],
        "core": [],
        "tests": [],
        "docs": [],
        "noise": [],
    }
    for file_info in pr_meta.get("files") or []:
        path = file_info.get("path", "")
        buckets[classify_file(path)].append(
            {
                "path": path,
                "additions": file_info.get("additions", 0),
                "deletions": file_info.get("deletions", 0),
            }
        )

    signals = detect_signals(pr_meta, buckets)
    search_path = local_repo if local_repo is not None else Path.cwd()
    local_info = detect_local_repo(owner, repo, search_path)

    triage_payload = {
        "pr": {
            "url": canonical_url,
            "owner": owner,
            "repo": repo,
            "number": pr_meta.get("number", number),
            "title": pr_meta.get("title", ""),
            "body": pr_meta.get("body", ""),
            "author": (pr_meta.get("author") or {}).get("login", ""),
            "baseRefName": pr_meta.get("baseRefName", ""),
            "headRefName": pr_meta.get("headRefName", ""),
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
        "buckets": buckets,
    }

    diffs_dir = resolved_out / "diffs"
    diffs_dir.mkdir(parents=True, exist_ok=True)
    split_diffs = split_and_cap_diff(raw_diff, max_lines_per_file=max_lines)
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
        description="Triage a GitHub Pull Request into risk buckets outside the skill directory."
    )
    parser.add_argument("pr_url", help="GitHub pull request URL")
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

    try:
        result = run_triage(
            args.pr_url,
            output_dir=args.output_dir,
            local_repo=args.local_repo,
            max_lines=args.max_file_diff_lines,
        )
    except (ValueError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
