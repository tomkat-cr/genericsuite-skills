#!/usr/bin/env python3
"""
Email DNS & SMTP Auditor (stdlib-only).

Audits MX, SPF, DKIM, DMARC, NS delegation, and optional SMTP RCPT/sender
verification for one or more domains, AWS Route 53 hosted zones, or offline
JSON fixtures (used by tests/selftest.py).

Exit codes:
  0 - clean (no findings at or above --fail-on)
  1 - findings at or above --fail-on
  2 - invocation or runtime error
"""

from __future__ import annotations

import argparse
import base64
import ipaddress
import json
import re
import smtplib
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from typing import Any

DEFAULT_DKIM_SELECTORS = [
    "default",
    "google",
    "selector1",
    "selector2",
    "resend",
    "k1",
    "s1",
    "mail",
]

TIER_ORDER = {"P0": 0, "P1": 1, "P2": 2}
VALID_SPF_MECHANISMS = {"all", "include", "a", "mx", "ptr", "ip4", "ip6", "exists"}
VALID_SPF_MODIFIERS = {"redirect", "exp"}
SPF_LOOKUP_MECHANISMS = {"include", "a", "mx", "ptr", "exists"}
IP_RE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")


@dataclass
class Finding:
    domain: str
    tier: str  # P0, P1, P2
    category: str  # NS, MX, SPF, DKIM, DMARC, SMTP
    code: str
    record: str
    message: str
    current_value: str = ""
    suggested_fix: str = ""


@dataclass
class DomainReport:
    domain: str
    hosted_zone_id: str = ""
    findings: list[Finding] = field(default_factory=list)
    checked: dict[str, Any] = field(default_factory=dict)


def _norm_domain(name: str) -> str:
    return name.strip().rstrip(".").lower()


def _unquote_txt_chunks(raw: str) -> list[str]:
    """Extract quoted character-strings from a DNS TXT presentation value."""
    raw = raw.strip()
    if '"' not in raw:
        return [raw] if raw else []
    chunks = re.findall(r'"((?:\\.|[^"\\])*)"', raw)
    return chunks if chunks else [raw.strip('"')]


def _join_txt_value(raw: str) -> str:
    return "".join(_unquote_txt_chunks(raw))


def _format_route53_txt(full_text: str) -> str:
    """Format a TXT string into Route 53 single-record multi-string syntax (<=255 chars/chunk)."""
    chunks = [full_text[i : i + 255] for i in range(0, len(full_text), 255)]
    return " ".join(f'"{c}"' for c in chunks)


def _run_cmd(cmd: list[str], timeout: int = 15) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except FileNotFoundError:
        return 127, "", f"Command not found: {cmd[0]}"
    except subprocess.TimeoutExpired:
        return 124, "", f"Command timed out: {' '.join(cmd)}"


def dig_query(name: str, rtype: str, server: str | None = None) -> tuple[str, list[str]]:
    """Run dig and return (status, answers) where status is NOERROR/NXDOMAIN/ERROR."""
    cmd = ["dig"]
    if server:
        cmd.append(f"@{server}")
    cmd.extend([name, rtype, "+noall", "+answer", "+comments"])
    rc, out, err = _run_cmd(cmd)
    if rc != 0:
        return "ERROR", [err.strip() or f"dig exited with {rc}"]

    status = "NOERROR"
    m = re.search(r"status:\s*([A-Z]+)", out)
    if m:
        status = m.group(1)

    answers: list[str] = []
    for line in out.splitlines():
        line = line.strip()
        if not line or line.startswith(";"):
            continue
        parts = line.split(None, 4)
        if len(parts) == 5 and parts[3].upper() == rtype.upper():
            answers.append(parts[4].strip())
    return status, answers


