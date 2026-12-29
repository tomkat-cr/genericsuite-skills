---
name: email-dns-audit
description: Use when auditing or troubleshooting email DNS records (MX, SPF, DKIM, DMARC, NS delegation) or SMTP delivery failures for any domain or AWS Route 53 hosted zone — emails not arriving, bounces, 550 Sender verify failed, NXDOMAIN MX hosts, SPF PermError, split DKIM TXT records, or malformed DMARC records. Triggers "emails not arriving", "check email DNS", "audit MX SPF DKIM DMARC", "550 Sender verify failed", "Route 53 email", "mail bounce", "DMARC failing", "DKIM invalid".
license: MIT
metadata:
  author: Carlos Ramirez @tomkat-cr
  version: "1.0.0"
---

# Email DNS Audit

## Overview

Systematically verify email routing and authentication across DNS (public DNS and AWS Route 53) and non-destructive SMTP probes. Catches the high-frequency silent failures that break inbound delivery or send outbound mail to spam: truncated MX targets, NS delegation mismatches, SPF `PermError` typos, DKIM records split across multiple TXT entries, escaped `\;` semicolons in DMARC, and cPanel/Exim `Local Mail Exchanger` sender-verification rejections.

**Core principle:** Verify live DNS and SMTP evidence before proposing or applying any DNS change. Never mutate DNS records without explicit user confirmation, and always verify against an authoritative nameserver after `INSYNC`.

## Quick Start

Always run the self-test first before trusting a clean verdict:

```bash
python3 tests/selftest.py
```

Audit one or more domains via public DNS:

```bash
python3 scripts/audit_email_dns.py example.com another.com
python3 scripts/audit_email_dns.py example.com --selector custom1 --json
```

Audit all public hosted zones in an AWS Route 53 account (or specific zones):

```bash
python3 scripts/audit_email_dns.py --route53
python3 scripts/audit_email_dns.py --route53 --profile myprofile example.com
```

Include a non-destructive SMTP probe (`EHLO` → `MAIL FROM` → `RCPT TO` → `QUIT`; sends no email):

```bash
python3 scripts/audit_email_dns.py example.com \
  --smtp-from sender@otherdomain.com \
  --smtp-to mailbox@example.com
```

Exit codes: `0` clean at `--fail-on` threshold (default `P1`), `1` findings, `2` error.

## Defect Reference Table

| Tier | Category | Code | Root Cause | Fix |
| --- | --- | --- | --- | --- |
| **P0** | NS | `NS_DELEGATION_MISMATCH` | Registrar NS != Route 53 zone NS | Update NS at registrar to match hosted zone |
| **P0** | MX | `MX_TARGET_UNRESOLVABLE` | MX host returns `NXDOMAIN` (often truncated) | Fix full MX hostname with valid A/AAAA record |
| **P0** | MX | `MX_IS_IP` | MX points to raw IP (RFC 5321 violation) | Point MX to a hostname with an A/AAAA record |
| **P0** | SPF | `SPF_INVALID_MECHANISM` | Typo/truncation (e.g. `~al` instead of `~all`) | Fix mechanism syntax (`~all` or `-all`) |
| **P0** | SPF | `SPF_MULTIPLE_RECORDS` | 2+ `v=spf1` TXT records (`PermError`) | Merge into one `v=spf1` TXT record |
| **P0** | DKIM | `DKIM_SPLIT_MULTIPLE_TXT` | Pasted with newline → 2 separate TXT records | Merge into 1 TXT value: `"part1" "part2"` (each ≤ 255 chars) |
| **P0** | DKIM | `DKIM_MISSING_V_PREFIX` | Starts with `=DKIM1;` instead of `v=DKIM1;` | Prepend `v` (`v=DKIM1;`) |
| **P0** | DKIM | `DKIM_INVALID_BASE64` | Corrupted or truncated `p=` key | Re-copy full public key from mail provider |
| **P0** | SMTP | `SMTP_SENDER_VERIFY_FAILED` | Remote Exim/cPanel treats sender domain as local | Set sender domain to **Remote Mail Exchanger** in cPanel |
| **P1** | MX | `MX_POINTS_TO_CNAME` | MX target is a CNAME (RFC 2181 §10.3) | Point MX directly to the canonical A/AAAA hostname |
| **P1** | DMARC | `DMARC_ESCAPED_SEMICOLON` | Literal `\;` copied from BIND zone file | Replace `\;` with `;` |
| **P1** | DKIM/DMARC | `DKIM_NOT_FOUND` / `DMARC_MISSING` | Missing authentication record | Generate in mail provider and publish TXT |

## Workflow

1. **Run the auditor** (`python3 scripts/audit_email_dns.py ...`). When auditing Route 53, check `aws route53 list-hosted-zones` first if a requested domain name returns no match — look for slight spelling differences (typos) or another AWS CLI `--profile`.
2. **Check SMTP when DNS looks clean** using `--smtp-from` and `--smtp-to` (and test a nonexistent address to confirm whether the server rejects unknown users at `RCPT TO`).
   - If the server returns `250 Accepted` for the target mailbox with a neutral sender, but returns `550 Verification failed for <sender> No Such User Here Sender verify failed` for a specific sender domain: **DNS is not broken**. The receiving cPanel/Exim server still has the *sender's* domain configured as **Local Mail Exchanger** even though its mail moved to Google Workspace / Microsoft 365. Fix in **cPanel → Email → Email Routing → Remote Mail Exchanger**.
3. **Present findings and ask before modifying DNS.** Show the exact current value, the exact proposed value, and the hosted zone ID.
4. **Apply and verify (after user approval):**
   - For Route 53, apply changes via `aws route53 change-resource-record-sets --hosted-zone-id <ID> --change-batch file://<path>`.
   - Wait for `INSYNC` with `aws route53 wait resource-record-sets-changed --id <CHANGE_ID>`.
   - Verify every changed record directly against an authoritative nameserver (`dig @<zone-ns> <name> <type> +short`) before claiming success.

## Common Mistakes

- **Pasting a 2048-bit DKIM key on two lines in Route 53:** A newline creates two separate TXT records in the RRset, breaking DKIM. Use a **single** TXT record with a space between quoted chunks (`"chunk1" "chunk2"`), each ≤ 255 characters.
- **Pointing MX to `mail.example.com` when `mail.example.com` is a CNAME:** Point MX directly to the canonical hostname that has an `A`/`AAAA` record.
- **Blaming DNS for `550 Sender verify failed`:** That bounce comes from Exim's sender verification checking the *sender* domain locally; check cPanel Email Routing on the receiving server.
- **Assuming Route 53 changes are live after `PENDING`:** Always wait for `INSYNC` and re-query the authoritative NS with `dig`.
