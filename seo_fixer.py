"""
SEO Fixer v2 — Automatically repairs missing SEO features in uploaded or repository
HTML, Markdown, and Next.js/React JSX/TSX files, with optional AI-generated copy
(Gemini / OpenAI) and automatic robots.txt & sitemap.xml generation.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup


@dataclass
class FileFixResult:
    file_path: str
    modified: bool
    fixes_applied: List[str] = field(default_factory=list)


def _humanize_filename(path: Path) -> str:
    stem = path.stem
    if stem.lower() in ("index", "home", "page", "app", "layout"):
        stem = path.parent.name or "Home"
    cleaned = re.sub(r"[-_]+", " ", stem).strip()
    return cleaned.title() if cleaned else "Untitled Page"


def _generate_ai_seo_copy(raw_text: str, fallback_title: str) -> Optional[Tuple[str, str]]:
    """
    Optionally generates a 50-60 char title and 140-155 char meta description
    using GEMINI_API_KEY or OPENAI_API_KEY if configured in environment.
    """
    excerpt = " ".join(raw_text.split())[:1500]
    prompt = (
        "Return ONLY valid JSON with keys 'title' (35-60 chars) and 'description' (120-155 chars) "
        f"for this webpage content (fallback title: {fallback_title}):\n\n{excerpt}"
    )

    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    if gemini_key:
        try:
            r = requests.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={gemini_key}",
                json={"contents": [{"parts": [{"text": prompt}]}]},
                timeout=15,
            )
            if r.status_code == 200:
                txt = r.json()["candidates"][0]["content"]["parts"][0]["text"]
                match = re.search(r"\{.*\}", txt, flags=re.DOTALL)
                if match:
                    data = json.loads(match.group(0))
                    return str(data["title"])[:65], str(data["description"])[:160]
        except Exception:
            pass

    openai_key = os.getenv("OPENAI_API_KEY", "").strip()
    if openai_key:
        try:
            r = requests.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {openai_key}"},
                json={
                    "model": "gpt-4o-mini",
                    "messages": [{"role": "user", "content": prompt}],
                    "response_format": {"type": "json_object"},
                },
                timeout=15,
            )
            if r.status_code == 200:
                data = json.loads(r.json()["choices"][0]["message"]["content"])
                return str(data["title"])[:65], str(data["description"])[:160]
        except Exception:
            pass

    return None


def _infer_description(soup: BeautifulSoup, fallback_title: str) -> str:
    for p in soup.find_all("p"):
        text = " ".join(p.get_text(" ", strip=True).split())
        if len(text) >= 40:
            return (text[:152].rstrip() + "...") if len(text) > 155 else text
    return f"Learn more about {fallback_title}."


def _ensure_meta(soup: BeautifulSoup, head, attr_name: str, attr_value: str, content: str) -> bool:
    existing = head.find("meta", attrs={attr_name: lambda v: v and v.lower() == attr_value.lower()})
    if existing and (existing.get("content") or "").strip():
        return False
    if existing:
        existing["content"] = content
    else:
        tag = soup.new_tag("meta", attrs={attr_name: attr_value, "content": content})
        head.append(tag)
    return True


def fix_html_content(html: str, file_path: Path, base_url: str = "", use_ai: bool = False) -> tuple[str, List[str]]:
    soup = BeautifulSoup(html, "lxml")
    fixes: List[str] = []

    html_tag = soup.find("html")
    if not html_tag:
        new_soup = BeautifulSoup("<!DOCTYPE html><html lang='en'><head></head><body></body></html>", "lxml")
        new_soup.body.append(soup)
        soup = new_soup
        html_tag = soup.find("html")
        fixes.append("Wrapped HTML fragment in full HTML5 document with lang='en'")

    if not html_tag.get("lang"):
        html_tag["lang"] = "en"
        fixes.append("Added lang='en' to <html>")

    head = soup.find("head")
    if not head:
        head = soup.new_tag("head")
        html_tag.insert(0, head)
        fixes.append("Created missing <head> element")

    if not head.find("meta", attrs={"charset": True}):
        head.insert(0, soup.new_tag("meta", charset="UTF-8"))
        fixes.append("Added <meta charset='UTF-8'>")

    if _ensure_meta(soup, head, "name", "viewport", "width=device-width, initial-scale=1.0"):
        fixes.append("Added responsive viewport meta tag")

    h1_tag = soup.find("h1")
    h1_text = h1_tag.get_text(" ", strip=True) if h1_tag else ""
    title_tag = head.find("title")
    title_text = title_tag.get_text(" ", strip=True) if title_tag else ""
    desc_tag = head.find("meta", attrs={"name": lambda v: v and v.lower() == "description"})
    desc_text = (desc_tag.get("content") or "").strip() if desc_tag else ""

    ai_pair = None
    if use_ai and (not title_text or not desc_text):
        ai_pair = _generate_ai_seo_copy(soup.get_text(" ", strip=True), h1_text or _humanize_filename(file_path))

    if not title_text:
        title_text = ai_pair[0] if ai_pair else (h1_text or _humanize_filename(file_path))
        if title_tag:
            title_tag.string = title_text
        else:
            t = soup.new_tag("title")
            t.string = title_text
            head.append(t)
        fixes.append(f"Added <title>: '{title_text}'" + (" (AI-generated)" if ai_pair else ""))

    if not desc_text:
        desc_text = ai_pair[1] if ai_pair else _infer_description(soup, title_text)
        _ensure_meta(soup, head, "name", "description", desc_text)
        fixes.append("Added <meta name='description'>" + (" (AI-generated)" if ai_pair else ""))

    page_url = ""
    if base_url:
        rel_name = "" if file_path.name.lower() == "index.html" else file_path.name
        page_url = urljoin(base_url.rstrip("/") + "/", rel_name)
        canonical = head.find("link", attrs={"rel": lambda v: v and "canonical" in (v if isinstance(v, list) else [v])})
        if not canonical or not canonical.get("href"):
            if canonical:
                canonical["href"] = page_url
            else:
                head.append(soup.new_tag("link", rel="canonical", href=page_url))
            fixes.append(f"Added canonical link: {page_url}")

    og_added = []
    if _ensure_meta(soup, head, "property", "og:title", title_text):
        og_added.append("og:title")
    if _ensure_meta(soup, head, "property", "og:description", desc_text):
        og_added.append("og:description")
    if _ensure_meta(soup, head, "property", "og:type", "website"):
        og_added.append("og:type")
    if page_url and _ensure_meta(soup, head, "property", "og:url", page_url):
        og_added.append("og:url")
    if og_added:
        fixes.append(f"Added Open Graph tags: {', '.join(og_added)}")

    tw_added = []
    if _ensure_meta(soup, head, "name", "twitter:card", "summary_large_image"):
        tw_added.append("twitter:card")
    if _ensure_meta(soup, head, "name", "twitter:title", title_text):
        tw_added.append("twitter:title")
    if _ensure_meta(soup, head, "name", "twitter:description", desc_text):
        tw_added.append("twitter:description")
    if tw_added:
        fixes.append(f"Added Twitter Card tags: {', '.join(tw_added)}")

    if not head.find("script", attrs={"type": "application/ld+json"}) and not soup.find("script", attrs={"type": "application/ld+json"}):
        ld_data = {
            "@context": "https://schema.org",
            "@type": "WebPage",
            "name": title_text,
            "description": desc_text,
        }
        if page_url:
            ld_data["url"] = page_url
        sc = soup.new_tag("script", type="application/ld+json")
        sc.string = json.dumps(ld_data, indent=2)
        head.append(sc)
        fixes.append("Added Schema.org JSON-LD WebPage structured data")

    body = soup.find("body")
    if body and not soup.find("h1"):
        new_h1 = soup.new_tag("h1")
        new_h1.string = title_text
        body.insert(0, new_h1)
        fixes.append(f"Added missing <h1> heading: '{title_text}'")

    fixed_alts = 0
    for img in soup.find_all("img"):
        if not (img.get("alt") or "").strip():
            src = img.get("src", "image")
            img["alt"] = _humanize_filename(Path(src.split("?")[0]))
            fixed_alts += 1
    if fixed_alts:
        fixes.append(f"Added descriptive alt text to {fixed_alts} <img> element(s)")

    if not fixes:
        return html, []

    formatted = soup.prettify()
    if not formatted.lstrip().lower().startswith("<!doctype"):
        formatted = "<!DOCTYPE html>\n" + formatted
    return formatted, fixes


def fix_markdown_content(md_text: str, file_path: Path, base_url: str = "") -> tuple[str, List[str]]:
    fixes: List[str] = []
    title_guess = _humanize_filename(file_path)

    h1_match = re.search(r"^#\s+(.+)$", md_text, flags=re.MULTILINE)
    if h1_match:
        title_guess = h1_match.group(1).strip()

    if not re.match(r"\A\s*---\r?\n", md_text):
        lines = [
            "---",
            f"title: {json.dumps(title_guess, ensure_ascii=False)}",
            f"description: {json.dumps(f'Overview and details for {title_guess}.', ensure_ascii=False)}",
        ]
        if base_url:
            lines.append(f"canonical: {json.dumps(urljoin(base_url.rstrip('/') + '/', file_path.stem))}")
        lines.extend(["---", "", md_text])
        fixes.append("Added YAML frontmatter with SEO title and description")
        md_text = "\n".join(lines)

    def _replace_empty_alt(match: re.Match) -> str:
        img_path = match.group(1)
        return f"![{_humanize_filename(Path(img_path.split('?')[0]))}]({img_path})"

    updated_md, count = re.subn(r"!\[\s*\]\(([^)]+)\)", _replace_empty_alt, md_text)
    if count > 0:
        md_text = updated_md
        fixes.append(f"Added alt text to {count} Markdown image(s)")

    return md_text, fixes


def fix_jsx_tsx_content(code: str, file_path: Path, base_url: str = "", use_ai: bool = False) -> tuple[str, List[str]]:
    fixes: List[str] = []

    def _add_alt(match: re.Match) -> str:
        tag = match.group(0)
        if re.search(r"\balt\s*=", tag):
            return tag
        src_match = re.search(r"""src\s*=\s*["']([^"']+)["']""", tag)
        alt_text = _humanize_filename(Path(src_match.group(1))) if src_match else "Image"
        return re.sub(r"(<(?:img|Image)\b)", rf'\1 alt="{alt_text}"', tag, count=1)

    updated_code = re.sub(r"<(?:img|Image)\b[^>]*>", _add_alt, code)
    if updated_code != code:
        fixes.append("Added missing alt attributes to <img>/<Image> JSX elements")
        code = updated_code

    # Next.js App Router metadata injection (page.tsx/jsx, layout.tsx/jsx)
    is_app_router_file = file_path.stem.lower() in ("page", "layout")
    has_metadata = bool(re.search(r"\bexport\s+(const\s+metadata|async\s+function\s+generateMetadata)\b", code))
    has_client_directive = bool(re.search(r"""^\s*['"]use client['"]""", code, flags=re.MULTILINE))

    if is_app_router_file and not has_metadata and not has_client_directive:
        title_guess = _humanize_filename(file_path)
        desc_guess = f"Explore {title_guess} — updated with automated SEO metadata."
        if use_ai:
            ai_pair = _generate_ai_seo_copy(code, title_guess)
            if ai_pair:
                title_guess, desc_guess = ai_pair

        jt, jd = json.dumps(title_guess, ensure_ascii=False), json.dumps(desc_guess, ensure_ascii=False)
        canonical_line = f"  alternates: {{ canonical: {json.dumps(base_url.rstrip('/'))} }},\n" if base_url else ""
        type_import = "import type { Metadata } from 'next';\n" if file_path.suffix.lower() == ".tsx" else ""
        type_annot = ": Metadata" if file_path.suffix.lower() == ".tsx" else ""
        meta_block = (
            f"{type_import}"
            f"export const metadata{type_annot} = {{\n"
            f"  title: {jt},\n"
            f"  description: {jd},\n"
            f"{canonical_line}"
            f"  openGraph: {{\n"
            f"    title: {jt},\n"
            f"    description: {jd},\n"
            f'    type: "website",\n'
            f"  }},\n"
            f"}};\n\n"
        )
        code = meta_block + code
        fixes.append("Injected Next.js App Router `export const metadata` block")

    return code, fixes