def check_ns_delegation(
    domain: str,
    zone_ns: list[str],
    public_ns: list[str],
    findings: list[Finding],
) -> None:
    if not zone_ns:
        return
    z_set = {_norm_domain(ns) for ns in zone_ns}
    p_set = {_norm_domain(ns) for ns in public_ns}
    if not p_set:
        findings.append(
            Finding(
                domain=domain,
                tier="P0",
                category="NS",
                code="NS_MISSING_PUBLIC",
                record=f"{domain}. NS",
                message="Domain has no public NS records (unregistered, expired, or serverHold).",
                current_value="(none)",
                suggested_fix=f"Delegate NS at registrar to: {', '.join(sorted(z_set))}",
            )
        )
    elif z_set != p_set:
        findings.append(
            Finding(
                domain=domain,
                tier="P0",
                category="NS",
                code="NS_DELEGATION_MISMATCH",
                record=f"{domain}. NS",
                message="Public NS delegation does not match hosted zone NS records.",
                current_value=", ".join(sorted(p_set)),
                suggested_fix=f"Update registrar NS to: {', '.join(sorted(z_set))}",
            )
        )


def check_mx_records(
    domain: str,
    mx_values: list[str],
    resolver: Any,
    findings: list[Finding],
) -> list[str]:
    """Validate MX records and return list of resolved MX hostnames."""
    resolved_hosts: list[str] = []
    if not mx_values:
        findings.append(
            Finding(
                domain=domain,
                tier="P0",
                category="MX",
                code="MX_MISSING",
                record=f"{domain}. MX",
                message="No MX records found for domain; incoming mail cannot be routed reliably.",
                current_value="(none)",
                suggested_fix="Add an MX record pointing to your mail provider host.",
            )
        )
        return resolved_hosts

    for raw in mx_values:
        parts = raw.strip().split()
        if len(parts) != 2 or not parts[0].isdigit():
            findings.append(
                Finding(
                    domain=domain,
                    tier="P0",
                    category="MX",
                    code="MX_MALFORMED",
                    record=f"{domain}. MX",
                    message=f"Malformed MX record value: {raw!r} (expected '<priority> <hostname>').",
                    current_value=raw,
                )
            )
            continue

        host = _norm_domain(parts[1])
        if not host:
            # Null MX (RFC 7505: "0 .") explicitly means domain does not accept mail
            continue

        # Check raw IP address in MX (RFC 5321 violation)
        is_ip = False
        try:
            ipaddress.ip_address(host)
            is_ip = True
        except ValueError:
            is_ip = bool(IP_RE.match(host))
        if is_ip:
            findings.append(
                Finding(
                    domain=domain,
                    tier="P0",
                    category="MX",
                    code="MX_IS_IP",
                    record=f"{domain}. MX",
                    message=f"MX target '{host}' is an IP address; RFC 5321 requires a hostname.",
                    current_value=raw,
                    suggested_fix="Point MX to a hostname that has an A/AAAA record.",
                )
            )
            continue

        # Check if MX target is a CNAME (RFC 2181 §10.3 violation)
        cname_status, cname_ans = resolver(host, "CNAME")
        if cname_status == "NOERROR" and cname_ans:
            findings.append(
                Finding(
                    domain=domain,
                    tier="P1",
                    category="MX",
                    code="MX_POINTS_TO_CNAME",
                    record=f"{domain}. MX",
                    message=f"MX target '{host}' is a CNAME (-> {cname_ans[0]}), which violates RFC 2181.",
                    current_value=raw,
                    suggested_fix=f"{parts[0]} {_norm_domain(cname_ans[0])}.",
                )
            )

        # Check if MX target resolves to A or AAAA
        a_status, a_ans = resolver(host, "A")
        aaaa_status, aaaa_ans = resolver(host, "AAAA")
        if not a_ans and not aaaa_ans:
            reason = "NXDOMAIN (domain does not exist — possibly truncated)" if a_status == "NXDOMAIN" else f"no A/AAAA records (status={a_status})"
            findings.append(
                Finding(
                    domain=domain,
                    tier="P0",
                    category="MX",
                    code="MX_TARGET_UNRESOLVABLE",
                    record=f"{domain}. MX",
                    message=f"MX target '{host}' does not resolve: {reason}. Incoming mail will fail.",
                    current_value=raw,
                    suggested_fix="Verify full MX hostname spelling and trailing TLD (e.g. .com).",
                )
            )
        else:
            resolved_hosts.append(host)

    return resolved_hosts


