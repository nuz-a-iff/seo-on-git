# GitHub SEO Audit & Auto-Fix Agent

A GitHub-native SEO agent. Everything runs in **GitHub Actions**, results land in **GitHub Issues**, and a static
**GitHub Pages dashboard** tracks score history over time. A Streamlit UI is included for local use.

## What it does

1. **Audits websites**, either on demand or on a weekly schedule, for every URL listed in `seo-agent.config.json`.
   - Crawls same-host pages, seeded from the XML sitemap (sitemap index supported), and **respects robots.txt**.
   - Per-page checks: HTTPS/status/redirect chains, noindex/X-Robots-Tag, `lang`/hreflang, charset, title, meta description,
     canonical (incl. cross-host), viewport, favicon, H1–H6 hierarchy, image alt, **image width/height & lazy-loading**,
     Open Graph, Twitter Cards, JSON-LD (types + invalid blocks), **mixed content**, **security headers**
     (HSTS, nosniff, CSP/X-Frame-Options, Referrer-Policy), **anchor-text quality**, content depth, response time, and a
     sampled broken-link and redirect-chain check.
   - Site-wide checks: duplicate titles, duplicate descriptions, **duplicate page content**, **crawled pages missing from
     the sitemap**, and pages blocked by robots.txt. Optionally: Core Web Vitals via PageSpeed Insights and JS rendering via Playwright.
2. **Reports** to the Job Summary, a single **tracking issue per URL** (the issue body is updated in place and each run
   adds a comment with the score delta and new/resolved issues), and optionally SMTP email or a Slack/Discord webhook.
3. **Keeps history** on a `seo-data` branch (`history/<site>/<timestamp>.json`) and publishes a **GitHub Pages dashboard**
   with score trend charts, run history and the full report of every run.
4. **Auto-fixes files** (`.html`, `.htm`, `.md`, Next.js `.jsx`/`.tsx`) under `uploads/` (or any path) and opens a PR.
   It can also generate `robots.txt` and `sitemap.xml`, and write titles and descriptions with Gemini or OpenAI.

## Setup

1. Push this folder to a GitHub repository. `.github/workflows/` must be at the repository root.
2. **Enable Pages**: go to **Settings → Pages → Build and deployment → Source** and choose **GitHub Actions**.
3. Add the sites to track in `seo-agent.config.json`:

   ```json
   {
     "defaults": { "max_pages": 5, "check_cwv": true, "render_js": false, "respect_robots": true, "check_links": true },
     "history_limit": 100,
     "targets": [
       { "url": "https://example.com" },
       { "url": "https://docs.example.com", "max_pages": 20, "check_cwv": false }
     ]
   }
   ```

4. *(Optional)* Add secrets under **Settings → Secrets and variables → Actions**:

   | Secret | Purpose |
   | --- | --- |
   | `PAGESPEED_API_KEY` | Higher-quota Core Web Vitals checks |
   | `GEMINI_API_KEY` / `OPENAI_API_KEY` | AI-generated titles and meta descriptions in auto-fix |
   | `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS` | Email reports |
   | `SEO_REPORT_EMAIL` | Default email recipient for scheduled runs |
   | `SEO_WEBHOOK_URL` | Slack or Discord notification |

5. Go to **Actions → SEO Audit & Auto-Fix Agent → Run workflow**. Leave `target_url` empty to audit every configured
   target, or enter a URL for a one-off audit. The dashboard is published at `https://<owner>.github.io/<repo>/`.

## Triggers

| Event | What runs |
| --- | --- |
| `schedule` (Mondays 06:00 UTC) | Audit all config targets → issue → history → Pages |
| `workflow_dispatch` | Audit (one URL or all targets) → issue → history → Pages; auto-fix `fix_files_path` → PR |
| `push` to `uploads/**` | Auto-fix uploaded files → PR |

Change the cron in `.github/workflows/seo-agent.yml` to audit more or less often.

## Local CLI

```bash
pip install -r requirements.txt

python seo_agent.py audit --url https://example.com --max-pages 5 --cwv     # one site
python seo_agent.py audit --config seo-agent.config.json --fail-under 70   # all targets; fail if any score < 70
python seo_agent.py save-history --history-dir _data/history
python seo_agent.py build-site --history-dir _data/history --out site       # open site/index.html
python seo_agent.py fix --path ./uploads --base-url https://example.com --generate-robots-sitemap

streamlit run app.py   # interactive UI: audit, browse history, upload & fix
```

Reports are written to `seo_reports/<site-slug>/seo_report.{md,html,json}`.

## Development

```bash
pip install -r requirements.txt -r requirements-dev.txt
ruff check .
pytest
```

The `CI` workflow runs lint and tests on every push and pull request.