def generate_robots_and_sitemap(target_dir: Path, base_url: str) -> List[FileFixResult]:
    results: List[FileFixResult] = []
    clean_base = (base_url or "https://example.com").rstrip("/")

    robots_path = target_dir / "robots.txt"
    if not robots_path.exists():
        robots_path.write_text(
            f"User-agent: *\nAllow: /\n\nSitemap: {clean_base}/sitemap.xml\n",
            encoding="utf-8",
        )
        results.append(FileFixResult(str(robots_path), True, ["Generated missing robots.txt with Sitemap directive"]))

    sitemap_path = target_dir / "sitemap.xml"
    if not sitemap_path.exists():
        html_files = sorted(target_dir.rglob("*.html")) + sorted(target_dir.rglob("*.htm"))
        urls = []
        for f in html_files:
            rel = f.relative_to(target_dir).as_posix()
            loc = clean_base + ("/" if rel == "index.html" else f"/{rel}")
            urls.append(f"  <url>\n    <loc>{loc}</loc>\n  </url>")
        if not urls:
            urls.append(f"  <url>\n    <loc>{clean_base}/</loc>\n  </url>")
        sitemap_content = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
            + "\n".join(urls)
            + "\n</urlset>\n"
        )
        sitemap_path.write_text(sitemap_content, encoding="utf-8")
        results.append(FileFixResult(str(sitemap_path), True, [f"Generated sitemap.xml with {len(urls)} URL(s)"]))

    return results