def check_spf_records(
    domain: str,
    txt_values: list[str],
    findings: list[Finding],
) -> None:
    spf_records = []
    for raw in txt_values:
        joined = _join_txt_value(raw)
        if joined.lower().startswith("v=spf1") and (
            len(joined) == 6 or joined[6].isspace()
        ):
            spf_records.append(joined)

    if not spf_records:
        findings.append(
            Finding(
                domain=domain,
                tier="P1",
                category="SPF",
                code="SPF_MISSING",
                record=f"{domain}. TXT",
                message="No SPF (v=spf1) record found.",
                current_value="(none)",
                suggested_fix='"v=spf1 mx ~all"',
            )
        )
        return

    if len(spf_records) > 1:
        findings.append(
            Finding(
                domain=domain,
                tier="P0",
                category="SPF",
                code="SPF_MULTIPLE_RECORDS",
                record=f"{domain}. TXT",
                message=f"Found {len(spf_records)} SPF records; RFC 7208 §3.2 treats multiple SPF records as PermError.",
                current_value=" | ".join(spf_records),
                suggested_fix="Merge all SPF mechanisms into a single v=spf1 TXT record.",
            )
        )

    for spf in spf_records:
        tokens = spf.split()[1:]  # skip v=spf1
        lookup_count = 0
        for tok in tokens:
            if "=" in tok:
                mod = tok.split("=", 1)[0].lower()
                if mod not in VALID_SPF_MODIFIERS:
                    findings.append(
                        Finding(
                            domain=domain,
                            tier="P0",
                            category="SPF",
                            code="SPF_INVALID_MODIFIER",
                            record=f"{domain}. TXT",
                            message=f"Unknown SPF modifier '{tok}' causes PermError.",
                            current_value=spf,
                        )
                    )
                if mod == "redirect":
                    lookup_count += 1
                continue

            qual = ""
            body = tok
            if body and body[0] in "+-~?":
                qual = body[0]
                body = body[1:]

            mech = re.split(r"[:/]", body, maxsplit=1)[0].lower()
            if mech not in VALID_SPF_MECHANISMS:
                hint = ""
                if mech in {"al", "a1", "alll", "ll"}:
                    fixed = re.sub(rf"{re.escape(tok)}$", f"{qual}all", spf)
                    hint = fixed
                findings.append(
                    Finding(
                        domain=domain,
                        tier="P0",
                        category="SPF",
                        code="SPF_INVALID_MECHANISM",
                        record=f"{domain}. TXT",
                        message=f"Invalid/truncated SPF mechanism '{tok}' causes SPF PermError.",
                        current_value=spf,
                        suggested_fix=f'"{hint}"' if hint else "Fix invalid mechanism (e.g. ~all or -all).",
                    )
                )
            else:
                if mech in SPF_LOOKUP_MECHANISMS:
                    lookup_count += 1
                if mech == "all" and qual == "+":
                    findings.append(
                        Finding(
                            domain=domain,
                            tier="P1",
                            category="SPF",
                            code="SPF_PERMISSIVE_PLUS_ALL",
                            record=f"{domain}. TXT",
                            message="SPF uses '+all', authorizing any IP on the internet to spoof this domain.",
                            current_value=spf,
                            suggested_fix=f'"{spf.replace("+all", "~all")}"',
                        )
                    )

        if lookup_count > 10:
            findings.append(
                Finding(
                    domain=domain,
                    tier="P1",
                    category="SPF",
                    code="SPF_TOO_MANY_LOOKUPS",
                    record=f"{domain}. TXT",
                    message=f"SPF directly references {lookup_count} DNS-lookup mechanisms (RFC 7208 limit is 10).",
                    current_value=spf,
                )
            )


