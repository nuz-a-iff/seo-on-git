"""
Streamlit Web UI for the GitHub SEO Agent (local / Streamlit Community Cloud).
Audit a URL interactively, browse the audit history produced by the GitHub
workflow, or upload HTML/Markdown/JSX/TSX/ZIP files to auto-fix SEO features.
"""

from __future__ import annotations

import io
import tempfile
import zipfile
from pathlib import Path

import streamlit as st

from history import load_history
from seo_auditor import all_missing_features, audit_site, render_html_report, render_markdown_report, report_from_dict
from seo_fixer import fix_path, render_fix_summary

st.set_page_config(page_title="GitHub SEO Agent", page_icon="🔍", layout="wide")
st.title("GitHub SEO Audit & Auto-Fix Agent")
st.caption("Audit a website, review audit history, or upload files to auto-fix missing SEO features.")

tab_audit, tab_history, tab_fix = st.tabs(["1. Audit Website URL", "2. Audit History", "3. Upload & Fix Files"])


def _status_icon(status: str) -> str:
    return {"PASS": "✅", "WARN": "⚠️", "MISSING": "❌"}.get(status, status)


with tab_audit:
    url_input = st.text_input("Website URL", placeholder="https://example.com")
    c1, c2, c3, c4 = st.columns(4)
    max_pages = c1.slider("Max internal pages", min_value=1, max_value=50, value=5)
    check_cwv = c2.checkbox("Core Web Vitals (PageSpeed API)", value=True)
    render_js = c3.checkbox("Render JS SPA (Playwright)", value=False)
    respect_robots = c4.checkbox("Respect robots.txt", value=True)

    if st.button("Run Complete SEO Audit", type="primary"):
        if not url_input.strip():
            st.warning("Please enter a valid URL.")
        else:
            with st.spinner("Crawling and auditing SEO signals..."):
                report = audit_site(url_input.strip(), max_pages=max_pages, render_js=render_js,
                                    check_cwv=check_cwv, respect_robots=respect_robots)
            counts = report.issue_counts()
            m1, m2, m3, m4 = st.columns(4)
            m1.metric("Overall SEO Score", f"{report.overall_score} / 100")
            m2.metric("Pages audited", report.pages_audited)
            m3.metric("Warnings", counts["WARN"])
            m4.metric("Missing", counts["MISSING"])

            if report.core_web_vitals:
                st.subheader("Core Web Vitals (mobile)")
                st.table({"Metric": list(report.core_web_vitals), "Value": list(report.core_web_vitals.values())})

            missing = all_missing_features(report)
            if missing:
                st.subheader("Missing SEO features")
                st.write(", ".join(missing))

            for page in report.pages:
                with st.expander(f"{page.score}/100 · {page.url}", expanded=len(report.pages) == 1):
                    st.dataframe(
                        [{"Check": c.name, "Status": f"{_status_icon(c.status)} {c.status}",
                          "Details": c.details, "Recommendation": c.recommendation} for c in page.checks],
                        use_container_width=True, hide_index=True,
                    )

            d1, d2 = st.columns(2)
            d1.download_button("Download Markdown Report", render_markdown_report(report),
                               file_name="seo_report.md", mime="text/markdown")
            d2.download_button("Download HTML Report", render_html_report(report),
                               file_name="seo_report.html", mime="text/html")

with tab_history:
    st.write("Point this at a local checkout of the `seo-data` branch "
             "(`git worktree add _data seo-data`) to browse stored audits.")
    hist_dir = st.text_input("History directory", value="_data/history")
    history = load_history(hist_dir)
    if not history:
        st.info("No history found in that directory.")
    else:
        slug = st.selectbox("Site", sorted(history), format_func=lambda s: history[s][-1]["target_url"])
        runs = history[slug]
        st.line_chart({"Score": [r["overall_score"] for r in runs]})
        st.dataframe(
            [{"Run (UTC)": r.get("generated_at"), "Score": r["overall_score"], "Pages": r.get("pages_audited"),
              **r.get("issue_counts", {})} for r in reversed(runs)],
            use_container_width=True, hide_index=True,
        )
        latest = report_from_dict(runs[-1])
        with st.expander("Latest full report"):
            st.markdown(render_markdown_report(latest))

with tab_fix:
    base_url = st.text_input("Canonical Base URL (optional)", placeholder="https://example.com")
    uploaded_files = st.file_uploader(
        "Upload HTML, Markdown, JSX/TSX, or a ZIP archive",
        type=["html", "htm", "md", "jsx", "tsx", "zip"],
        accept_multiple_files=True,
    )
    f1, f2 = st.columns(2)
    gen_site_files = f1.checkbox("Generate missing robots.txt and sitemap.xml", value=True)
    use_ai = f2.checkbox("Use AI SEO copy (requires GEMINI_API_KEY or OPENAI_API_KEY)", value=False)

    if st.button("Fix Missing SEO Features", type="primary"):
        if not uploaded_files:
            st.warning("Please upload at least one file.")
        else:
            with tempfile.TemporaryDirectory() as tmpdir:
                work_dir = Path(tmpdir).resolve()
                for uf in uploaded_files:
                    if uf.name.lower().endswith(".zip"):
                        with zipfile.ZipFile(io.BytesIO(uf.read())) as zf:
                            for member in zf.namelist():
                                dest = (work_dir / member).resolve()
                                if work_dir not in dest.parents and dest != work_dir:
                                    st.error(f"Skipped unsafe path in ZIP: {member}")
                                    continue
                                if not member.endswith("/"):
                                    dest.parent.mkdir(parents=True, exist_ok=True)
                                    dest.write_bytes(zf.read(member))
                    else:
                        (work_dir / Path(uf.name).name).write_bytes(uf.read())

                results = fix_path(work_dir, base_url=base_url.strip(),
                                   generate_site_files=gen_site_files, use_ai=use_ai)
                st.markdown(render_fix_summary(results).replace(str(work_dir), "."))

                zip_buf = io.BytesIO()
                with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as out_zip:
                    for p in work_dir.rglob("*"):
                        if p.is_file():
                            out_zip.write(p, arcname=p.relative_to(work_dir))
                st.download_button("Download Fixed Files (.zip)", data=zip_buf.getvalue(),
                                   file_name="seo_fixed_files.zip", mime="application/zip")