def fix_path(
    target_path: str | Path,
    base_url: str = "",
    generate_site_files: bool = True,
    use_ai: bool = False,
) -> List[FileFixResult]:
    path = Path(target_path)
    results: List[FileFixResult] = []

    if path.is_file():
        files = [path]
        root_dir = path.parent
    elif path.is_dir():
        files = sorted(
            [p for p in path.rglob("*") if p.is_file() and p.suffix.lower() in (".html", ".htm", ".md", ".jsx", ".tsx")]
        )
        root_dir = path
    else:
        return results

    for f in files:
        content = f.read_text(encoding="utf-8", errors="replace")
        ext = f.suffix.lower()
        if ext in (".html", ".htm"):
            updated, fixes = fix_html_content(content, f, base_url=base_url, use_ai=use_ai)
        elif ext == ".md":
            updated, fixes = fix_markdown_content(content, f, base_url=base_url)
        elif ext in (".jsx", ".tsx"):
            updated, fixes = fix_jsx_tsx_content(content, f, base_url=base_url, use_ai=use_ai)
        else:
            continue

        if fixes:
            f.write_text(updated, encoding="utf-8")
            results.append(FileFixResult(str(f), True, fixes))
        else:
            results.append(FileFixResult(str(f), False, ["Already SEO compliant"]))

    if generate_site_files and path.is_dir():
        results.extend(generate_robots_and_sitemap(root_dir, base_url))

    return results


def render_fix_summary(results: List[FileFixResult]) -> str:
    lines = ["# SEO Agent Auto-Fix Summary", ""]
    modified_count = sum(1 for r in results if r.modified)
    lines.append(f"- **Files Scanned:** {len(results)}")
    lines.append(f"- **Files Updated/Created:** {modified_count}")
    lines.append("")
    for r in results:
        status = "✅ Fixed" if r.modified else "ℹ️ No changes needed"
        lines.append(f"### `{r.file_path}` ({status})")
        for fix in r.fixes_applied:
            lines.append(f"- {fix}")
        lines.append("")
    return "\n".join(lines)