def check_dkim_record(
    domain: str,
    fqdn: str,
    txt_values: list[str],
    findings: list[Finding],
) -> None:
    if not txt_values:
        return

    # Bug class 1: DKIM split across multiple TXT records in the same RRset
    if len(txt_values) > 1:
        joined_parts = [_join_txt_value(v) for v in txt_values]
        # Reorder if the part containing DKIM1 is not first
        ordered = sorted(
            joined_parts,
            key=lambda s: 0 if ("DKIM1" in s or "k=rsa" in s or "p=" in s) else 1,
        )
        merged = "".join(ordered)
        fixed_merged = ("v" + merged) if merged.startswith("=DKIM1") else merged
        findings.append(
            Finding(
                domain=domain,
                tier="P0",
                category="DKIM",
                code="DKIM_SPLIT_MULTIPLE_TXT",
                record=f"{fqdn} TXT",
                message=(
                    f"DKIM record is split into {len(txt_values)} separate TXT records instead of "
                    "one TXT record with multiple quoted strings. Receivers see a truncated key."
                ),
                current_value=" | ".join(txt_values),
                suggested_fix=_format_route53_txt(fixed_merged),
            )
        )
        full_val = merged
    else:
        full_val = _join_txt_value(txt_values[0])

    # Bug class 2: Missing 'v' in '=DKIM1'
    if re.match(r"^\s*=DKIM1\b", full_val):
        fixed = re.sub(r"^\s*=DKIM1", "v=DKIM1", full_val)
        findings.append(
            Finding(
                domain=domain,
                tier="P0",
                category="DKIM",
                code="DKIM_MISSING_V_PREFIX",
                record=f"{fqdn} TXT",
                message="DKIM record starts with '=DKIM1' instead of 'v=DKIM1'.",
                current_value=full_val[:80] + ("..." if len(full_val) > 80 else ""),
                suggested_fix=_format_route53_txt(fixed),
            )
        )

    # Bug class 3: Validate p= base64 public key
    p_match = re.search(r"(?:^|[;\s])p=([^;\s]*)", full_val)
    if not p_match:
        findings.append(
            Finding(
                domain=domain,
                tier="P0",
                category="DKIM",
                code="DKIM_MISSING_PUBLIC_KEY",
                record=f"{fqdn} TXT",
                message="DKIM record has no 'p=' public key tag.",
                current_value=full_val[:120],
            )
        )
        return

    b64_key = p_match.group(1).strip()
    if not b64_key:
        findings.append(
            Finding(
                domain=domain,
                tier="P2",
                category="DKIM",
                code="DKIM_REVOKED_KEY",
                record=f"{fqdn} TXT",
                message="DKIM record has an empty 'p=' tag (key explicitly revoked per RFC 6376).",
                current_value=full_val[:120],
            )
        )
        return

    try:
        decoded = base64.b64decode(b64_key, validate=True)
        if len(decoded) < 128:
            findings.append(
                Finding(
                    domain=domain,
                    tier="P0",
                    category="DKIM",
                    code="DKIM_KEY_TOO_SHORT",
                    record=f"{fqdn} TXT",
                    message=f"DKIM public key decoded to only {len(decoded)} bytes (possibly truncated).",
                    current_value=full_val[:120],
                )
            )
    except Exception:
        findings.append(
            Finding(
                domain=domain,
                tier="P0",
                category="DKIM",
                code="DKIM_INVALID_BASE64",
                record=f"{fqdn} TXT",
                message="DKIM 'p=' public key is not valid Base64 (likely truncated or corrupted).",
                current_value=full_val[:120],
            )
        )


