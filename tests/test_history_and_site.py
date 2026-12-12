import json

from history import load_history, previous_run, save_report
from report_sender import run_summary
from seo_auditor import SiteAuditReport, analyze_html, report_to_dict
from site_builder import build_site, svg_trend


def make_report(score: int, ts: str, html: str = "<html><body><h1>x</h1></body></html>") -> dict:
    page, _, _ = analyze_html(html, "https://example.com/")
    r = SiteAuditReport("https://example.com/", 1, score, True, "ok", True, "ok", generated_at=ts, pages=[page])
    return report_to_dict(r)


def test_save_prune_and_previous(tmp_path):
    for i, score in enumerate([50, 60, 70]):
        save_report(tmp_path, make_report(score, f"2026-01-0{i + 1}T00:00:00Z"), limit=2)
    runs = load_history(tmp_path)["example-com"]
    assert [r["overall_score"] for r in runs] == [60, 70]
    prev = previous_run(tmp_path, "example-com", before="2026-01-03T00:00:00Z")
    assert prev["overall_score"] == 60


def test_run_summary_delta_and_resolved():
    before = make_report(40, "2026-01-01T00:00:00Z")
    after = make_report(55, "2026-01-02T00:00:00Z", html='<html lang="en"><body><h1>x</h1></body></html>')
    text = run_summary(after, before, "https://x.github.io/r/example-com/")
    assert "+15" in text
    assert "Resolved: HTML lang & hreflang" in text
    assert "Dashboard" in text


def test_build_site(tmp_path):
    hist = tmp_path / "history"
    save_report(hist, make_report(50, "2026-01-01T00:00:00Z"))
    save_report(hist, make_report(80, "2026-01-02T00:00:00Z"))
    out = build_site(hist, tmp_path / "site", repo="me/repo")
    index = (out / "index.html").read_text(encoding="utf-8")
    assert "https://example.com/" in index and "+30" in index
    assert "https://github.com/me/repo/actions/workflows/seo-agent.yml" in index
    assert (out / "example-com" / "index.html").exists()
    assert (out / "example-com" / "latest.html").exists()
    assert (out / "example-com" / "20260101T000000Z.html").exists()
    assert (out / ".nojekyll").exists()
    summary = json.loads((out / "data" / "summary.json").read_text(encoding="utf-8"))
    assert summary[0]["score"] == 80 and summary[0]["previous_score"] == 50


def test_build_site_empty(tmp_path):
    out = build_site(tmp_path / "missing", tmp_path / "site")
    assert "No audits recorded yet" in (out / "index.html").read_text(encoding="utf-8")


def test_svg_trend():
    assert svg_trend([]) == ""
    svg = svg_trend([10, 90], ["a", "b"])
    assert svg.startswith("<svg") and "polyline" in svg
