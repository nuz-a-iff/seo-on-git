from seo_auditor import (
    analyze_html,
    canonical_key,
    render_html_report,
    render_markdown_report,
    report_from_dict,
    report_to_dict,
    slugify,
    SiteAuditReport,
)

GOOD_HTML = """<!DOCTYPE html>
<html lang="en"><head>
<meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>A perfectly sized page title for testing SEO</title>
<meta name="description" content="{desc}">
<link rel="canonical" href="https://example.com/">
<link rel="icon" href="/favicon.ico">
<meta property="og:title" content="t"><meta property="og:description" content="d">
<meta property="og:image" content="https://example.com/i.png"><meta property="og:url" content="https://example.com/">
<meta name="twitter:card" content="summary"><meta name="twitter:title" content="t"><meta name="twitter:description" content="d">
<script type="application/ld+json">{{"@context":"https://schema.org","@type":"WebPage","name":"x"}}</script>
</head><body><h1>Heading</h1><h2>Sub</h2>
<img src="/a.png" alt="A" width="10" height="10">
<a href="/about">About our company</a>
<p>{body}</p></body></html>""".format(desc="d" * 130, body="word " * 320)

SECURE_HEADERS = {
    "Strict-Transport-Security": "max-age=1",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'self'",
    "Referrer-Policy": "no-referrer",
}


def statuses(page):
    return {c.name: c.status for c in page.checks}


def test_good_page_passes_everything():
    page, internal, all_links = analyze_html(GOOD_HTML, "https://example.com/", headers=SECURE_HEADERS)
    bad = {k: v for k, v in statuses(page).items() if v != "PASS"}
    assert bad == {}
    assert page.score == 100
    assert internal == ["https://example.com/about"]
    assert page.content_hash


def test_empty_page_reports_missing_features():
    page, _, _ = analyze_html("<html><body><img src='x.png'></body></html>", "https://example.com/")
    s = statuses(page)
    for name in ("Title Tag", "Meta Description", "Canonical URL", "Mobile Viewport",
                 "HTML lang & hreflang", "Heading Hierarchy (H1-H6)", "Image Alt Attributes",
                 "Open Graph Tags", "Twitter Card Tags", "Structured Data (JSON-LD)"):
        assert s[name] == "MISSING", name
    assert s["Image Dimensions & Lazy-Loading"] == "WARN"
    assert page.score < 40


def test_mixed_content_detected():
    html = '<html lang="en"><head><script src="http://cdn.example.com/x.js"></script></head><body></body></html>'
    page, _, _ = analyze_html(html, "https://example.com/")
    assert statuses(page)["Mixed Content"] == "MISSING"


def test_generic_and_empty_anchor_text():
    html = '<html><body><a href="/a">click here</a><a href="/b"><svg></svg></a></body></html>'
    page, _, _ = analyze_html(html, "https://example.com/")
    check = next(c for c in page.checks if c.name == "Anchor Text Quality")
    assert check.status == "WARN"
    assert "generic" in check.details and "no accessible text" in check.details


def test_security_headers_warn():
    page, _, _ = analyze_html(GOOD_HTML, "https://example.com/", headers={"Content-Type": "text/html"})
    assert statuses(page)["Security Headers"] == "WARN"


def test_heading_skip_and_noindex():
    html = '<html><head><meta name="robots" content="noindex"></head><body><h1>a</h1><h3>b</h3></body></html>'
    page, _, _ = analyze_html(html, "https://example.com/")
    s = statuses(page)
    assert s["Heading Hierarchy (H1-H6)"] == "WARN"
    assert s["Indexability (Robots Meta)"] == "WARN"


def test_nofollow_links_not_crawled():
    html = '<html><body><a href="/x" rel="nofollow">x page</a><a href="https://other.com/">other site</a></body></html>'
    _, internal, all_links = analyze_html(html, "https://example.com/")
    assert internal == []
    assert set(all_links) == {"https://example.com/x", "https://other.com/"}


def test_helpers():
    assert slugify("https://Example.com/blog/") == "example-com-blog"
    assert slugify("example.com") == "example-com"
    assert canonical_key("https://EXAMPLE.com/a/#top") == canonical_key("https://example.com/a")


def test_report_roundtrip_and_rendering():
    page, _, _ = analyze_html(GOOD_HTML.replace("Heading", "<script>x</script>"), "https://example.com/")
    report = SiteAuditReport("https://example.com/", 1, 90, True, "ok", False, "missing",
                             generated_at="2026-01-01T00:00:00Z", pages=[page],
                             duplicate_titles={"T": ["https://example.com/a", "https://example.com/b"]})
    data = report_to_dict(report)
    assert data["slug"] == "example-com"
    restored = report_from_dict(data)
    assert restored.pages[0].checks[0].name == page.checks[0].name
    md = render_markdown_report(restored, dashboard_url="https://x.github.io/r/example-com/")
    assert "Duplicate Title" in md and "sitemap.xml" in md and "Dashboard" in md
    html = render_html_report(restored)
    assert "<script>x</script>" not in html  # escaped