def check_dmarc_records(
    domain: str,
    txt_values: list[str],
    findings: list[Finding],
) -> None:
    dmarc_records = [
        _join_txt_value(v) for v in txt_values if "DMARC1" in _join_txt_value(v).upper()
    ]
    if not dmarc_records:
        findings.append(
            Finding(
                domain=domain,
                tier="P1",
                category="DMARC",
                code="DMARC_MISSING",
                record=f"_dmarc.{domain}. TXT",
                message="No DMARC record found at _dmarc subdomain.",
                current_value="(none)",
                suggested_fix=f'"v=DMARC1; p=quarantine; pct=100; rua=mailto:postmaster@{domain}"',
            )
        )
        return

    if len(dmarc_records) > 1:
        findings.append(
            Finding(
                domain=domain,
                tier="P0",
                category="DMARC",
                code="DMARC_MULTIPLE_RECORDS",
                record=f"_dmarc.{domain}. TXT",
                message=f"Found {len(dmarc_records)} DMARC records; RFC 7489 requires at most one.",
                current_value=" | ".join(dmarc_records),
            )
        )

    for rec in dmarc_records:
        # In DNS presentation format (dig / Route 53), a single '\;' is a BIND escape
        # that decodes to ';' on the wire; '\\;' means a literal backslash before ';' on the wire.
        if r"\\;" in rec:
            findings.append(
                Finding(
                    domain=domain,
                    tier="P1",
                    category="DMARC",
                    code="DMARC_ESCAPED_SEMICOLON",
                    record=f"_dmarc.{domain}. TXT",
                    message="DMARC record contains literal '\\;' on the wire (double-escaped BIND artifact) that breaks tag parsing.",
                    current_value=rec,
                    suggested_fix=f'"{rec.replace(chr(92) * 2 + ";", ";")}"',
                )
            )

        clean = rec.replace(r"\\;", ";").replace(r"\;", ";")
        tags: dict[str, str] = {}
        for part in clean.split(";"):
            part = part.strip()
            if "=" in part:
                k, v = part.split("=", 1)
                tags[k.strip().lower()] = v.strip()

        if tags.get("v") != "DMARC1":
            findings.append(
                Finding(
                    domain=domain,
                    tier="P0",
                    category="DMARC",
                    code="DMARC_INVALID_VERSION",
                    record=f"_dmarc.{domain}. TXT",
                    message="DMARC record must start with 'v=DMARC1'.",
                    current_value=rec,
                )
            )

        policy = tags.get("p", "").lower()
        if policy not in {"none", "quarantine", "reject"}:
            findings.append(
                Finding(
                    domain=domain,
                    tier="P0",
                    category="DMARC",
                    code="DMARC_INVALID_POLICY",
                    record=f"_dmarc.{domain}. TXT",
                    message=f"DMARC 'p=' policy is missing or invalid ({policy!r}); must be none, quarantine, or reject.",
                    current_value=rec,
                )
            )
        elif policy == "none":
            findings.append(
                Finding(
                    domain=domain,
                    tier="P2",
                    category="DMARC",
                    code="DMARC_POLICY_NONE",
                    record=f"_dmarc.{domain}. TXT",
                    message="DMARC policy is 'p=none' (monitoring only, does not block spoofing).",
                    current_value=rec,
                )
            )


