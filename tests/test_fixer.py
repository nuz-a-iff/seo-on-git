from pathlib import Path

from seo_auditor import analyze_html
from seo_fixer import fix_html_content, fix_jsx_tsx_content, fix_markdown_content, fix_path


def test_fix_html_adds_core_tags():
    html = "<html><body><p>" + "Some meaningful paragraph text for the description. " * 3 + "</p><img src='/team-photo.jpg'></body></html>"
    fixed, fixes = fix_html_content(html, Path("about-us.html"), base_url="https://example.com")
    assert fixes
    page, _, _ = analyze_html(fixed, "https://example.com/about-us.html")
    s = {c.name: c.status for c in page.checks}
    for name in ("Title Tag", "Meta Description", "Canonical URL", "Mobile Viewport", "HTML lang & hreflang",
                 "Image Alt Attributes", "Twitter Card Tags", "Structured Data (JSON-LD)"):
        assert s[name] != "MISSING", name
    assert 'alt="Team Photo"' in fixed


def test_fix_markdown_frontmatter_escapes_quotes():
    md, fixes = fix_markdown_content('# Say "hi"\n\n![](img/cat.png)\n', Path("x.md"))
    assert md.startswith("---\ntitle: \"Say \\\"hi\\\"\"")
    assert "![Cat](img/cat.png)" in md
    assert len(fixes) == 2


def test_fix_markdown_respects_crlf_frontmatter():
    md, fixes = fix_markdown_content("---\r\ntitle: x\r\n---\r\nbody", Path("x.md"))
    assert fixes == []


def test_fix_tsx_injects_metadata_and_alt():
    code = 'export default function Page() { return <img src="/hero-banner.png" /> }\n'
    out, fixes = fix_jsx_tsx_content(code, Path("app/pricing/page.tsx"), base_url="https://example.com")
    assert "export const metadata: Metadata" in out
    assert 'alt="Hero Banner"' in out
    assert len(fixes) == 2


def test_fix_tsx_skips_client_components():
    code = "'use client'\nexport default function Page() { return null }\n"
    out, fixes = fix_jsx_tsx_content(code, Path("page.tsx"))
    assert out == code and fixes == []


def test_fix_path_generates_robots_and_sitemap(tmp_path):
    (tmp_path / "index.html").write_text("<html><body><h1>Home</h1></body></html>", encoding="utf-8")
    results = fix_path(tmp_path, base_url="https://example.com", generate_site_files=True)
    assert (tmp_path / "robots.txt").read_text(encoding="utf-8").strip().endswith("https://example.com/sitemap.xml")
    assert "<loc>https://example.com/</loc>" in (tmp_path / "sitemap.xml").read_text(encoding="utf-8")
    assert any(r.modified for r in results)
