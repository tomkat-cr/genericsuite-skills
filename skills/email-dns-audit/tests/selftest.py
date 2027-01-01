#!/usr/bin/env python3
"""
Self-test for email-dns-audit (stdlib-only, offline).

Asserts every email DNS defect class is caught and that clean domains produce
zero false positives.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import tempfile

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AUDITOR = os.path.join(SKILL_DIR, "scripts", "audit_email_dns.py")

# Synthetic valid 294-byte base64 key (standard 2048-bit RSA SPKI size)
VALID_B64_KEY = base64.b64encode(b"\x30" * 294).decode("ascii")
PART1 = f"v=DKIM1; k=rsa; p={VALID_B64_KEY[:237]}"
PART2 = f"{VALID_B64_KEY[237:]};"


def run_fixture(payload: dict, fail_on: str = "P1") -> tuple[int, list[dict]]:
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fh:
        json.dump(payload, fh)
        tmp_path = fh.name
    try:
        proc = subprocess.run(
            [sys.executable, AUDITOR, "--from-json", tmp_path, "--json", "--fail-on", fail_on],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode in (0, 1), f"Unexpected exit {proc.returncode}: {proc.stderr}"
        return proc.returncode, json.loads(proc.stdout)
    finally:
        os.unlink(tmp_path)


def codes(report: dict) -> set[str]:
    return {f["code"] for f in report["findings"]}


def test_clean_domain() -> None:
    rc, reps = run_fixture(
        {
            "resolver": {
                "mail.clean.example:A": {"status": "NOERROR", "answers": ["198.51.100.10"]},
                "mail.clean.example:AAAA": {"status": "NOERROR", "answers": []},
                "mail.clean.example:CNAME": {"status": "NOERROR", "answers": []},
            },
            "domains": [
                {
                    "domain": "clean.example",
                    "zone_ns": ["ns-1.awsdns-01.com.", "ns-2.awsdns-02.net."],
                    "public_ns": ["ns-2.awsdns-02.net.", "ns-1.awsdns-01.com."],
                    "mx": ["10 mail.clean.example."],
                    "txt": ['"v=spf1 +a +mx +ip4:198.51.100.10 ~all"'],
                    "dkim": {
                        "default._domainkey.clean.example.": [f'"{PART1}" "{PART2}"']
                    },
                    "dmarc": ['"v=DMARC1; p=quarantine; pct=100; rua=mailto:postmaster@clean.example"'],
                }
            ],
        }
    )
    assert rc == 0, f"Expected exit 0 for clean domain, got {rc}: {reps}"
    assert reps[0]["findings"] == [], f"Unexpected findings on clean domain: {reps[0]['findings']}"


def test_truncated_mx_spf_and_malformed_split_dkim() -> None:
    rc, reps = run_fixture(
        {
            "resolver": {
                "webserver96.turnkeywebspac:A": {"status": "NXDOMAIN", "answers": []},
                "webserver96.turnkeywebspac:AAAA": {"status": "NXDOMAIN", "answers": []},
                "webserver96.turnkeywebspac:CNAME": {"status": "NXDOMAIN", "answers": []},
            },
            "domains": [
                {
                    "domain": "broken.example",
                    "mx": ["10 webserver96.turnkeywebspac"],
                    "txt": ['"v=spf1 +a +mx +ip4:173.233.84.226 ~al"'],
                    "dkim": {
                        "default._domainkey.broken.example.": [
                            f'"={PART1[2:]}"',
                            f'"{PART2}"',
                        ]
                    },
                    "dmarc": ['"v=DMARC1; p=quarantine; pct=100"'],
                }
            ],
        }
    )
    assert rc == 1
    found = codes(reps[0])
    assert "MX_TARGET_UNRESOLVABLE" in found, found
    assert "SPF_INVALID_MECHANISM" in found, found
    assert "DKIM_SPLIT_MULTIPLE_TXT" in found, found
    assert "DKIM_MISSING_V_PREFIX" in found, found


def test_dkim_missing_v_prefix_single_record() -> None:
    rc, reps = run_fixture(
        {
            "resolver": {
                "mail.ok.example:A": {"status": "NOERROR", "answers": ["198.51.100.1"]},
                "mail.ok.example:AAAA": {"status": "NOERROR", "answers": []},
                "mail.ok.example:CNAME": {"status": "NOERROR", "answers": []},
            },
            "domains": [
                {
                    "domain": "ok.example",
                    "mx": ["10 mail.ok.example."],
                    "txt": ['"v=spf1 mx ~all"'],
                    "dkim": {
                        "default._domainkey.ok.example.": [f'"={PART1[2:]}" "{PART2}"']
                    },
                    "dmarc": ['"v=DMARC1; p=reject; pct=100"'],
                }
            ],
        }
    )
    assert rc == 1
    found = codes(reps[0])
    assert "DKIM_MISSING_V_PREFIX" in found, found
    assert "DKIM_SPLIT_MULTIPLE_TXT" not in found, found


def test_dmarc_escaped_semicolon_and_missing_dkim() -> None:
    rc, reps = run_fixture(
        {
            "resolver": {
                "smtp.google.com:A": {"status": "NOERROR", "answers": ["142.250.0.26"]},
                "smtp.google.com:AAAA": {"status": "NOERROR", "answers": []},
                "smtp.google.com:CNAME": {"status": "NOERROR", "answers": []},
            },
            "domains": [
                {
                    "domain": "ws.example",
                    "mx": ["1 SMTP.GOOGLE.COM"],
                    "txt": ['"v=spf1 include:_spf.google.com ~all"'],
                    "dkim": {},
                    "dmarc": [r'"v=DMARC1; p=quarantine\\; pct=100\\; rua=mailto:postmaster@ws.example"'],
                }
            ],
        }
    )
    assert rc == 1
    found = codes(reps[0])
    assert "DMARC_ESCAPED_SEMICOLON" in found, found
    assert "DKIM_NOT_FOUND" in found, found


def test_cname_mx_multiple_spf_and_ns_mismatch() -> None:
    rc, reps = run_fixture(
        {
            "resolver": {
                "mail.bad.example:CNAME": {"status": "NOERROR", "answers": ["target.bad.example."]},
                "mail.bad.example:A": {"status": "NOERROR", "answers": ["198.51.100.5"]},
                "mail.bad.example:AAAA": {"status": "NOERROR", "answers": []},
            },
            "domains": [
                {
                    "domain": "bad.example",
                    "zone_ns": ["ns-1.awsdns-01.com."],
                    "public_ns": ["ns1.otherregistrar.com."],
                    "mx": ["10 mail.bad.example."],
                    "txt": ['"v=spf1 mx ~all"', '"v=spf1 include:spf.example.com +all"'],
                    "dkim": {
                        "default._domainkey.bad.example.": ['"v=DKIM1; k=rsa; p=NOT_VALID_BASE64!!!"']
                    },
                    "dmarc": [],
                }
            ],
        }
    )
    assert rc == 1
    found = codes(reps[0])
    assert "NS_DELEGATION_MISMATCH" in found, found
    assert "MX_POINTS_TO_CNAME" in found, found
    assert "SPF_MULTIPLE_RECORDS" in found, found
    assert "SPF_PERMISSIVE_PLUS_ALL" in found, found
    assert "DKIM_INVALID_BASE64" in found, found
    assert "DMARC_MISSING" in found, found


def main() -> int:
    tests = [
        test_clean_domain,
        test_truncated_mx_spf_and_malformed_split_dkim,
        test_dkim_missing_v_prefix_single_record,
        test_dmarc_escaped_semicolon_and_missing_dkim,
        test_cname_mx_multiple_spf_and_ns_mismatch,
    ]
    for fn in tests:
        fn()
        print(f"PASS: {fn.__name__}")
    print(f"All {len(tests)} self-tests passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