def probe_smtp(
    domain: str,
    mx_host: str,
    sender: str,
    rcpt: str,
    findings: list[Finding],
    timeout: int = 10,
) -> dict[str, Any]:
    """Non-destructive SMTP probe (EHLO -> MAIL FROM -> RCPT TO -> QUIT, sends no DATA)."""
    result: dict[str, Any] = {"mx_host": mx_host, "sender": sender, "rcpt": rcpt}
    try:
        s = smtplib.SMTP(mx_host, 25, timeout=timeout)
        code_ehlo, msg_ehlo = s.ehlo("audit.local")
        result["ehlo"] = [code_ehlo, msg_ehlo.decode("utf-8", errors="replace").splitlines()[0]]
        code_mail, msg_mail = s.mail(sender)
        result["mail_from"] = [code_mail, msg_mail.decode("utf-8", errors="replace")]
        code_rcpt, msg_rcpt = s.rcpt(rcpt)
        msg_rcpt_str = msg_rcpt.decode("utf-8", errors="replace")
        result["rcpt_to"] = [code_rcpt, msg_rcpt_str]
        s.quit()

        if code_rcpt >= 500:
            if "sender verify failed" in msg_rcpt_str.lower():
                findings.append(
                    Finding(
                        domain=domain,
                        tier="P0",
                        category="SMTP",
                        code="SMTP_SENDER_VERIFY_FAILED",
                        record=f"{mx_host}:25",
                        message=(
                            f"SMTP rejected sender '{sender}' with '{code_rcpt} {msg_rcpt_str}'. "
                            "If sender domain uses Google Workspace/M365 while still listed in cPanel on this server, "
                            "set Email Routing for the sender domain to 'Remote Mail Exchanger'."
                        ),
                        current_value=f"{code_rcpt} {msg_rcpt_str}",
                        suggested_fix="In cPanel -> Email Routing -> select sender domain -> Remote Mail Exchanger.",
                    )
                )
            else:
                findings.append(
                    Finding(
                        domain=domain,
                        tier="P0",
                        category="SMTP",
                        code="SMTP_RCPT_REJECTED",
                        record=f"{mx_host}:25",
                        message=f"SMTP rejected recipient '{rcpt}': {code_rcpt} {msg_rcpt_str}",
                        current_value=f"{code_rcpt} {msg_rcpt_str}",
                    )
                )
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
        findings.append(
            Finding(
                domain=domain,
                tier="P1",
                category="SMTP",
                code="SMTP_PROBE_FAILED",
                record=f"{mx_host}:25",
                message=f"Could not complete SMTP probe to {mx_host}:25 ({type(exc).__name__}: {exc}).",
            )
        )
    return result


def audit_domain_data(
    domain: str,
    data: dict[str, Any],
    resolver: Any,
    hosted_zone_id: str = "",
) -> DomainReport:
    """Core deterministic audit engine operating on normalized DNS record dicts."""
    domain = _norm_domain(domain)
    report = DomainReport(domain=domain, hosted_zone_id=hosted_zone_id)

    zone_ns = data.get("zone_ns", [])
    public_ns = data.get("public_ns", [])
    if zone_ns:
        check_ns_delegation(domain, zone_ns, public_ns, report.findings)

    mx_values = data.get("mx", [])
    resolved_mx = check_mx_records(domain, mx_values, resolver, report.findings)

    txt_values = data.get("txt", [])
    check_spf_records(domain, txt_values, report.findings)

    dkim_map: dict[str, list[str]] = data.get("dkim", {})
    found_any_dkim = False
    for fqdn, vals in sorted(dkim_map.items()):
        if vals:
            found_any_dkim = True
            check_dkim_record(domain, fqdn, vals, report.findings)

    if not found_any_dkim:
        report.findings.append(
            Finding(
                domain=domain,
                tier="P1",
                category="DKIM",
                code="DKIM_NOT_FOUND",
                record=f"*._domainkey.{domain}. TXT",
                message="No DKIM records found for checked selectors.",
                current_value="(none)",
                suggested_fix="Enable DKIM in your mail provider (e.g. Google Workspace, cPanel, SES) and publish the TXT record.",
            )
        )

    dmarc_values = data.get("dmarc", [])
    check_dmarc_records(domain, dmarc_values, report.findings)

    report.checked = {
        "mx": mx_values,
        "resolved_mx": resolved_mx,
        "dkim_selectors_found": [k for k, v in sorted(dkim_map.items()) if v],
        "dmarc_present": bool(dmarc_values),
    }
    return report


