"""
SEO Auditor v3 — Crawls a target URL (respecting robots.txt, seeded from the
XML sitemap, optional JS rendering via Playwright and Core Web Vitals via
PageSpeed Insights) and audits technical, on-page, indexability, security,
accessibility, link-health, duplicate-content, social, and JSON-LD signals.
"""

from __future__ import annotations

import hashlib
import html as html_lib
import json
import os
import re
import time
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import urldefrag, urljoin, urlparse
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup

USER_AGENT = "GitHub-SEO-Agent/3.0 (+https://github.com)"
DEFAULT_HEADERS = {"User-Agent": USER_AGENT}

GENERIC_ANCHORS = {
    "click here", "here", "read more", "more", "learn more", "link", "this",
    "this link", "go", "continue", "details", "more info", "click",
}

STATUS_ICON = {"PASS": "✅ PASS", "WARN": "⚠️ WARN", "MISSING": "❌ MISSING"}
STATUS_POINTS = {"PASS": 1.0, "WARN": 0.5, "MISSING": 0.0}


# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #
@dataclass
class CheckResult:
    name: str
    status: str  # "PASS", "WARN", "MISSING"
    details: str
    recommendation: str = ""


@dataclass
class PageAudit:
    url: str
    status_code: int
    load_time_ms: int
    word_count: int
    score: int
    title_text: str = ""
    meta_description: str = ""
    content_hash: str = ""
    checks: List[CheckResult] = field(default_factory=list)
    missing_features: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)


@dataclass
class SiteAuditReport:
    target_url: str
    pages_audited: int
    overall_score: int
    has_robots_txt: bool
    robots_details: str
    has_sitemap_xml: bool
    sitemap_details: str
    generated_at: str = ""
    duplicate_titles: Dict[str, List[str]] = field(default_factory=dict)
    duplicate_descriptions: Dict[str, List[str]] = field(default_factory=dict)
    duplicate_content: Dict[str, List[str]] = field(default_factory=dict)
    pages_not_in_sitemap: List[str] = field(default_factory=list)
    blocked_by_robots: List[str] = field(default_factory=list)
    core_web_vitals: Dict[str, str] = field(default_factory=dict)
    pages: List[PageAudit] = field(default_factory=list)

    @property
    def slug(self) -> str:
        return slugify(self.target_url)

    def issue_counts(self) -> Dict[str, int]:
        counts = {"PASS": 0, "WARN": 0, "MISSING": 0}
        for p in self.pages:
            for c in p.checks:
                counts[c.status] = counts.get(c.status, 0) + 1
        return counts


@dataclass
class SiteFiles:
    has_robots: bool
    robots_details: str
    robots_parser: Optional[RobotFileParser]
    has_sitemap: bool
    sitemap_details: str
    sitemap_urls: List[str]


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def slugify(url: str) -> str:
    p = urlparse(_normalize_url(url))
    raw = f"{p.netloc}{p.path}".lower().rstrip("/")
    return re.sub(r"[^a-z0-9]+", "-", raw).strip("-") or "site"


def _normalize_url(url: str) -> str:
    url = url.strip()
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    return url


def canonical_key(url: str) -> str:
    """Comparable form of a URL: no fragment, lower-case host, no trailing slash."""
    url, _ = urldefrag(url)
    p = urlparse(url)
    path = p.path.rstrip("/") or "/"
    query = f"?{p.query}" if p.query else ""
    return f"{p.scheme.lower()}://{p.netloc.lower()}{path}{query}"


def _score(checks: List[CheckResult]) -> int:
    if not checks:
        return 0
    return int(round(sum(STATUS_POINTS.get(c.status, 0) for c in checks) / len(checks) * 100))


def _rel_has(tag, value: str) -> bool:
    rel = tag.get("rel") or []
    if isinstance(rel, str):
        rel = rel.split()
    return value in [r.lower() for r in rel]


def _meta(soup: BeautifulSoup, key: str, attr: str = "name"):
    return soup.find("meta", attrs={attr: lambda v: v and v.lower() == key})


# --------------------------------------------------------------------------- #
# Network
# --------------------------------------------------------------------------- #
def _fetch_page_html(
    url: str, timeout: int = 12, render_js: bool = False
) -> Tuple[int, str, str, Dict[str, str], int, int]:
    """
    Returns (status_code, final_url, html, headers_lower, elapsed_ms, redirect_hops).
    If render_js=True and playwright is installed, uses headless Chromium to render SPAs.
    """
    start = time.monotonic()
    if render_js:
        try:
            from playwright.sync_api import sync_playwright  # type: ignore

            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                page = browser.new_page(user_agent=USER_AGENT)
                resp = page.goto(url, wait_until="networkidle", timeout=timeout * 1000)
                html = page.content()
                status_code = resp.status if resp else 200
                final_url = page.url
                headers = {k.lower(): v for k, v in (resp.headers.items() if resp else {})}
                elapsed_ms = int((time.monotonic() - start) * 1000)
                browser.close()
                return status_code, final_url, html, headers, elapsed_ms, 0
        except Exception:
            pass  # Graceful fallback to requests if Playwright is unavailable or fails

    resp = requests.get(url, headers=DEFAULT_HEADERS, timeout=timeout, allow_redirects=True)
    elapsed_ms = int((time.monotonic() - start) * 1000)
    headers = {k.lower(): v for k, v in resp.headers.items()}
    return resp.status_code, resp.url, resp.text, headers, elapsed_ms, len(resp.history)


