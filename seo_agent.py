"""
GitHub SEO Agent CLI — audit URLs (single or from a config file), send reports,
store audit history, build the GitHub Pages dashboard, and auto-fix files.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

from history import save_report
from report_sender import dispatch_reports, find_report_dirs
from seo_auditor import audit_site, render_html_report, render_markdown_report, report_to_dict
from seo_fixer import fix_path, render_fix_summary
from site_builder import build_site

DEFAULT_CONFIG = "seo-agent.config.json"


def load_config(path: str | Path) -> Dict[str, Any]:
    p = Path(path)
    if not p.exists():
        return {"targets": []}
    cfg = json.loads(p.read_text(encoding="utf-8"))
    cfg.setdefault("targets", [])
    return cfg


def _as_bool(value: Any) -> bool:
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def write_reports(report, out_dir: Path) -> Path:
    target_dir = out_dir / report.slug
    target_dir.mkdir(parents=True, exist_ok=True)
    (target_dir / "seo_report.md").write_text(render_markdown_report(report), encoding="utf-8")
    (target_dir / "seo_report.html").write_text(render_html_report(report), encoding="utf-8")
    (target_dir / "seo_report.json").write_text(
        json.dumps(report_to_dict(report), indent=2, ensure_ascii=False), encoding="utf-8")
    return target_dir


def cmd_audit(args: argparse.Namespace) -> int:
    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    targets: List[Dict[str, Any]]
    if args.url:
        targets = [{"url": args.url, "max_pages": args.max_pages, "check_cwv": args.cwv, "render_js": args.render_js}]
    else:
        cfg = load_config(args.config)
        defaults = cfg.get("defaults", {})
        targets = [{**defaults, **t} for t in cfg["targets"] if t.get("url")]
        if not targets:
            print(f"::notice::No targets configured in {args.config}; nothing to audit.")
            return 0

    worst = 100
    for t in targets:
        report = audit_site(
            t["url"],
            max_pages=int(t.get("max_pages", 5)),
            render_js=_as_bool(t.get("render_js", False)),
            check_cwv=_as_bool(t.get("check_cwv", False)),
            respect_robots=_as_bool(t.get("respect_robots", True)),
            check_links=_as_bool(t.get("check_links", True)),
        )
        write_reports(report, out_dir)
        worst = min(worst, report.overall_score)
        print(f"[ok] {report.target_url} - Score: {report.overall_score}/100 ({report.pages_audited} page(s))")

    if args.fail_under and worst < args.fail_under:
        print(f"::error::Lowest score {worst} is below --fail-under {args.fail_under}")
        return 1
    return 0


def cmd_fix(args: argparse.Namespace) -> int:
    results = fix_path(args.path, base_url=args.base_url,
                       generate_site_files=args.generate_robots_sitemap, use_ai=args.use_ai)
    summary = render_fix_summary(results)
    out_path = Path(args.report_out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(summary, encoding="utf-8")
    print(summary)
    return 0


def cmd_send(args: argparse.Namespace) -> int:
    dispatch_reports(Path(args.reports_dir), Path(args.history_dir) if args.history_dir else None, args.dashboard_url)
    return 0


def cmd_save_history(args: argparse.Namespace) -> int:
    limit = args.limit if args.limit is not None else int(load_config(args.config).get("history_limit", 100))
    for rdir in find_report_dirs(Path(args.reports_dir)):
        data = json.loads((rdir / "seo_report.json").read_text(encoding="utf-8"))
        saved = save_report(args.history_dir, data, limit=limit)
        print(f"[ok] Saved {saved}")
    return 0


def cmd_build_site(args: argparse.Namespace) -> int:
    out = build_site(args.history_dir, args.out, repo=args.repo, title=args.title)
    print(f"[ok] Dashboard written to {out}")
    return 0


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="GitHub SEO Audit & Auto-Fix Agent")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("audit", help="Audit a URL (or every target in the config) and write reports")
    p.add_argument("--url", help="Target URL; omit to audit every target in --config")
    p.add_argument("--config", default=DEFAULT_CONFIG, help="JSON config listing targets")
    p.add_argument("--max-pages", type=int, default=5, help="Max internal pages to crawl")
    p.add_argument("--render-js", action="store_true", help="Render JavaScript SPAs with Playwright")
    p.add_argument("--cwv", action="store_true", help="Fetch Core Web Vitals via Google PageSpeed Insights")
    p.add_argument("--output-dir", default="seo_reports", help="Directory to write report files")
    p.add_argument("--fail-under", type=int, default=0, help="Exit non-zero if any score is below this")
    p.set_defaults(func=cmd_audit)

    p = sub.add_parser("fix", help="Auto-fix missing SEO features in files/folders")
    p.add_argument("--path", required=True, help="File or directory path to fix")
    p.add_argument("--base-url", default="", help="Canonical base URL")
    p.add_argument("--generate-robots-sitemap", action="store_true", help="Generate robots.txt and sitemap.xml if missing")
    p.add_argument("--use-ai", action="store_true", help="Use GEMINI_API_KEY or OPENAI_API_KEY for titles/descriptions")
    p.add_argument("--report-out", default="seo_reports/fix_summary.md", help="Output path for fix summary Markdown")
    p.set_defaults(func=cmd_fix)

    p = sub.add_parser("send-report", help="Send reports via GitHub Issue / Email / Webhook")
    p.add_argument("--reports-dir", default="seo_reports", help="Directory produced by `audit`")
    p.add_argument("--history-dir", default="", help="History directory (for score deltas)")
    p.add_argument("--dashboard-url", default="", help="GitHub Pages base URL to link to")
    p.set_defaults(func=cmd_send)

    p = sub.add_parser("save-history", help="Store this run's JSON reports in the history directory")
    p.add_argument("--reports-dir", default="seo_reports")
    p.add_argument("--history-dir", required=True)
    p.add_argument("--limit", type=int, default=None, help="Runs to keep per target (0 = unlimited; default: config history_limit)")
    p.add_argument("--config", default=DEFAULT_CONFIG)
    p.set_defaults(func=cmd_save_history)

    p = sub.add_parser("build-site", help="Build the static GitHub Pages dashboard from history")
    p.add_argument("--history-dir", required=True)
    p.add_argument("--out", default="site")
    p.add_argument("--repo", default="", help="owner/repo, for the 'Run a new audit' button")
    p.add_argument("--title", default="SEO Audit Dashboard")
    p.set_defaults(func=cmd_build_site)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