def fetch_route53_zones(profile: str | None = None) -> list[dict[str, Any]]:
    cmd = ["aws", "route53", "list-hosted-zones"]
    if profile:
        cmd.extend(["--profile", profile])
    rc, out, err = _run_cmd(cmd, timeout=20)
    if rc != 0:
        raise RuntimeError(f"aws route53 list-hosted-zones failed: {err.strip()}")
    return json.loads(out).get("HostedZones", [])


def fetch_route53_records(zone_id: str, profile: str | None = None) -> list[dict[str, Any]]:
    cmd = ["aws", "route53", "list-resource-record-sets", "--hosted-zone-id", zone_id]
    if profile:
        cmd.extend(["--profile", profile])
    rc, out, err = _run_cmd(cmd, timeout=20)
    if rc != 0:
        raise RuntimeError(f"aws route53 list-resource-record-sets failed: {err.strip()}")
    return json.loads(out).get("ResourceRecordSets", [])


def collect_live_domain(
    domain: str,
    selectors: list[str],
    route53_records: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    domain = _norm_domain(domain)
    data: dict[str, Any] = {"zone_ns": [], "public_ns": [], "mx": [], "txt": [], "dkim": {}, "dmarc": []}

    _, pub_ns = dig_query(domain, "NS")
    data["public_ns"] = pub_ns

    if route53_records is not None:
        for rr in route53_records:
            name = _norm_domain(rr["Name"])
            rtype = rr["Type"].upper()
            vals = [r["Value"] for r in rr.get("ResourceRecords", [])]
            if name == domain and rtype == "NS":
                data["zone_ns"] = vals
            elif name == domain and rtype == "MX":
                data["mx"] = vals
            elif name == domain and rtype == "TXT":
                data["txt"] = vals
            elif name == f"_dmarc.{domain}" and rtype == "TXT":
                data["dmarc"] = vals
            elif name.endswith(f"._domainkey.{domain}") and rtype == "TXT":
                data["dkim"][f"{name}."] = vals
    else:
        _, data["mx"] = dig_query(domain, "MX")
        _, data["txt"] = dig_query(domain, "TXT")
        _, data["dmarc"] = dig_query(f"_dmarc.{domain}", "TXT")
        for sel in selectors:
            fqdn = f"{sel}._domainkey.{domain}"
            st, vals = dig_query(fqdn, "TXT")
            if st == "NOERROR" and vals:
                data["dkim"][f"{fqdn}."] = vals

    return data


def render_markdown(reports: list[DomainReport]) -> str:
    lines = ["# Email DNS Audit Report", ""]
    total = sum(len(r.findings) for r in reports)
    p0 = sum(1 for r in reports for f in r.findings if f.tier == "P0")
    p1 = sum(1 for r in reports for f in r.findings if f.tier == "P1")
    p2 = sum(1 for r in reports for f in r.findings if f.tier == "P2")
    lines.append(
        f"**Domains audited:** {len(reports)} | **Findings:** {total} "
        f"(P0: {p0}, P1: {p1}, P2: {p2})"
    )
    lines.append("")

    for r in reports:
        hz = f" (`{r.hosted_zone_id}`)" if r.hosted_zone_id else ""
        lines.append(f"## {r.domain}{hz}")
        if not r.findings:
            lines.append("- Clean: MX, SPF, DKIM, and DMARC passed all checks.")
            lines.append("")
            continue

        lines.append("| Tier | Category | Code | Record | Issue | Suggested Fix |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        for f in sorted(r.findings, key=lambda x: (TIER_ORDER.get(x.tier, 9), x.category)):
            fix = f.suggested_fix.replace("|", "\\|")
            msg = f.message.replace("|", "\\|")
            lines.append(f"| **{f.tier}** | {f.category} | `{f.code}` | `{f.record}` | {msg} | {fix} |")
        lines.append("")

    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Audit email DNS records (MX, SPF, DKIM, DMARC, NS) and optional SMTP.")
    parser.add_argument("domains", nargs="*", help="Domain names to audit via public DNS.")
    parser.add_argument("--route53", action="store_true", help="Audit all public hosted zones in AWS Route 53.")
    parser.add_argument("--profile", default=None, help="AWS CLI profile for --route53.")
    parser.add_argument("--selector", action="append", default=[], help="Additional DKIM selector(s) to check.")
    parser.add_argument("--smtp-from", default=None, help="Optional sender address for non-destructive SMTP probe.")
    parser.add_argument("--smtp-to", default=None, help="Optional recipient address for non-destructive SMTP probe.")
    parser.add_argument("--from-json", default=None, help="Offline JSON fixture file (for deterministic testing).")
    parser.add_argument("--json", dest="as_json", action="store_true", help="Emit JSON output instead of Markdown.")
    parser.add_argument("--fail-on", choices=["P0", "P1", "P2", "none"], default="P1", help="Exit 1 if findings at or above tier (default: P1).")
    args = parser.parse_args(argv)

    selectors = list(dict.fromkeys(DEFAULT_DKIM_SELECTORS + args.selector))
    reports: list[DomainReport] = []

    try:
        if args.from_json:
            with open(args.from_json, "r", encoding="utf-8") as fh:
                payload = json.load(fh)
            dns_table = payload.get("resolver", {})

            def fixture_resolver(host: str, rtype: str) -> tuple[str, list[str]]:
                entry = dns_table.get(f"{_norm_domain(host)}:{rtype.upper()}")
                if entry is None:
                    return "NXDOMAIN", []
                return entry.get("status", "NOERROR"), entry.get("answers", [])

            for dom_entry in payload.get("domains", []):
                rep = audit_domain_data(
                    domain=dom_entry["domain"],
                    data=dom_entry,
                    resolver=fixture_resolver,
                    hosted_zone_id=dom_entry.get("hosted_zone_id", ""),
                )
                reports.append(rep)
        elif args.route53:
            zones = fetch_route53_zones(args.profile)
            wanted = {_norm_domain(d) for d in args.domains}
            for z in zones:
                if z.get("Config", {}).get("PrivateZone"):
                    continue
                zname = _norm_domain(z["Name"])
                if wanted and zname not in wanted:
                    continue
                zid = z["Id"].split("/")[-1]
                rrs = fetch_route53_records(zid, args.profile)
                data = collect_live_domain(zname, selectors, route53_records=rrs)
                rep = audit_domain_data(zname, data, dig_query, hosted_zone_id=zid)
                reports.append(rep)
        elif args.domains:
            for d in args.domains:
                data = collect_live_domain(d, selectors)
                rep = audit_domain_data(d, data, dig_query)
                reports.append(rep)
        else:
            parser.print_help(sys.stderr)
            return 2

        if args.smtp_from and args.smtp_to:
            target_domain = _norm_domain(args.smtp_to.split("@")[-1])
            for rep in reports:
                if rep.domain == target_domain:
                    mx_hosts = rep.checked.get("resolved_mx", [])
                    if mx_hosts:
                        rep.checked["smtp_probe"] = probe_smtp(
                            rep.domain, mx_hosts[0], args.smtp_from, args.smtp_to, rep.findings
                        )
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    if args.as_json:
        print(json.dumps([asdict(r) for r in reports], indent=2))
    else:
        print(render_markdown(reports))

    if args.fail_on == "none":
        return 0
    threshold = TIER_ORDER[args.fail_on]
    has_fail = any(
        TIER_ORDER.get(f.tier, 9) <= threshold
        for r in reports
        for f in r.findings
    )
    return 1 if has_fail else 0


if __name__ == "__main__":
    raise SystemExit(main())
