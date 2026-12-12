"""
Audit history — stores every audit's JSON as history/<slug>/<timestamp>.json
(kept on the `seo-data` branch by the workflow) and reads it back for trend
comparisons, issue comments and the GitHub Pages dashboard.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional


def _stamp(generated_at: str) -> str:
    """'2026-12-12T10:00:00Z' -> '20261212T100000Z' (safe as a filename)."""
    return re.sub(r"[^0-9TZ]", "", generated_at) or "unknown"


def save_report(history_dir: str | Path, report: Dict[str, Any], limit: int = 100) -> Path:
    slug = report["slug"]
    target_dir = Path(history_dir) / slug
    target_dir.mkdir(parents=True, exist_ok=True)
    out = target_dir / f"{_stamp(report.get('generated_at', ''))}.json"
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    if limit > 0:
        runs = sorted(target_dir.glob("*.json"))
        for old in runs[:-limit]:
            old.unlink()
    return out


def load_runs(history_dir: str | Path, slug: str) -> List[Dict[str, Any]]:
    """All runs for one target, oldest first."""
    target_dir = Path(history_dir) / slug
    if not target_dir.is_dir():
        return []
    runs = []
    for f in sorted(target_dir.glob("*.json")):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        data["_stamp"] = f.stem
        runs.append(data)
    return runs


def load_history(history_dir: str | Path) -> Dict[str, List[Dict[str, Any]]]:
    root = Path(history_dir)
    if not root.is_dir():
        return {}
    return {d.name: runs for d in sorted(root.iterdir()) if d.is_dir() and (runs := load_runs(root, d.name))}


def previous_run(history_dir: str | Path, slug: str, before: str = "") -> Optional[Dict[str, Any]]:
    """Most recent stored run for `slug` generated strictly before `before` (ISO timestamp)."""
    runs = [r for r in load_runs(history_dir, slug) if not before or r.get("generated_at", "") < before]
    return runs[-1] if runs else None