def _fetch_core_web_vitals(url: str, api_key: str = "") -> Dict[str, str]:
    """Fetches Core Web Vitals (LCP, CLS, TBT, Performance) via Google PageSpeed Insights API."""
    endpoint = "https://www.googleapis.com/pagespeedonline/v5/runPagespeed"
    params = {"url": url, "strategy": "mobile", "category": "performance"}
    if api_key:
        params["key"] = api_key
    try:
        r = requests.get(endpoint, params=params, timeout=60)
        if r.status_code != 200:
            return {"error": f"PSI API returned HTTP {r.status_code}"}
        data = r.json()
        result: Dict[str, str] = {}
        field_metrics = data.get("loadingExperience", {}).get("metrics", {})
        inp = field_metrics.get("INTERACTION_TO_NEXT_PAINT", {}).get("percentile")
        lh = data.get("lighthouseResult", {})
        audits = lh.get("audits", {})
        perf_score = lh.get("categories", {}).get("performance", {}).get("score")
        result["Performance Score"] = f"{int(round(perf_score * 100))}/100" if perf_score is not None else "N/A"
        result["LCP"] = audits.get("largest-contentful-paint", {}).get("displayValue", "N/A")
        result["CLS"] = audits.get("cumulative-layout-shift", {}).get("displayValue", "N/A")
        result["TBT"] = audits.get("total-blocking-time", {}).get("displayValue", "N/A")
        result["INP (field, p75)"] = f"{inp} ms" if inp is not None else "N/A (no CrUX data)"
        return result
    except Exception as exc:  # noqa: BLE001
        return {"error": f"PSI check skipped: {exc}"}


def _parse_sitemap(xml_text: str) -> Tuple[List[str], List[str]]:
    """Returns (page_locs, child_sitemap_locs)."""
    soup = BeautifulSoup(xml_text, "xml")
    if soup.find("sitemapindex"):
        return [], [loc.get_text(strip=True) for loc in soup.find_all("loc")]
    return [loc.get_text(strip=True) for loc in soup.find_all("loc")], []


def _check_site_files(base_url: str, timeout: int = 10, max_child_sitemaps: int = 5) -> SiteFiles:
    parsed = urlparse(base_url)
    root = f"{parsed.scheme}://{parsed.netloc}"

    has_robots = False
    robots_details = "robots.txt not found (HTTP 404 or unreachable)."
    robots_parser: Optional[RobotFileParser] = None
    sitemap_candidates: List[str] = []
    try:
        r = requests.get(f"{root}/robots.txt", headers=DEFAULT_HEADERS, timeout=timeout)
        if r.status_code == 200 and r.text.strip():
            has_robots = True
            robots_parser = RobotFileParser()
            robots_parser.parse(r.text.splitlines())
            sitemap_candidates = [
                line.split(":", 1)[1].strip()
                for line in r.text.splitlines()
                if line.lower().startswith("sitemap:")
            ]
            robots_details = f"Found ({len(r.text)} bytes)" + (
                f" with {len(sitemap_candidates)} Sitemap directive(s)."
                if sitemap_candidates
                else ", but missing Sitemap directive."
            )
    except requests.RequestException as exc:
        robots_details = f"Error checking robots.txt: {exc}"

    if f"{root}/sitemap.xml" not in sitemap_candidates:
        sitemap_candidates.append(f"{root}/sitemap.xml")

    has_sitemap = False
    sitemap_details = "sitemap.xml not found (HTTP 404 or unreachable)."
    sitemap_urls: List[str] = []
    for sm_url in sitemap_candidates:
        try:
            r = requests.get(sm_url, headers=DEFAULT_HEADERS, timeout=timeout)
        except requests.RequestException as exc:
            sitemap_details = f"Error checking {sm_url}: {exc}"
            continue
        low = r.text.lower()
        if r.status_code != 200 or ("<urlset" not in low and "<sitemapindex" not in low):
            continue
        has_sitemap = True
        pages, children = _parse_sitemap(r.text)
        sitemap_urls.extend(pages)
        for child in children[:max_child_sitemaps]:
            try:
                cr = requests.get(child, headers=DEFAULT_HEADERS, timeout=timeout)
                if cr.status_code == 200:
                    sitemap_urls.extend(_parse_sitemap(cr.text)[0])
            except requests.RequestException:
                pass
        index_note = f" (index with {len(children)} child sitemap(s))" if children else ""
        sitemap_details = f"Found valid XML sitemap at {sm_url}{index_note} with {len(sitemap_urls)} URL(s)."
        break

    return SiteFiles(has_robots, robots_details, robots_parser, has_sitemap, sitemap_details, sitemap_urls[:5000])


def _check_links_sample(urls: List[str], max_check: int = 15, timeout: int = 6) -> Tuple[List[str], List[str]]:
    """Checks a sample of outbound/internal links for 4xx/5xx errors and multi-hop redirect chains."""
    broken: List[str] = []
    chains: List[str] = []
    for link in list(dict.fromkeys(urls))[:max_check]:
        try:
            r = requests.head(link, headers=DEFAULT_HEADERS, timeout=timeout, allow_redirects=True)
            if r.status_code in (403, 405, 501):
                r = requests.get(link, headers=DEFAULT_HEADERS, timeout=timeout, allow_redirects=True, stream=True)
                r.close()
            if r.status_code >= 400:
                broken.append(f"{link} (HTTP {r.status_code})")
            elif len(r.history) > 1:
                chains.append(f"{link} ({len(r.history)} hops)")
        except requests.RequestException:
            broken.append(f"{link} (unreachable)")
    return broken, chains


