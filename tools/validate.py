#!/usr/bin/env python3
"""Structural and citation checks for the ECMA directives skill.

    python tools/validate.py

Runs locally and in CI (where the source PDFs are absent, so hash checks are skipped).
Exit code 1 if any ERROR is found; WARN lines do not fail the run.
"""
from __future__ import annotations

import hashlib
import re
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / "skills" / "ecma-directives"
REFS = SKILL / "references"
SRC = ROOT / "Directives"
MANIFEST = SRC / "manifest.yaml"

REQUIRED = ("id", "number", "type", "title", "issued", "status", "source_file", "sha256",
            "articles", "file")
STATUSES = {"in_force", "amended", "repealed"}
errors: list[str] = []
warnings: list[str] = []


def err(msg: str) -> None:
    errors.append(msg)


def warn(msg: str) -> None:
    warnings.append(msg)


def front_matter(text: str) -> tuple[dict, str]:
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
    if not m:
        return {}, text
    return yaml.safe_load(m.group(1)) or {}, m.group(2)


def check_skill_md() -> None:
    path = SKILL / "SKILL.md"
    fm, body = front_matter(path.read_text(encoding="utf-8"))
    if fm.get("name") != SKILL.name:
        err(f"SKILL.md: name must be '{SKILL.name}'")
    desc = fm.get("description") or ""
    if not desc:
        err("SKILL.md: description is missing")
    elif len(desc) > 1024:
        err(f"SKILL.md: description is {len(desc)} chars (max 1024)")
    if len(body.splitlines()) > 500:
        err("SKILL.md: body is over 500 lines; move detail into references/")


def check_manifest() -> list[dict]:
    docs = (yaml.safe_load(MANIFEST.read_text(encoding="utf-8")) or {}).get("documents") or []
    seen = set()
    for d in docs:
        tag = d.get("id", "?")
        for k in REQUIRED:
            if d.get(k) in (None, ""):
                err(f"manifest {tag}: missing '{k}'")
        if tag in seen:
            err(f"manifest {tag}: duplicate id")
        seen.add(tag)
        if d.get("status") not in STATUSES:
            err(f"manifest {tag}: status '{d.get('status')}' not in {sorted(STATUSES)}")
        if re.search(r"draft|consultation", f"{d.get('title')} {d.get('source_file')}", re.I):
            err(f"manifest {tag}: looks like a draft; only issued directives are allowed")
        if not d.get("applies_to"):
            warn(f"manifest {tag}: applies_to is empty")
        if not d.get("verified_by"):
            warn(f"manifest {tag}: not yet proofread against the PDF (verified_by empty)")
        pdf = SRC / str(d.get("source_file", ""))
        if pdf.exists():
            if hashlib.sha256(pdf.read_bytes()).hexdigest() != d.get("sha256"):
                err(f"manifest {tag}: sha256 does not match {pdf.name}; re-run convert_pdfs.py")
    return docs


def check_directive_files(docs: list[dict]) -> dict[str, set[str]]:
    """Returns anchors per file (relative to references/) for link checking."""
    anchors: dict[str, set[str]] = {}
    listed = {d["file"].removeprefix("references/") for d in docs if d.get("file")}
    on_disk = {p.relative_to(REFS).as_posix() for p in (REFS / "directives").glob("*.md")}
    for f in sorted(on_disk - listed):
        err(f"{f}: not listed in manifest")
    for d in docs:
        rel = d.get("file", "").removeprefix("references/")
        path = REFS / rel
        if not path.exists():
            err(f"manifest {d.get('id')}: file {rel} does not exist")
            continue
        fm, body = front_matter(path.read_text(encoding="utf-8"))
        for k in ("id", "number", "sha256"):
            if str(fm.get(k)) != str(d.get(k)):
                err(f"{rel}: front matter {k} '{fm.get(k)}' differs from manifest '{d.get(k)}'")
        nums = [int(n) for n in re.findall(r'<a id="art-(\d+)"></a>', body)]
        if nums != list(range(1, len(nums) + 1)):
            gaps = sorted(set(range(1, max(nums or [0]) + 1)) - set(nums))
            err(f"{rel}: articles not sequential (missing {gaps[:20]})")
        if len(nums) != d.get("articles"):
            err(f"{rel}: {len(nums)} article anchors but manifest says {d.get('articles')}")
        anchors[rel] = set(re.findall(r'<a id="([^"]+)"></a>', body))
    for p in REFS.rglob("*.md"):
        anchors.setdefault(p.relative_to(REFS).as_posix(), set(re.findall(r'<a id="([^"]+)"></a>',
                                                              p.read_text(encoding="utf-8"))))
    return anchors


def check_links(anchors: dict[str, set[str]]) -> None:
    files = [SKILL / "SKILL.md", *REFS.rglob("*.md")]
    for path in files:
        text = path.read_text(encoding="utf-8")
        for target in re.findall(r"\]\(([^)\s]+)\)", text):
            if re.match(r"^[a-z]+:", target):
                continue                                   # external URL
            file_part, _, frag = target.partition("#")
            dest = (path.parent / file_part).resolve() if file_part else path.resolve()
            where = path.relative_to(ROOT).as_posix()
            if not dest.exists():
                err(f"{where}: broken link {target}")
                continue
            if frag:
                try:
                    rel = dest.relative_to(REFS.resolve()).as_posix()
                except ValueError:
                    continue
                if frag not in anchors.get(rel, set()):
                    err(f"{where}: link {target} points to a missing anchor")


def main() -> int:
    check_skill_md()
    docs = check_manifest()
    anchors = check_directive_files(docs)
    check_links(anchors)
    if subprocess.run([sys.executable, str(ROOT / "tools" / "build.py"), "--check"]).returncode:
        err("generated files are stale: run python tools/build.py")
    for w in warnings:
        print(f"WARN  {w}")
    for e in errors:
        print(f"ERROR {e}")
    print(f"\n{len(docs)} document(s), {len(errors)} error(s), {len(warnings)} warning(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
