"""
Static GitHub Pages dashboard builder.

Reads the audit history (history/<slug>/<stamp>.json) and writes a fully static
site — no external JS/CSS — with:
  index.html               overview card per audited target (score, delta, sparkline)
  <slug>/index.html        score trend chart, run history table, latest open issues
  <slug>/<stamp>.html      full report for each stored run
  <slug>/latest.html       copy of the newest report
  data/summary.json        machine-readable summary of the latest runs
"""

from __future__ import annotations

import html as html_lib
import json
from pathlib import Path
from typing import Any, Dict, List, Sequence

from history import load_history
from seo_auditor import REPORT_CSS, all_missing_features, render_html_report, report_from_dict, score_class

e = html_lib.escape


def svg_trend(scores: Sequence[int], labels: Sequence[str] = (), width: int = 720, height: int = 220,
              compact: bool = False) -> str:
    """Inline SVG line chart for scores in the 0–100 range."""
    if not scores:
        return ""
    pad_l, pad_r, pad_t, pad_b = (2, 2, 4, 4) if compact else (34, 12, 12, 26)
    w, h = width - pad_l - pad_r, height - pad_t - pad_b
    n = len(scores)

    def x(i: int) -> float:
        return pad_l + (w / 2 if n == 1 else i * w / (n - 1))

    def y(v: float) -> float:
        return pad_t + h - (max(0, min(100, v)) / 100) * h

    pts = " ".join(f"{x(i):.1f},{y(s):.1f}" for i, s in enumerate(scores))
    parts = [f'<svg viewBox="0 0 {width} {height}" width="100%" role="img" '
             f'aria-label="Score trend, latest {scores[-1]}" preserveAspectRatio="none">']
    if not compact:
        for g in (0, 50, 90, 100):
            parts.append(f'<line x1="{pad_l}" x2="{width - pad_r}" y1="{y(g):.1f}" y2="{y(g):.1f}" '
                         f'stroke="currentColor" stroke-opacity=".12"/>')
            parts.append(f'<text x="{pad_l - 6}" y="{y(g) + 4:.1f}" text-anchor="end">{g}</text>')
        if labels:
            step = max(1, n // 6)
            for i in range(0, n, step):
                parts.append(f'<text x="{x(i):.1f}" y="{height - 6}" text-anchor="middle">{e(labels[i][:10])}</text>')
    parts.append(f'<polyline fill="none" stroke="var(--accent)" stroke-width="{2 if compact else 2.5}" '
                 f'stroke-linejoin="round" points="{pts}"/>')
    if not compact:
        for i, s in enumerate(scores):
            title = e(f"{labels[i] if labels else i}: {s}")
            parts.append(f'<circle cx="{x(i):.1f}" cy="{y(s):.1f}" r="3.5" fill="var(--accent)"><title>{title}</title></circle>')
    parts.append("</svg>")
    return "".join(parts)


def _page(title: str, body: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <meta name="robots" content="noindex" />
  <title>{e(title)}</title>
  <style>{REPORT_CSS}</style>
</head>
<body><main>
{body}
</main></body>
</html>"""


def _delta_html(runs: List[Dict[str, Any]]) -> str:
    if len(runs) < 2:
        return "<span class='muted'>first run</span>"
    d = runs[-1]["overall_score"] - runs[-2]["overall_score"]
    cls = "PASS" if d > 0 else "MISSING" if d < 0 else "muted"
    return f"<span class='{cls}'>{'+' if d >= 0 else ''}{d}</span> <span class='muted'>since last run</span>"


def _run_button(repo: str, workflow_file: str) -> str:
    if not repo:
        return ""
    url = f"https://github.com/{repo}/actions/workflows/{workflow_file}"
    return f"<a class='btn' href='{e(url)}'>Run a new audit ▶</a>"


def build_site(history_dir: str | Path, out_dir: str | Path, repo: str = "",
               workflow_file: str = "seo-agent.yml", title: str = "SEO Audit Dashboard") -> Path:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / ".nojekyll").write_text("", encoding="utf-8")
    history = load_history(history_dir)

    cards: List[str] = []
    summary: List[Dict[str, Any]] = []
    for slug, runs in sorted(history.items(), key=lambda kv: kv[1][-1]["overall_score"]):
        latest = runs[-1]
        scores = [r["overall_score"] for r in runs]
        dates = [r.get("generated_at", r["_stamp"]) for r in runs]
        counts = latest.get("issue_counts", {})
        tdir = out / slug
        tdir.mkdir(parents=True, exist_ok=True)

        # Per-run report pages
        for r in runs:
            report = report_from_dict(r)
            (tdir / f"{r['_stamp']}.html").write_text(render_html_report(report, back_href="index.html"), encoding="utf-8")
        (tdir / "latest.html").write_text((tdir / f"{latest['_stamp']}.html").read_text(encoding="utf-8"), encoding="utf-8")

        # Target page
        rows = "".join(
            f"<tr><td><a href='{e(r['_stamp'])}.html'>{e(r.get('generated_at', r['_stamp']))}</a></td>"
            f"<td class='{score_class(r['overall_score'])}'><strong>{r['overall_score']}</strong></td>"
            f"<td>{r.get('pages_audited', 0)}</td>"
            f"<td class='PASS'>{r.get('issue_counts', {}).get('PASS', 0)}</td>"
            f"<td class='WARN'>{r.get('issue_counts', {}).get('WARN', 0)}</td>"
            f"<td class='MISSING'>{r.get('issue_counts', {}).get('MISSING', 0)}</td></tr>"
            for r in reversed(runs)
        )
        missing = all_missing_features(report_from_dict(latest))
        missing_html = ("<ul class='issues'>" + "".join(f"<li class='MISSING'>{e(m)}</li>" for m in missing) + "</ul>"
                        if missing else "<p class='PASS'>No critical SEO features missing.</p>")
        target_body = f"""
<nav><a href="../index.html">← All sites</a></nav>
<h1>{e(latest['target_url'])}</h1>
<p class="muted">{len(runs)} recorded run(s) · latest {e(dates[-1])}</p>
<div class="grid">
  <div class="card"><h3>Latest score</h3><div class="big {score_class(scores[-1])}">{scores[-1]}</div>{_delta_html(runs)}</div>
  <div class="card"><h3>Best / worst</h3><div class="big">{max(scores)} <span class="muted">/ {min(scores)}</span></div></div>
  <div class="card"><h3>Latest checks</h3><div><span class="PASS">{counts.get('PASS', 0)} pass</span> ·
    <span class="WARN">{counts.get('WARN', 0)} warn</span> · <span class="MISSING">{counts.get('MISSING', 0)} missing</span></div>
    <p><a href="latest.html">Open latest full report →</a></p></div>
</div>
<h2>Score trend</h2>
<div class="card">{svg_trend(scores, dates)}</div>
<h2>Open issues in latest run</h2>
<div class="card">{missing_html}</div>
<h2>Run history</h2>
<table><thead><tr><th>Run (UTC)</th><th>Score</th><th>Pages</th><th>Pass</th><th>Warn</th><th>Missing</th></tr></thead>
<tbody>{rows}</tbody></table>
"""
        (tdir / "index.html").write_text(_page(f"SEO history - {latest['target_url']}", target_body), encoding="utf-8")

        cards.append(f"""
<a class="card" href="{e(slug)}/index.html" style="text-decoration:none;color:inherit">
  <h3 style="word-break:break-all">{e(latest['target_url'])}</h3>
  <div class="big {score_class(scores[-1])}">{scores[-1]}<span class="muted" style="font-size:1rem"> / 100</span></div>
  <div>{_delta_html(runs)}</div>
  <div style="height:48px;margin:8px 0">{svg_trend(scores, width=240, height=48, compact=True)}</div>
  <div class="muted">{len(runs)} run(s) · {e(dates[-1])}</div>
  <div><span class="PASS">{counts.get('PASS', 0)}</span> · <span class="WARN">{counts.get('WARN', 0)}</span> ·
       <span class="MISSING">{counts.get('MISSING', 0)}</span></div>
</a>""")
        summary.append({
            "slug": slug,
            "target_url": latest["target_url"],
            "score": scores[-1],
            "previous_score": scores[-2] if len(scores) > 1 else None,
            "generated_at": dates[-1],
            "runs": len(runs),
            "issue_counts": counts,
            "missing_features": missing,
            "report": f"{slug}/latest.html",
        })

    if cards:
        content = f"<div class='grid'>{''.join(cards)}</div>"
    else:
        content = ("<div class='card'><h3>No audits recorded yet</h3>"
                   "<p>Add targets to <code>seo-agent.config.json</code> or run the workflow with a "
                   "<code>target_url</code>. Results appear here after the first run.</p></div>")

    index_body = f"""
<h1>{e(title)}</h1>
<p class="muted">{len(history)} site(s) tracked · sorted by lowest score first</p>
<p>{_run_button(repo, workflow_file)}</p>
{content}
<p class="muted" style="margin-top:32px">Generated by the GitHub SEO Agent · <a href="data/summary.json">summary.json</a></p>
"""
    (out / "index.html").write_text(_page(title, index_body), encoding="utf-8")
    (out / "data").mkdir(exist_ok=True)
    (out / "data" / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    return out