# --------------------------------------------------------------------------- #
# Page analysis (network-free, unit-testable)
# --------------------------------------------------------------------------- #
def analyze_html(
    html: str,
    final_url: str,
    status_code: int = 200,
    headers: Optional[Dict[str, str]] = None,
    elapsed_ms: int = 0,
    redirect_hops: int = 0,
) -> Tuple[PageAudit, List[str], List[str]]:
    """Runs every on-page check. Returns (page_audit, internal_links, all_links)."""
    headers = {k.lower(): v for k, v in (headers or {}).items()}
    checks: List[CheckResult] = []
    add = checks.append
    is_https = final_url.startswith("https://")

    # 1. HTTPS, Status Code & Redirect Chains
    if status_code == 200 and is_https and redirect_hops <= 1:
        add(CheckResult("HTTPS & Status Code", "PASS", f"HTTP {status_code} over HTTPS ({redirect_hops} redirect)."))
    elif status_code == 200:
        notes = []
        if not is_https:
            notes.append("served over HTTP")
        if redirect_hops > 1:
            notes.append(f"{redirect_hops}-hop redirect chain")
        add(CheckResult("HTTPS & Status Code", "WARN", f"HTTP {status_code} ({', '.join(notes)}).",
                        "Serve directly over HTTPS with at most 1 redirect."))
    else:
        add(CheckResult("HTTPS & Status Code", "MISSING", f"Returned HTTP {status_code}.",
                        "Fix server/routing errors so indexable pages return HTTP 200."))

    soup = BeautifulSoup(html, "lxml")

    # Content text (scripts/styles stripped) for word count & duplicate detection
    text_soup = BeautifulSoup(html, "lxml")
    for t in text_soup(["script", "style", "noscript", "template"]):
        t.decompose()
    body_text = " ".join(text_soup.get_text(" ", strip=True).split())
    word_count = len(body_text.split())
    content_hash = hashlib.sha1(body_text.lower().encode("utf-8")).hexdigest()[:16] if word_count >= 50 else ""

    # 2. Indexability (meta robots & X-Robots-Tag)
    meta_robots = _meta(soup, "robots")
    robots_content = (meta_robots.get("content") or "").lower() if meta_robots else ""
    x_robots = headers.get("x-robots-tag", "").lower()
    if "noindex" in robots_content or "noindex" in x_robots:
        add(CheckResult("Indexability (Robots Meta)", "WARN",
                        f"Page has noindex directive (meta='{robots_content}', header='{x_robots}').",
                        "Remove noindex if this page should appear in search results."))
    else:
        add(CheckResult("Indexability (Robots Meta)", "PASS", "Page is indexable (no noindex directive)."))

    # 3. <html lang> & hreflang
    html_tag = soup.find("html")
    hreflangs = [lk for lk in soup.find_all("link", hreflang=True) if _rel_has(lk, "alternate")]
    if html_tag and html_tag.get("lang"):
        hl_note = f"; {len(hreflangs)} hreflang tag(s)" if hreflangs else ""
        add(CheckResult("HTML lang & hreflang", "PASS", f'lang="{html_tag.get("lang")}"{hl_note}'))
    else:
        add(CheckResult("HTML lang & hreflang", "MISSING", "Missing lang attribute on <html>.",
                        'Add lang="en" (and hreflang alternate links if multi-regional).'))

    # 4. Charset
    if soup.find("meta", charset=True) or "charset=" in headers.get("content-type", "").lower():
        add(CheckResult("Character Encoding", "PASS", "Charset declared."))
    else:
        add(CheckResult("Character Encoding", "WARN", "No charset declared in <meta> or Content-Type.",
                        'Add <meta charset="UTF-8"> as the first element in <head>.'))

    # 5. Title tag
    title_tag = soup.find("title")
    title_text = title_tag.get_text(strip=True) if title_tag else ""
    if not title_text:
        add(CheckResult("Title Tag", "MISSING", "Missing <title> tag.",
                        "Add a unique, descriptive <title> tag (30-60 characters)."))
    elif 30 <= len(title_text) <= 60:
        add(CheckResult("Title Tag", "PASS", f'"{title_text}" ({len(title_text)} chars).'))
    else:
        add(CheckResult("Title Tag", "WARN", f'"{title_text}" ({len(title_text)} chars — ideal is 30-60).',
                        "Adjust <title> length to 30-60 characters."))

    # 6. Meta Description
    desc_tag = _meta(soup, "description")
    desc_text = (desc_tag.get("content") or "").strip() if desc_tag else ""
    if not desc_text:
        add(CheckResult("Meta Description", "MISSING", "Missing <meta name='description'>.",
                        "Add a compelling meta description (120-160 characters)."))
    elif 120 <= len(desc_text) <= 160:
        add(CheckResult("Meta Description", "PASS", f"{len(desc_text)} chars."))
    else:
        add(CheckResult("Meta Description", "WARN", f"{len(desc_text)} chars (ideal is 120-160).",
                        "Refine meta description to 120-160 characters."))

    # 7. Canonical Link
    canonical = next((lk for lk in soup.find_all("link") if _rel_has(lk, "canonical")), None)
    if canonical and canonical.get("href"):
        href = urljoin(final_url, canonical["href"])
        if urlparse(href).netloc and urlparse(href).netloc != urlparse(final_url).netloc:
            add(CheckResult("Canonical URL", "WARN", f"Points to another host: {href}.",
                            "Make sure cross-domain canonicals are intentional."))
        else:
            add(CheckResult("Canonical URL", "PASS", f"Points to {href}."))
    else:
        add(CheckResult("Canonical URL", "MISSING", "Missing <link rel='canonical'>.",
                        f'Add <link rel="canonical" href="{final_url}">.'))

    # 8. Viewport Meta
    viewport = _meta(soup, "viewport")
    if viewport and viewport.get("content"):
        add(CheckResult("Mobile Viewport", "PASS", f'content="{viewport.get("content")}"'))
    else:
        add(CheckResult("Mobile Viewport", "MISSING", "Missing <meta name='viewport'>.",
                        'Add <meta name="viewport" content="width=device-width, initial-scale=1.0">.'))

    # 9. Favicon
    if any(_rel_has(lk, "icon") for lk in soup.find_all("link")):
        add(CheckResult("Favicon", "PASS", "Favicon link present."))
    else:
        add(CheckResult("Favicon", "WARN", "No <link rel='icon'> found.",
                        "Add a favicon; search engines show it next to results."))

    # 10. Heading Hierarchy (H1-H6)
    headings = [(int(t.name[1]), t.get_text(strip=True)[:60]) for t in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6"])]
    h1_list = [h for h in headings if h[0] == 1]
    skipped: List[str] = []
    prev = 0
    for lvl, _ in headings:
        if prev and lvl > prev + 1:
            skipped.append(f"H{prev}->H{lvl}")
        prev = lvl
    if len(h1_list) == 1 and not skipped:
        add(CheckResult("Heading Hierarchy (H1-H6)", "PASS", f'Single <h1> ("{h1_list[0][1]}") with clean hierarchy.'))
    elif not h1_list:
        add(CheckResult("Heading Hierarchy (H1-H6)", "MISSING", "No <h1> tag found.",
                        "Add exactly one descriptive <h1> tag and nest H2-H6 sequentially."))
    else:
        issues = []
        if len(h1_list) > 1:
            issues.append(f"{len(h1_list)} <h1> tags")
        if skipped:
            issues.append(f"skipped levels ({', '.join(skipped[:3])})")
        add(CheckResult("Heading Hierarchy (H1-H6)", "WARN", f"Issues: {', '.join(issues)}.",
                        "Use one <h1> and avoid skipping heading levels (e.g. H1 -> H3)."))

    # 11. Image Alt Attributes
    imgs = soup.find_all("img")
    missing_alt = [img.get("src", "(no-src)") for img in imgs if img.get("alt") is None]
    if not imgs:
        add(CheckResult("Image Alt Attributes", "PASS", "No <img> elements found."))
    elif not missing_alt:
        add(CheckResult("Image Alt Attributes", "PASS", f"All {len(imgs)} image(s) have an alt attribute."))
    else:
        add(CheckResult("Image Alt Attributes", "MISSING",
                        f"{len(missing_alt)} of {len(imgs)} image(s) missing alt (e.g., {', '.join(missing_alt[:3])}).",
                        'Add descriptive alt text (or alt="" for purely decorative images).'))

    # 12. Image dimensions & lazy-loading (CLS / LCP hygiene)
    if imgs:
        no_dims = [i for i in imgs if not (i.get("width") and i.get("height"))]
        no_lazy = [i for i in imgs[1:] if (i.get("loading") or "").lower() != "lazy"]
        if not no_dims and (len(imgs) <= 3 or len(no_lazy) <= len(imgs) // 2):
            add(CheckResult("Image Dimensions & Lazy-Loading", "PASS",
                            f"{len(imgs)} image(s) sized; lazy-loading used where it matters."))
        else:
            notes = []
            if no_dims:
                notes.append(f"{len(no_dims)} without width/height")
            if len(imgs) > 3 and len(no_lazy) > len(imgs) // 2:
                notes.append(f"{len(no_lazy)} below-the-fold candidates without loading=\"lazy\"")
            add(CheckResult("Image Dimensions & Lazy-Loading", "WARN", "; ".join(notes) + ".",
                            'Set width/height on images to prevent layout shift and add loading="lazy" to offscreen images.'))

    # 13. Open Graph & Twitter Card Tags
    og_required = ["og:title", "og:description", "og:image", "og:url"]
    og_missing = [p for p in og_required if not _meta(soup, p, "property")]
    if not og_missing:
        add(CheckResult("Open Graph Tags", "PASS", "All core Open Graph tags present."))
    else:
        add(CheckResult("Open Graph Tags", "MISSING", f"Missing: {', '.join(og_missing)}.",
                        "Add og:title, og:description, og:image, and og:url."))

    tw_required = ["twitter:card", "twitter:title", "twitter:description"]
    tw_missing = [n for n in tw_required if not _meta(soup, n) and not _meta(soup, n, "property")]
    if not tw_missing:
        add(CheckResult("Twitter Card Tags", "PASS", "Core Twitter Card tags present."))
    else:
        add(CheckResult("Twitter Card Tags", "MISSING", f"Missing: {', '.join(tw_missing)}.",
                        "Add twitter:card, twitter:title, and twitter:description."))

    # 14. JSON-LD Structured Data
    ld_types: List[str] = []
    invalid_ld = 0
    for sc in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            data = json.loads(sc.string or "")
        except (json.JSONDecodeError, TypeError):
            invalid_ld += 1
            continue
        items = data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []
        for item in items:
            if isinstance(item, dict) and item.get("@type"):
                t = item["@type"]
                ld_types.extend(t if isinstance(t, list) else [t])
    if ld_types and not invalid_ld:
        add(CheckResult("Structured Data (JSON-LD)", "PASS", f"Types: {', '.join(sorted(set(map(str, ld_types))))}."))
    elif ld_types:
        add(CheckResult("Structured Data (JSON-LD)", "WARN",
                        f"Types: {', '.join(sorted(set(map(str, ld_types))))}; {invalid_ld} invalid block(s).",
                        "Fix JSON syntax errors in invalid JSON-LD blocks."))
    else:
        add(CheckResult("Structured Data (JSON-LD)", "MISSING",
                        "No valid JSON-LD structured data found." + (f" ({invalid_ld} invalid block(s))" if invalid_ld else ""),
                        "Add Schema.org JSON-LD (WebPage, Article, Organization, etc.)."))

    # 15. Mixed content
    if is_https:
        insecure = []
        for tag, attr in (("img", "src"), ("script", "src"), ("iframe", "src"), ("source", "src"),
                          ("video", "src"), ("audio", "src"), ("link", "href")):
            for el in soup.find_all(tag, attrs={attr: True}):
                if tag == "link" and not (_rel_has(el, "stylesheet") or _rel_has(el, "icon") or _rel_has(el, "preload")):
                    continue
                if el[attr].strip().lower().startswith("http://"):
                    insecure.append(el[attr].strip())
        if insecure:
            add(CheckResult("Mixed Content", "MISSING",
                            f"{len(insecure)} insecure resource(s) on HTTPS page (e.g., {', '.join(insecure[:3])}).",
                            "Load every sub-resource over https://."))
        else:
            add(CheckResult("Mixed Content", "PASS", "No http:// sub-resources on HTTPS page."))

    # 16. Security headers (trust signals)
    if headers:
        sec_missing = []
        if is_https and "strict-transport-security" not in headers:
            sec_missing.append("Strict-Transport-Security")
        if "x-content-type-options" not in headers:
            sec_missing.append("X-Content-Type-Options")
        if "content-security-policy" not in headers and "x-frame-options" not in headers:
            sec_missing.append("Content-Security-Policy / X-Frame-Options")
        if "referrer-policy" not in headers:
            sec_missing.append("Referrer-Policy")
        if not sec_missing:
            add(CheckResult("Security Headers", "PASS", "HSTS, nosniff, framing and referrer policies set."))
        else:
            add(CheckResult("Security Headers", "WARN", f"Missing: {', '.join(sec_missing)}.",
                            "Add the missing HTTP security headers at the server/CDN."))

    # 17. Anchor text quality
    anchors = soup.find_all("a", href=True)
    generic, empty = [], 0
    for a in anchors:
        text = " ".join(a.get_text(" ", strip=True).split()).lower()
        label = (a.get("aria-label") or a.get("title") or "").strip()
        img_alt = any((img.get("alt") or "").strip() for img in a.find_all("img"))
        if not text and not label and not img_alt:
            empty += 1
        elif text in GENERIC_ANCHORS and not label:
            generic.append(text)
    if anchors and (generic or empty):
        notes = []
        if generic:
            notes.append(f"{len(generic)} generic (e.g., \"{generic[0]}\")")
        if empty:
            notes.append(f"{empty} with no accessible text")
        add(CheckResult("Anchor Text Quality", "WARN", f"{len(anchors)} link(s): {', '.join(notes)}.",
                        "Use descriptive anchor text; give icon/image links an aria-label or alt."))
    elif anchors:
        add(CheckResult("Anchor Text Quality", "PASS", f"All {len(anchors)} link(s) have descriptive text."))

    # 18. Content Depth & Response Time
    add(CheckResult("Content Depth", "PASS", f"{word_count} words.") if word_count >= 300
        else CheckResult("Content Depth", "WARN", f"Only {word_count} words.", "Aim for 300+ words on content pages."))
    add(CheckResult("Response Time", "PASS", f"{elapsed_ms} ms.") if elapsed_ms <= 1500
        else CheckResult("Response Time", "WARN", f"Slow response: {elapsed_ms} ms.",
                         "Optimize caching, CDN, and server TTFB (<1500 ms)."))

    # Collect links for crawling & broken-link check
    internal_links: List[str] = []
    all_links: List[str] = []
    host = urlparse(final_url).netloc
    for a in anchors:
        href = a["href"].strip()
        if href.startswith(("#", "mailto:", "tel:", "javascript:", "data:")):
            continue
        abs_url, _ = urldefrag(urljoin(final_url, href))
        p = urlparse(abs_url)
        if p.scheme in ("http", "https"):
            all_links.append(abs_url)
            if p.netloc == host and not _rel_has(a, "nofollow"):
                internal_links.append(abs_url)

    page = PageAudit(
        url=final_url,
        status_code=status_code,
        load_time_ms=elapsed_ms,
        word_count=word_count,
        score=0,
        title_text=title_text,
        meta_description=desc_text,
        content_hash=content_hash,
        checks=checks,
    )
    _finalize(page)
    return page, internal_links, all_links


def _finalize(page: PageAudit) -> None:
    page.score = _score(page.checks)
    page.missing_features = [c.name for c in page.checks if c.status == "MISSING"]
    page.warnings = [c.name for c in page.checks if c.status == "WARN"]


def audit_single_page(
    url: str,
    timeout: int = 12,
    render_js: bool = False,
    check_links: bool = True,
) -> Tuple[PageAudit, List[str]]:
    try:
        status_code, final_url, html, headers, elapsed_ms, hops = _fetch_page_html(url, timeout=timeout, render_js=render_js)
    except requests.RequestException as exc:
        check = CheckResult("Page Reachability", "MISSING", f"Request failed: {exc}",
                            "Ensure the URL is publicly accessible and resolves cleanly.")
        return PageAudit(url=url, status_code=0, load_time_ms=0, word_count=0, score=0,
                         checks=[check], missing_features=["Page Reachability"]), []

    page, internal_links, all_links = analyze_html(html, final_url, status_code, headers, elapsed_ms, hops)

    if check_links and all_links:
        broken, chains = _check_links_sample(all_links)
        sample = min(15, len(set(all_links)))
        if broken:
            page.checks.append(CheckResult("Links Health (Sample)", "MISSING", f"Broken link(s): {', '.join(broken[:3])}",
                                           "Fix or remove broken 4xx/5xx links."))
        elif chains:
            page.checks.append(CheckResult("Links Health (Sample)", "WARN", f"Redirect chains: {', '.join(chains[:3])}",
                                           "Point links directly to final destination URLs."))
        else:
            page.checks.append(CheckResult("Links Health (Sample)", "PASS", f"Checked {sample} link(s) — 0 broken."))
        _finalize(page)

    return page, internal_links


# --------------------------------------------------------------------------- #
# Site crawl
# --------------------------------------------------------------------------- #
def _group_duplicates(pairs: List[Tuple[str, str]]) -> Dict[str, List[str]]:
    groups: Dict[str, List[str]] = {}
    for key, url in pairs:
        if key:
            groups.setdefault(key, []).append(url)
    return {k: v for k, v in groups.items() if len(v) > 1}


def audit_site(
    target_url: str,
    max_pages: int = 5,
    render_js: bool = False,
    check_cwv: bool = False,
    psi_api_key: str = "",
    respect_robots: bool = True,
    check_links: bool = True,
) -> SiteAuditReport:
    start_url = _normalize_url(target_url)
    files = _check_site_files(start_url)
    host = urlparse(start_url).netloc
    max_pages = max(1, max_pages)

    def allowed(u: str) -> bool:
        if not respect_robots or files.robots_parser is None:
            return True
        return files.robots_parser.can_fetch(USER_AGENT, u)

    seen: Set[str] = set()
    queue: deque[str] = deque([start_url])
    # Seed with same-host sitemap URLs so orphan pages get audited too.
    for u in files.sitemap_urls:
        if urlparse(u).netloc == host:
            queue.append(u)

    pages: List[PageAudit] = []
    blocked: List[str] = []
    while queue and len(pages) < max_pages:
        current = queue.popleft()
        key = canonical_key(current)
        if key in seen:
            continue
        seen.add(key)
        if not allowed(current):
            blocked.append(current)
            continue

        page_audit, links = audit_single_page(current, render_js=render_js, check_links=check_links)
        seen.add(canonical_key(page_audit.url))
        pages.append(page_audit)
        for link in links:
            if canonical_key(link) not in seen and len(queue) < max_pages * 5:
                queue.append(link)

    dup_titles = _group_duplicates([(p.title_text, p.url) for p in pages])
    dup_descs = _group_duplicates([(p.meta_description, p.url) for p in pages])
    dup_content = _group_duplicates([(p.content_hash, p.url) for p in pages])

    not_in_sitemap: List[str] = []
    if files.has_sitemap:
        sm_keys = {canonical_key(u) for u in files.sitemap_urls}
        not_in_sitemap = [p.url for p in pages if p.status_code == 200 and canonical_key(p.url) not in sm_keys]

    cwv: Dict[str, str] = {}
    if check_cwv:
        cwv = _fetch_core_web_vitals(start_url, api_key=psi_api_key or os.getenv("PAGESPEED_API_KEY", ""))

    score = int(round(sum(p.score for p in pages) / len(pages))) if pages else 0
    for penalty in (not files.has_robots, not files.has_sitemap, dup_titles, dup_descs, dup_content, not_in_sitemap):
        if penalty:
            score -= 5
    if start_url in blocked:
        score -= 20

    return SiteAuditReport(
        target_url=start_url,
        pages_audited=len(pages),
        overall_score=max(0, min(100, score)),
        has_robots_txt=files.has_robots,
        robots_details=files.robots_details,
        has_sitemap_xml=files.has_sitemap,
        sitemap_details=files.sitemap_details,
        generated_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        duplicate_titles=dup_titles,
        duplicate_descriptions=dup_descs,
        duplicate_content=dup_content,
        pages_not_in_sitemap=not_in_sitemap,
        blocked_by_robots=blocked,
        core_web_vitals=cwv,
        pages=pages,
    )


# --------------------------------------------------------------------------- #
# Serialization
# --------------------------------------------------------------------------- #
def report_to_dict(report: SiteAuditReport) -> Dict[str, Any]:
    data = asdict(report)
    data["slug"] = report.slug
    data["issue_counts"] = report.issue_counts()
    return data


def report_to_json(report: SiteAuditReport) -> str:
    return json.dumps(report_to_dict(report), indent=2, ensure_ascii=False)


def report_from_dict(data: Dict[str, Any]) -> SiteAuditReport:
    pages = []
    for p in data.get("pages", []):
        p = dict(p)
        checks = [CheckResult(**c) for c in p.pop("checks", [])]
        known = PageAudit.__dataclass_fields__.keys()
        pages.append(PageAudit(checks=checks, **{k: v for k, v in p.items() if k in known}))
    known = SiteAuditReport.__dataclass_fields__.keys()
    fields = {k: v for k, v in data.items() if k in known and k != "pages"}
    return SiteAuditReport(pages=pages, **fields)


def all_missing_features(report: SiteAuditReport) -> List[str]:
    missing: Set[str] = set()
    for p in report.pages:
        missing.update(p.missing_features)
    if not report.has_robots_txt:
        missing.add("robots.txt")
    if not report.has_sitemap_xml:
        missing.add("sitemap.xml")
    return sorted(missing)


# --------------------------------------------------------------------------- #
# Rendering
# --------------------------------------------------------------------------- #
def _md_cell(text: str) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def render_markdown_report(report: SiteAuditReport, dashboard_url: str = "") -> str:
    counts = report.issue_counts()
    lines = [
        f"# SEO Audit Report: {report.target_url}",
        "",
        f"- **Overall SEO Score:** **{report.overall_score} / 100**",
        f"- **Generated:** {report.generated_at or 'n/a'}",
        f"- **Pages Audited:** {report.pages_audited}",
        f"- **Checks:** {counts['PASS']} passed · {counts['WARN']} warnings · {counts['MISSING']} missing",
        f"- **robots.txt:** {'[x] Present' if report.has_robots_txt else '[ ] Missing'} — {report.robots_details}",
        f"- **sitemap.xml:** {'[x] Present' if report.has_sitemap_xml else '[ ] Missing'} — {report.sitemap_details}",
    ]
    if dashboard_url:
        lines.append(f"- **Dashboard:** {dashboard_url}")
    lines.append("")

    if report.core_web_vitals:
        lines.append("## Core Web Vitals (Mobile / PageSpeed Insights)")
        lines.extend(f"- **{k}:** {v}" for k, v in report.core_web_vitals.items())
        lines.append("")

    site_issues: List[str] = []
    for t, urls in report.duplicate_titles.items():
        site_issues.append(f"- [ ] **Duplicate Title** `\"{t}\"` on {len(urls)} pages: {', '.join(urls)}")
    for _, urls in report.duplicate_descriptions.items():
        site_issues.append(f"- [ ] **Duplicate Meta Description** on {len(urls)} pages: {', '.join(urls)}")
    for _, urls in report.duplicate_content.items():
        site_issues.append(f"- [ ] **Duplicate Page Content** on {len(urls)} pages: {', '.join(urls)}")
    if report.pages_not_in_sitemap:
        site_issues.append(
            f"- [ ] **Crawled pages missing from sitemap** ({len(report.pages_not_in_sitemap)}): "
            + ", ".join(report.pages_not_in_sitemap[:10])
        )
    if report.blocked_by_robots:
        site_issues.append(
            f"- [ ] **Blocked by robots.txt** ({len(report.blocked_by_robots)}): " + ", ".join(report.blocked_by_robots[:10])
        )
    if site_issues:
        lines.append("## Site-Wide Issues")
        lines.extend(site_issues)
        lines.append("")

    lines.append("## Missing SEO Features Checklist")
    missing = all_missing_features(report)
    if missing:
        lines.extend(f"- [ ] **{item}**" for item in missing)
    else:
        lines.append("- [x] No critical SEO features missing!")
    lines.append("")

    for idx, page in enumerate(report.pages, 1):
        lines.extend([
            f"## Page {idx}: {page.url}",
            f"**Score:** {page.score}/100 | **HTTP:** {page.status_code} | "
            f"**Load:** {page.load_time_ms} ms | **Words:** {page.word_count}",
            "",
            "| Feature | Status | Details | Recommendation |",
            "| :--- | :--- | :--- | :--- |",
        ])
        for c in page.checks:
            lines.append(f"| {_md_cell(c.name)} | {STATUS_ICON.get(c.status, c.status)} | "
                         f"{_md_cell(c.details)} | {_md_cell(c.recommendation or '—')} |")
        lines.append("")

    return "\n".join(lines)


REPORT_CSS = """
:root { --bg:#f8fafc; --card:#ffffff; --text:#0f172a; --muted:#64748b; --border:#e2e8f0;
        --pass:#16a34a; --warn:#d97706; --miss:#dc2626; --accent:#2563eb; }
@media (prefers-color-scheme: dark) {
  :root { --bg:#0b1120; --card:#111827; --text:#e5e7eb; --muted:#94a3b8; --border:#1f2937;
          --pass:#22c55e; --warn:#f59e0b; --miss:#f87171; --accent:#60a5fa; }
}
* { box-sizing: border-box; }
body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; margin: 0;
       background: var(--bg); color: var(--text); line-height: 1.5; }
main { max-width: 1180px; margin: 0 auto; padding: 32px 20px 64px; }
a { color: var(--accent); }
h1 { margin: 0 0 4px; font-size: 1.7rem; word-break: break-all; }
h2 { margin-top: 36px; font-size: 1.25rem; }
h3 { font-size: 1.05rem; word-break: break-all; }
.muted { color: var(--muted); }
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 16px; margin: 20px 0; }
.card { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 16px 20px; }
.card h3 { margin: 0 0 6px; }
.big { font-size: 2.4rem; font-weight: 800; line-height: 1.1; }
.s-good { color: var(--pass); } .s-ok { color: var(--warn); } .s-bad { color: var(--miss); }
.badge { display: inline-block; font-weight: 700; font-size: .75rem; padding: 2px 8px; border-radius: 999px; border: 1px solid currentColor; }
.PASS { color: var(--pass); } .WARN { color: var(--warn); } .MISSING { color: var(--miss); }
table { width: 100%; border-collapse: collapse; margin-bottom: 28px; font-size: 14px; background: var(--card); }
th, td { border: 1px solid var(--border); padding: 9px 11px; text-align: left; vertical-align: top; }
th { background: var(--bg); }
details { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 8px 16px; margin: 12px 0; }
summary { cursor: pointer; font-weight: 600; padding: 6px 0; word-break: break-all; }
ul.issues li { margin: 4px 0; word-break: break-all; }
.btn { display: inline-block; background: var(--accent); color: #fff; text-decoration: none; padding: 8px 14px;
       border-radius: 8px; font-weight: 600; }
nav { margin-bottom: 16px; }
svg text { fill: var(--muted); font-size: 11px; }
"""


def score_class(score: int) -> str:
    return "s-good" if score >= 90 else "s-ok" if score >= 50 else "s-bad"


def render_html_report(report: SiteAuditReport, back_href: str = "", dashboard_url: str = "") -> str:
    e = html_lib.escape
    counts = report.issue_counts()

    page_blocks = []
    for page in report.pages:
        rows = "".join(
            f"<tr><td><strong>{e(c.name)}</strong></td>"
            f"<td><span class='badge {e(c.status)}'>{e(c.status)}</span></td>"
            f"<td>{e(c.details)}</td><td>{e(c.recommendation or '—')}</td></tr>"
            for c in page.checks
        )
        open_attr = " open" if len(report.pages) == 1 else ""
        page_blocks.append(
            f"<details{open_attr}><summary><span class='{score_class(page.score)}'>{page.score}</span> · {e(page.url)} "
            f"<span class='muted'>(HTTP {page.status_code} · {page.load_time_ms} ms · {page.word_count} words)</span></summary>"
            f"<table><thead><tr><th>Feature</th><th>Status</th><th>Details</th><th>Recommendation</th></tr></thead>"
            f"<tbody>{rows}</tbody></table></details>"
        )

    cwv_html = ""
    if report.core_web_vitals:
        items = "".join(f"<li><strong>{e(k)}:</strong> {e(str(v))}</li>" for k, v in report.core_web_vitals.items())
        cwv_html = f"<h2>Core Web Vitals (mobile)</h2><div class='card'><ul>{items}</ul></div>"

    site_items = []
    for t, urls in report.duplicate_titles.items():
        site_items.append(f"<li><strong>Duplicate title</strong> “{e(t)}” on {e(', '.join(urls))}</li>")
    for _, urls in report.duplicate_descriptions.items():
        site_items.append(f"<li><strong>Duplicate meta description</strong> on {e(', '.join(urls))}</li>")
    for _, urls in report.duplicate_content.items():
        site_items.append(f"<li><strong>Duplicate page content</strong> on {e(', '.join(urls))}</li>")
    if report.pages_not_in_sitemap:
        site_items.append(f"<li><strong>Missing from sitemap:</strong> {e(', '.join(report.pages_not_in_sitemap[:20]))}</li>")
    if report.blocked_by_robots:
        site_items.append(f"<li><strong>Blocked by robots.txt:</strong> {e(', '.join(report.blocked_by_robots[:20]))}</li>")
    site_html = f"<h2>Site-wide issues</h2><div class='card'><ul class='issues'>{''.join(site_items)}</ul></div>" if site_items else ""

    missing = all_missing_features(report)
    missing_html = (
        "<ul class='issues'>" + "".join(f"<li class='MISSING'>{e(m)}</li>" for m in missing) + "</ul>"
        if missing else "<p class='PASS'>No critical SEO features missing.</p>"
    )

    nav = f"<nav><a href='{e(back_href)}'>← Dashboard</a></nav>" if back_href else ""
    dash = f" · <a href='{e(dashboard_url)}'>Dashboard</a>" if dashboard_url else ""

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <meta name="robots" content="noindex" />
  <title>SEO Audit Report - {e(report.target_url)}</title>
  <style>{REPORT_CSS}</style>
</head>
<body><main>
  {nav}
  <h1>SEO Audit: {e(report.target_url)}</h1>
  <p class="muted">Generated {e(report.generated_at or 'n/a')}{dash}</p>
  <div class="grid">
    <div class="card"><h3>Overall score</h3><div class="big {score_class(report.overall_score)}">{report.overall_score}</div><span class="muted">/ 100</span></div>
    <div class="card"><h3>Pages audited</h3><div class="big">{report.pages_audited}</div></div>
    <div class="card"><h3>Checks</h3><div><span class="PASS">{counts['PASS']} pass</span> ·
      <span class="WARN">{counts['WARN']} warn</span> · <span class="MISSING">{counts['MISSING']} missing</span></div></div>
    <div class="card"><h3>robots.txt / sitemap</h3>
      <div class="{'PASS' if report.has_robots_txt else 'MISSING'}">robots.txt: {e(report.robots_details)}</div>
      <div class="{'PASS' if report.has_sitemap_xml else 'MISSING'}">sitemap: {e(report.sitemap_details)}</div></div>
  </div>
  {cwv_html}
  {site_html}
  <h2>Missing SEO features</h2>
  <div class="card">{missing_html}</div>
  <h2>Pages</h2>
  {''.join(page_blocks)}
</main></body>
</html>"""
