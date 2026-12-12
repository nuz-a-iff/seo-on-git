"""
Report Sender — Dispatches SEO audit reports to a GitHub tracking Issue (one per
target, updated in place), SMTP Email, and Slack/Discord Webhooks.
"""

from __future__ import annotations

import json
import os
import smtplib
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

from history import previous_run
from seo_auditor import all_missing_features, render_html_report, render_markdown_report, report_from_dict

ISSUE_LABEL = "seo-audit"
GITHUB_API = "https://api.github.com"
MAX_ISSUE_BODY = 65000


def _gh_headers(token: str) -> Dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def issue_title(target_url: str) -> str:
    return f"SEO Audit: {target_url}"


def _truncate(body: str, limit: int = MAX_ISSUE_BODY) -> str:
    if len(body) <= limit:
        return body
    return body[: limit - 200] + "\n\n> _Report truncated. Download the full report from the workflow artifacts or dashboard._\n"


def upsert_github_issue(title: str, body_md: str, token: str, repo: str, comment_md: str = "") -> Optional[str]:
    """Updates the open tracking issue with this title (or creates it) and adds a run comment."""
    if not token or not repo:
        return None
    headers = _gh_headers(token)
    body_md = _truncate(body_md)

    # Make sure the label exists (422 = already exists; ignore any failure).
    try:
        requests.post(f"{GITHUB_API}/repos/{repo}/labels", headers=headers,
                      json={"name": ISSUE_LABEL, "color": "1d76db", "description": "Automated SEO audit"}, timeout=15)
    except requests.RequestException:
        pass

    existing = None
    try:
        r = requests.get(f"{GITHUB_API}/repos/{repo}/issues", headers=headers,
                         params={"state": "open", "labels": ISSUE_LABEL, "per_page": 100}, timeout=15)
        if r.status_code == 200:
            existing = next((i for i in r.json() if i.get("title") == title and "pull_request" not in i), None)
    except requests.RequestException:
        pass

    if existing:
        r = requests.patch(f"{GITHUB_API}/repos/{repo}/issues/{existing['number']}", headers=headers,
                           json={"body": body_md}, timeout=15)
        if r.status_code != 200:
            print(f"[warn] Failed to update issue #{existing['number']} ({r.status_code}): {r.text[:200]}")
            return None
        if comment_md:
            requests.post(f"{GITHUB_API}/repos/{repo}/issues/{existing['number']}/comments", headers=headers,
                          json={"body": comment_md}, timeout=15)
        return existing.get("html_url")

    r = requests.post(f"{GITHUB_API}/repos/{repo}/issues", headers=headers,
                      json={"title": title, "body": body_md, "labels": [ISSUE_LABEL]}, timeout=15)
    if r.status_code not in (200, 201):
        r = requests.post(f"{GITHUB_API}/repos/{repo}/issues", headers=headers,
                          json={"title": title, "body": body_md}, timeout=15)
    if r.status_code in (200, 201):
        return r.json().get("html_url")
    print(f"[warn] Failed to create GitHub issue ({r.status_code}): {r.text[:200]}")
    return None


def send_email_report(to_email: str, subject: str, body_md: str, html_body: Optional[str] = None) -> bool:
    smtp_host = os.getenv("SMTP_HOST", "")
    smtp_port = int(os.getenv("SMTP_PORT", "587") or "587")
    smtp_user = os.getenv("SMTP_USER", "")
    smtp_pass = os.getenv("SMTP_PASS", "")
    if not (to_email and smtp_host and smtp_user and smtp_pass):
        return False

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = smtp_user
    msg["To"] = to_email
    msg.set_content(body_md)
    if html_body:
        msg.add_alternative(html_body, subtype="html")

    with smtplib.SMTP(smtp_host, smtp_port, timeout=20) as server:
        server.starttls()
        server.login(smtp_user, smtp_pass)
        server.send_message(msg)
    return True


def send_webhook_report(webhook_url: str, title: str, summary_md: str) -> bool:
    if not webhook_url:
        return False
    payload = {
        "text": f"*{title}*\n{summary_md[:2500]}",  # Slack
        "content": f"**{title}**\n{summary_md[:1900]}",  # Discord
    }
    resp = requests.post(webhook_url, json=payload, timeout=15)
    return resp.status_code in (200, 204)


def run_summary(report: Dict[str, Any], previous: Optional[Dict[str, Any]], dashboard_url: str = "") -> str:
    """Short Markdown summary of one run, with the change since the previous run."""
    score = report["overall_score"]
    counts = report.get("issue_counts", {})
    if previous:
        delta = score - previous["overall_score"]
        trend = f"{'+' if delta >= 0 else ''}{delta} vs {previous.get('generated_at', 'previous run')}"
    else:
        trend = "first recorded run"
    lines = [
        f"**Score: {score}/100** ({trend})",
        f"Pages: {report.get('pages_audited', 0)} · Pass: {counts.get('PASS', 0)} · "
        f"Warn: {counts.get('WARN', 0)} · Missing: {counts.get('MISSING', 0)}",
    ]
    if previous:
        now = set(all_missing_features(report_from_dict(report)))
        before = set(all_missing_features(report_from_dict(previous)))
        if now - before:
            lines.append("New issues: " + ", ".join(sorted(now - before)))
        if before - now:
            lines.append("Resolved: " + ", ".join(sorted(before - now)))
    if dashboard_url:
        lines.append(f"Dashboard: {dashboard_url}")
    return "\n".join(lines)


def find_report_dirs(reports_dir: Path) -> List[Path]:
    return sorted(p.parent for p in reports_dir.glob("*/seo_report.json"))


def dispatch_reports(reports_dir: Path, history_dir: Optional[Path] = None, dashboard_url: str = "") -> None:
    dashboard_url = dashboard_url.rstrip("/")
    for rdir in find_report_dirs(reports_dir):
        data = json.loads((rdir / "seo_report.json").read_text(encoding="utf-8"))
        report = report_from_dict(data)
        slug = data["slug"]
        target_dash = f"{dashboard_url}/{slug}/" if dashboard_url else ""
        previous = previous_run(history_dir, slug, before=data.get("generated_at", "")) if history_dir else None
        summary = run_summary(data, previous, target_dash)
        body_md = render_markdown_report(report, dashboard_url=target_dash)
        title = issue_title(report.target_url)

        # 1. GitHub tracking issue (updated in place, one comment per run)
        if os.getenv("CREATE_ISSUE", "true").lower() == "true":
            issue_url = upsert_github_issue(title, body_md, os.getenv("GITHUB_TOKEN", ""),
                                            os.getenv("GITHUB_REPOSITORY", ""), comment_md=summary)
            if issue_url:
                print(f"[ok] GitHub issue updated: {issue_url}")

        # 2. Email
        report_email = os.getenv("REPORT_EMAIL", "").strip()
        if report_email:
            html_body = render_html_report(report, dashboard_url=target_dash)
            if send_email_report(report_email, title, body_md, html_body):
                print(f"[ok] Sent email report for {report.target_url}")
            else:
                print("[warn] Email skipped (SMTP credentials not configured).")

        # 3. Webhook (Slack / Discord)
        webhook_url = os.getenv("WEBHOOK_URL", "").strip()
        if webhook_url:
            if send_webhook_report(webhook_url, title, summary):
                print("[ok] Sent webhook notification.")
            else:
                print("[warn] Webhook notification failed.")
