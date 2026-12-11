#!/usr/bin/env python3
"""Generate derived files of the skill from Directives/manifest.yaml.

    python tools/build.py            # write references/index.md
    python tools/build.py --check    # exit 1 if index.md is out of date (used by validate.py)

Adapters for other platforms (Phase 5) will be generated here as well.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / "skills" / "ecma-directives"
MANIFEST = ROOT / "Directives" / "manifest.yaml"
INDEX = SKILL / "references" / "index.md"


def load_manifest() -> list[dict]:
    data = yaml.safe_load(MANIFEST.read_text(encoding="utf-8")) or {}
    return data.get("documents") or []


def render_index(docs: list[dict]) -> str:
    lines = [
        "# Index of issued ECMA directives",
        "",
        "Generated from `Directives/manifest.yaml` by `tools/build.py`. Do not edit by hand.",
        "",
        "Open the file for the directive you need, then go to the article anchor "
        "(`#art-N`). Cite as *Directive No. NNN/YYYY, Art. N(sub)*.",
        "",
        "| No. | Title | Issued | Articles | Applies to | Status | Amends / repealed by | File |",
        "|-----|-------|--------|----------|------------|--------|----------------------|------|",
    ]
    for d in docs:
        rel = d["file"].removeprefix("references/")
        rel_links = "; ".join(filter(None, [
            ("amends " + ", ".join(d["amends"])) if d.get("amends") else "",
            f"repealed by {d['repealed_by']}" if d.get("repealed_by") else "",
        ])) or "–"
        lines.append(
            f"| {d['number']} | {d['title']} | {d.get('issued') or '?'} | {d.get('articles', '?')} | "
            f"{', '.join(d.get('applies_to') or []) or '–'} | {d.get('status', '?')} | {rel_links} | "
            f"[{Path(rel).name}]({rel}) |")
    if not docs:
        lines.append("| _no documents converted yet_ | | | | | | | |")
    unverified = [d["number"] for d in docs if not d.get("verified_by")]
    if unverified:
        lines += ["", f"> Not yet proofread against the official PDF: {', '.join(unverified)}."]
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="fail if generated files are stale")
    args = ap.parse_args()
    index = render_index(load_manifest())
    if args.check:
        current = INDEX.read_text(encoding="utf-8") if INDEX.exists() else ""
        if current != index:
            print("index.md is out of date: run python tools/build.py")
            return 1
        return 0
    INDEX.write_text(index, encoding="utf-8")
    print(f"wrote {INDEX.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
