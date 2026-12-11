#!/usr/bin/env python3
"""Convert official ECMA directive PDFs into article-anchored Markdown.

    python tools/convert_pdfs.py                 # convert every PDF in Directives/
    python tools/convert_pdfs.py --only 1150     # only files whose name contains "1150"

For each PDF this writes skills/ecma-directives/references/directives/<number>-<slug>.md
(YAML front matter + Preamble/Chapter/Section/Article headings, each article with a stable
<a id="art-N"></a> anchor) and upserts its entry in Directives/manifest.yaml.

Scanned pages (no text layer) are OCR'd through PyMuPDF + Tesseract when Tesseract is
installed; otherwise the file is skipped and reported. The output is a *conversion*: it must
be proofread against the PDF before `verified_by` is filled in.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf
import yaml

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "Directives"
OUT = ROOT / "skills" / "ecma-directives" / "references" / "directives"
MANIFEST = SRC / "manifest.yaml"
REVIEW = ROOT / "review"

ORDINALS = {w: i + 1 for i, w in enumerate(
    "ONE TWO THREE FOUR FIVE SIX SEVEN EIGHT NINE TEN ELEVEN TWELVE THIRTEEN FOURTEEN "
    "FIFTEEN SIXTEEN SEVENTEEN EIGHTEEN NINETEEN TWENTY TWENTY-ONE TWENTY-TWO".split())}
ORDINALS.update({r: i + 1 for i, r in enumerate("I II III IV V VI VII VIII IX X XI XII".split())})
MONTHS = ("JANUARY FEBRUARY MARCH APRIL MAY JUNE JULY AUGUST SEPTEMBER OCTOBER NOVEMBER "
          "DECEMBER").split()
SMALL_WORDS = {"a", "an", "and", "as", "at", "by", "for", "from", "in", "into", "of", "on",
               "or", "the", "to", "under", "with", "without", "upon", "its"}
ROMAN = ["i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x", "xi", "xii", "xiii",
         "xiv", "xv", "xvi", "xvii", "xviii", "xix", "xx", "xxi", "xxii"]
# Last word of a line that cannot end an article title (the line is a wrapped sentence).
CONTINUATION_WORDS = SMALL_WORDS | {"shall", "may", "be", "is", "are", "that", "which", "any",
                                    "such", "this", "where", "who", "has", "have", "not"}

HEADING_RE = re.compile(r"^(CHAPTER|SECTION|PART|SCHEDULE|ANNEX|ANNEXURE|APPENDIX)\s+(TWENTY-(?:ONE|TWO)|[A-Z]+|\d+)\b[\s\-:–—.]*(.*)$")
ARTICLE_RE = re.compile(r"^(?:Article\s+)?(\d{1,3})\s*[.,;:]\s*(.*)$")  # OCR reads "." as , ; :
SUB_RE = re.compile(r"^\(?(\d{1,2})\s*(/|\.(?=\s|$)|\)(?=\s|$))\s*(.*)$")
ITEM_RE = re.compile(r"^\(?([a-z]{1,4})(?:\)\s*|\.\s+)(.*)$")   # a) / (a) / a.
DOT_LEADER_RE = re.compile(r"\.{4,}|…{2,}")
PAGE_NO_RE = re.compile(r"^(\d{1,3}|[ivxlc]{1,6})$", re.I)


# --------------------------------------------------------------------------- helpers
def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def norm_space(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace(" ", " ")).strip()


def title_case(s: str) -> str:
    words = norm_space(s).lower().split(" ")
    out = []
    orig = norm_space(s).split(" ")
    for i, w in enumerate(words):
        if re.fullmatch(r"\([A-Za-z]{2,6}\)[.,;:]?", orig[i]):
            out.append(orig[i].upper())    # acronyms such as (ETF), (CIS)
        elif i and w in SMALL_WORDS:
            out.append(w)
        else:
            out.append("-".join(p[:1].upper() + p[1:] for p in w.split("-")))
    return " ".join(out)


def slugify(s: str) -> str:
    s = re.sub(r"^directive\s+(on|for|to)\s+(the\s+)?", "", s.lower())
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:70].rstrip("-")


def key(s: str) -> str:
    """Loose comparison key for matching TOC titles to body titles (OCR-tolerant)."""
    return re.sub(r"[^a-z]", "", s.lower())[:18]


TESS_DIRS = (r"C:\Program Files\Tesseract-OCR", r"C:\Program Files (x86)\Tesseract-OCR")
TESSERACT: str | None = None


def ocr_available() -> bool:
    """Find the Tesseract executable and language data (PATH, TESSDATA_PREFIX or default install)."""
    global TESSERACT
    TESSERACT = shutil.which("tesseract") or next(
        (str(Path(d) / "tesseract.exe") for d in TESS_DIRS if (Path(d) / "tesseract.exe").exists()), None)
    try:
        pymupdf.get_tessdata()
    except Exception:
        for d in TESS_DIRS + ("/usr/share/tesseract-ocr/5", "/usr/share/tesseract-ocr/4.00"):
            if (Path(d) / "tessdata" / "eng.traineddata").exists():
                os.environ["TESSDATA_PREFIX"] = str(Path(d) / "tessdata")
                break
        else:
            return False
    return TESSERACT is not None


NUM_TOKEN_RE = re.compile(r"\d[\d,.]*\d|\d")


def tesseract_rotation(png: Path) -> int:
    """Degrees the page image must be turned to be upright (0 if unknown), via Tesseract OSD."""
    out = subprocess.run([TESSERACT, str(png), "-", "--psm", "0"], capture_output=True,
                         text=True, encoding="utf-8", errors="replace").stdout
    rot = re.search(r"Rotate:\s*(\d+)", out)
    conf = re.search(r"Orientation confidence:\s*([\d.]+)", out)
    if rot and conf and float(conf.group(1)) >= 2.0:
        return int(rot.group(1)) % 360
    return 0


def mean_conf(lines: list[tuple[str, float, list]]) -> float:
    words = [c for _, _, ws in lines for _, c in ws]
    return sum(words) / len(words) if words else 0.0


def tesseract_page(png: Path) -> list[tuple[str, float, list[tuple[str, float]]]]:
    """OCR one page image. Returns lines as (text, mean confidence, [(word, conf), ...])."""
    out = subprocess.run([TESSERACT, str(png), "-", "--psm", "4", "-l", "eng", "tsv"],
                         capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
    lines: dict[tuple, list[tuple[str, float]]] = {}
    for row in out.splitlines()[1:]:
        f = row.split("\t")
        if len(f) < 12 or not f[11].strip():
            continue
        lines.setdefault((int(f[2]), int(f[3]), int(f[4])), []).append((f[11].strip(), float(f[10])))
    result = []
    for k in sorted(lines):
        words = lines[k]
        result.append((" ".join(w for w, _ in words), sum(c for _, c in words) / len(words), words))
    return result


# --------------------------------------------------------------------------- extraction
@dataclass
class Extracted:
    pages: list[str]
    ocr_pages: list[int] = field(default_factory=list)
    missing: list[int] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)   # OCR review items for the proofreader


def extract(pdf: Path, allow_ocr: bool) -> Extracted:
    """Text layer where present; scanned pages are OCR'd twice and numbers cross-checked."""
    doc = pymupdf.open(pdf)
    ex = Extracted(pages=[""] * doc.page_count)
    scanned = []
    for i, page in enumerate(doc):
        text = page.get_text()
        if len(text.strip()) < 40 and page.get_images():
            scanned.append(i)
        else:
            ex.pages[i] = text
    if not scanned:
        return ex
    if not allow_ocr:
        ex.missing = [i + 1 for i in scanned]
        return ex
    with tempfile.TemporaryDirectory() as tmp:
        pngs, second = [], {}
        for i in scanned:
            page = doc[i]
            png = Path(tmp) / f"p{i + 1}.png"
            page.get_pixmap(dpi=400, colorspace=pymupdf.csGRAY).save(png)
            pngs.append(png)
            tp = page.get_textpage_ocr(language="eng", dpi=300, full=True)
            second[i] = page.get_text(textpage=tp)
        with ThreadPoolExecutor(max_workers=os.cpu_count() or 4) as pool:
            primary = dict(zip(scanned, pool.map(tesseract_page, pngs)))
            rotations = dict(zip(scanned, pool.map(tesseract_rotation, pngs)))
        # Landscape pages (rotated tables): OCR upright, trying both directions, keep the better.
        rotated = set()
        for i in scanned:
            if not rotations[i]:
                continue
            best = primary[i]
            for angle in {rotations[i], 360 - rotations[i]}:
                png = Path(tmp) / f"p{i + 1}-r{angle}.png"
                mat = pymupdf.Matrix(400 / 72, 400 / 72).prerotate(angle)
                doc[i].get_pixmap(matrix=mat, colorspace=pymupdf.csGRAY).save(png)
                trial = tesseract_page(png)
                if mean_conf(trial) > mean_conf(best) + 5:
                    best = trial
            if best is not primary[i]:
                primary[i] = best
                rotated.add(i)
    for i in scanned:
        p, kept = i + 1, []
        if i in rotated:
            ex.flags.append(f"p{p} | rotated page (likely a table) | OCR'd upright; check the layout")
        for text, conf, words in primary[i]:
            if conf < 30 and len(text) < 40:          # stamp, signature or scan noise
                ex.flags.append(f"p{p} | dropped noise (conf {conf:.0f}) | `{text}`")
                continue
            kept.append(text)
            low = [w for w, c in words if NUM_TOKEN_RE.search(w) and c < 85]
            if low:
                ex.flags.append(f"p{p} | low-confidence number {', '.join(low)} | `{text}`")
        ex.pages[i] = "\n".join(kept)
        a = Counter(t for t in NUM_TOKEN_RE.findall(ex.pages[i]) if len(t) > 1)
        b = Counter(t for t in NUM_TOKEN_RE.findall(second[i]) if len(t) > 1)
        if (a - b or b - a) and i not in rotated:      # second pass ran on the unrotated page
            ex.flags.append(f"p{p} | OCR passes disagree on numbers | main: {' '.join(sorted(a - b)) or '–'}"
                            f"; second: {' '.join(sorted(b - a)) or '–'}")
        ex.ocr_pages.append(p)
    return ex


def clean_lines(pages: list[str], with_pages: bool = False):
    """Flatten pages into lines, dropping page numbers and repeated running headers/footers.
    With with_pages=True also returns the 1-based page number of every kept line."""
    page_lines = [[norm_space(l) for l in p.splitlines()] for p in pages]
    page_lines = [[l for l in ls if l] for ls in page_lines]
    edge = Counter()
    for ls in page_lines:
        for l in set(ls[:2] + ls[-2:]):
            edge[l] += 1
    threshold = max(4, len(pages) // 4)
    running = {l for l, n in edge.items() if n >= threshold and len(l) < 100}
    out, page_of = [], []
    for p, ls in enumerate(page_lines, start=1):
        for l in ls:
            if PAGE_NO_RE.match(l) or l in running:
                continue
            out.append(l)
            page_of.append(p)
    return (out, page_of) if with_pages else out


CORRECTIONS = SRC / "corrections"


def apply_corrections(num: str, body: list[str], rep: "Report") -> list[str]:
    """Apply Directives/corrections/<number>.yaml: reviewed fixes to the OCR text, kept in git
    so they survive re-runs. Each item: {find, replace, note}; `replace` may contain newlines
    to split a line. The first body line equal to (else containing) `find` is changed."""
    path = CORRECTIONS / f"{num.replace('/', '-')}.yaml"
    if not path.exists():
        return body
    body = list(body)
    for item in yaml.safe_load(path.read_text(encoding="utf-8")) or []:
        if "meta" in item:                    # metadata the OCR could not read, e.g. issued date
            rep.meta.update(item["meta"])
            continue
        find, repl = item["find"], item.get("replace", item["find"])
        if item.get("all"):                   # spelling fix wherever it occurs
            if not any(find in l for l in body):
                rep.gaps.append(f"correction not applied (text not found): {find!r}")
            body = [l.replace(find, repl) for l in body]
            continue
        frm = 0
        if item.get("after"):                 # search only after this line
            frm = next((i for i, l in enumerate(body) if item["after"] in l), len(body))
        idx = next((i for i, l in enumerate(body) if i >= frm and l == find), None)
        if idx is None:
            idx = next((i for i, l in enumerate(body) if i >= frm and find in l), None)
        if idx is None:
            rep.gaps.append(f"correction not applied (text not found): {find!r}")
            continue
        new, end = body[idx].replace(find, repl, 1), idx + 1
        if item.get("join_next") and end < len(body):    # title wrapped onto the next line
            new, end = f"{new} {body[end]}", end + 1
        body[idx:end] = [] if item.get("delete") else new.split("\n")
    return body


SHORT_OK_RE = re.compile(r"^\(?\d[\d/.,]*\)?[^\w\s]*( and| or)?$|^(and|or|by|to|of|in|the|SRO|fee|law|day|year|"
                         r"act|any|use|it|is|be|on|at|for|its|CIS|IFRS)[.;:,]*$", re.I)


def fix_ocr_words(body: list[str]) -> list[str]:
    """Whole-word OCR fixes shared by every scanned directive (corrections/ocr-words.yaml)."""
    words = yaml.safe_load((CORRECTIONS / "ocr-words.yaml").read_text(encoding="utf-8"))
    rx = re.compile(r"(?<![\w’'])(" + "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))
                    + r")(?![\w’'])")
    out = [rx.sub(lambda m: words[m.group(1)], l) for l in body]
    # stray marks left by stamps and specks, and "." read for "," in mid-sentence
    for rx_, to in ((r"(?i)\b(sub[- ]?article|article) \|", r"\1 1"), (r"[~=]+\.?\s*(?!\d)", " "), (r"(?<=\s)_+(?=\s|\w)", ""),
                    (r"(?<=\w)\|(?=\w)|\s\|(?=\s)", " "), (r"(?<=\s)‘(?=(?:Notifications|The|Withdraw|A|Service)\s)", ""),
                    (r"^‘(?=(?:Notifications|The|Withdraw|A|Service)\s)", ""), (r"(?<=[a-z]{3})(?<!\betc)\. (?=[a-z]{3})", ", "),
                    (r"^(\(\d+\)) — ", r"\1 "), (r"(?<=[a-z]{3})\.(?=[a-z]{3})(?!com|org|gov)", " "), (r"\s{2,}", " ")):
        out = [re.sub(rx_, to, l).rstrip() for l in out]
    # amounts: "1.000.00" -> "1,000.00" (commas misread as dots); stray scan marks at line end
    out = [re.sub(r"\b\d{1,3}(?:[.,\\]\d{3})+(?=\.\d\d\b)",
                  lambda m: re.sub(r"[.\\]", ",", m.group()), l) for l in out]
    out = [re.sub(r"\s*[\\|}~]+$", "", l) for l in out]
    return [re.sub(r"\.\.$", ".", l) if l.endswith("..") and not l.endswith("...") else l for l in out]


def is_scan_noise(line: str) -> bool:
    """Stamp, signature or speck read as text: no word of 4+ letters and not a plausible line end."""
    if re.search(r"[A-Za-z]{4}", line) or len(re.findall(r"\b[A-Za-z]{3}\b", line)) >= 2:
        return False
    return not SHORT_OK_RE.match(line)


MARKER_RE = re.compile(r"^\(?\d{1,3}\)?[.,;:/]?$")
AMOUNT_RE = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d{3,}|\d+\.\d+")


def review_flags(flags: list[str], body_page: int) -> list[str]:
    """Keep the OCR flags a proofreader must check: amounts and multi-digit numbers in the
    operative text, and dropped lines long enough to be real text."""
    kept = []
    for f in flags:
        parts = [s.strip() for s in f.split("|")]
        page = int(parts[0][1:])
        if page < body_page:
            continue                                   # cover / table of contents
        if parts[1].startswith("dropped noise"):
            text = f.split("`", 1)[1].rstrip("`") if "`" in f else ""
            if len(re.sub(r"[^A-Za-z]", "", text)) < 12:
                continue
        elif parts[1].startswith("low-confidence number"):
            toks = [t for t in parts[1].removeprefix("low-confidence number").strip().split(", ")
                    if not MARKER_RE.match(t) and len(re.sub(r"\D", "", t)) >= 2]
            if not toks:
                continue
            f = f"p{page} | low-confidence number {', '.join(toks)} | {parts[2]}"
        elif parts[1].startswith("OCR passes disagree"):
            m = re.search(r"main: (.*?); second: (.*)$", f)
            main = [t for t in m.group(1).split() if AMOUNT_RE.fullmatch(t)
                    and not (t.isdigit() and page - 20 <= int(t) <= page)]   # printed page no.
            second = [t for t in m.group(2).split() if AMOUNT_RE.fullmatch(t)]
            if not main:
                continue                               # only numbers we actually kept matter
            f = f"p{page} | OCR passes disagree on numbers | kept: {' '.join(main)}; " \
                f"second pass read: {' '.join(second) or '–'}"
        kept.append(f)
    return kept


# --------------------------------------------------------------------------- metadata
def parse_toc(lines: list[str]) -> dict[int, str]:
    text = " ".join(lines)
    toc = {}
    for m in re.finditer(r"(?<![\d/])(\d{1,3})\s*\.\s+([A-Z][^.…]{2,140}?)\s*(?:\.{4,}|…{2,})\s*\d+",
                         text):
        toc.setdefault(int(m.group(1)), norm_space(m.group(2)))
    return toc


def find_body_start(lines: list[str]) -> int:
    """Start of the operative text: the preamble before the *last* "1. Short Title" line
    (earlier occurrences belong to the table of contents)."""
    shorts = [i for i, l in enumerate(lines)
              if re.match(r"^(?:Article\s*)?1\s*[.,;:]?\s*Short\s+Title\b", l, re.I)
              and not DOT_LEADER_RE.search(l)]
    if shorts:
        s = shorts[-1]
        window = range(max(0, s - 60), s)
        for i in window:
            if re.match(r"^(PREAMBLE|WHEREAS)\b", lines[i], re.I):
                return i
        for i in reversed(window):
            if HEADING_RE.match(lines[i]) and not DOT_LEADER_RE.search(lines[i]):
                return i if i >= s - 4 else s
        return s
    for i, l in enumerate(lines):
        if l.upper().startswith("WHEREAS"):
            return i
    return 0


def parse_metadata(pdf: Path, front: list[str], body: list[str]) -> dict:
    blob = " ".join(front[:60] + body[:40])
    meta: dict = {}
    m = (re.search(r"Directive\s+(?:Number|No\.?)\s*[:.]?\s*(\d{2,5})\s*/\s*(20\d\d)", blob, re.I)
         or re.search(r"(\d{3,5})\s*[-_/ ]\s*(20\d\d)", pdf.stem)
         or re.search(r"No\.?\s*(\d{3,5})[._ ](20\d\d)", pdf.stem))
    if m:
        meta["number"] = f"{m.group(1)}/{m.group(2)}"
    # Title: run of upper-case lines starting with DIRECTIVE / PROCLAMATION on the cover.
    for i, l in enumerate(front[:40]):
        if re.match(r"^(DIRECTIVE|PROCLAMATION)\s+(ON|FOR|TO|OF)\b", l, re.I):
            parts = [l]
            for nxt in front[i + 1:i + 4]:
                if (nxt.isupper() or re.match(r"^(of|and|the|on|in)\b", nxt)
                        or re.search(r"(,|\band|\bof|\bthe)$", parts[-1])) \
                        and "CONTENTS" not in nxt.upper() \
                        and not any(mo in nxt.upper() for mo in MONTHS):
                    m_no = re.search(r"\s*\b(NO\.?|NUMBER)\s*\d.*$", nxt, re.I)
                    if m_no:                                  # "... Market No. 1009/2024"
                        if nxt[:m_no.start()].strip():
                            parts.append(nxt[:m_no.start()])
                        break
                    parts.append(nxt)
                else:
                    break
            meta["title"] = title_case(re.sub(r"\s+NO\.?\s*\d.*$", "", " ".join(parts)))
            break
    m = re.search(r"may be cited as (?:the\s+)?[\"“”']+(.+?)[\"“”']+", " ".join(body[:200]))
    if m:
        meta["short_title"] = norm_space(m.group(1)).rstrip(" .")
    if "title" not in meta and meta.get("short_title"):
        # e.g. "Public Offering and Trading of Securities Directive No 1030/2024"
        meta["title"] = title_case(re.sub(r"\s+(No\.?|Number)\s*[\d/ .]+$", "", meta["short_title"], flags=re.I))
    if "title" not in meta:
        meta["title"] = title_case(re.sub(r"[-_]+", " ", pdf.stem))
    meta["type"] = "proclamation" if meta["title"].lower().startswith("proclamation") else "directive"
    tail = " ".join(body[-25:])
    m = (re.search(r"Done\s+(?:at|in)\s+Addis\s+Ababa.{0,40}?(" + "|".join(MONTHS) +
                   r")\w*[\s,]*(?:\d{1,2}\w*,?\s*)?(20\d\d)", tail, re.I)
         or re.search(r"\b(" + "|".join(MONTHS) + r")\s*,?\s*(20\d\d)\b", " ".join(front[:40]), re.I))
    if m:
        meta["issued"] = f"{m.group(2)}-{MONTHS.index(m.group(1).upper()) + 1:02d}"
    m = re.search(r"(NOW,?\s*THEREFORE.{0,400}?Proclamati(?:on(?:\s+No\.?\s*\d+\s*/\s*\d{4})?)?)",
                  " ".join(body[:80]), re.I)
    if m:
        meta["legal_basis"] = norm_space(m.group(1))
    return meta


# --------------------------------------------------------------------------- body parsing
@dataclass
class Report:
    chapters: int = 0
    sections: int = 0
    articles: list[int] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    toc_mismatch: list[str] = field(default_factory=list)
    subs: list[str] = field(default_factory=list)  # breaks in sub-article / item numbering
    meta: dict = field(default_factory=dict)       # overrides from the corrections file


def is_title_like(t: str, max_len: int = 80) -> bool:
    t = t.strip()
    if not t or len(t) > max_len or not (t[0].isupper() or t[0].isdigit()):
        return False
    if t[-1] in ",;:" or len(t.split()) > 14:
        return False
    return t.split()[-1].lower().strip("’'\"") not in CONTINUATION_WORDS


CAND_RE = re.compile(r"^(?:Article\s*)?([0-9SlI|O]{1,3})?\s*[.,;:]\s*(.*)$")
OCR_DIGITS = str.maketrans({"S": "5", "l": "1", "I": "1", "|": "1", "O": "0"})


EFFECTIVE_RE = re.compile(r"^\W*(effective date|entry into force)\W*$", re.I)


def plan_ocr_articles(lines: list[str], toc: dict[int, str]) -> dict[int, tuple[int, str, int, str]]:
    """Assign article numbers in OCR text, where digits are often misread or lost.

    Pass 1 collects heading-like lines ("12. Title", "12, Title", ". Title", "S. Title").
    Pass 2 walks them in order: a number that repeats the next heading's number is a misread
    and takes the expected number; a jump confirmed by the following heading is a real gap.
    Returns {line index: (article number, title, next line index, review note)}.
    """
    cands = []
    for i, line in enumerate(lines):
        m = CAND_RE.match(line)
        if not m:
            continue
        raw, title, nxt = m.group(1), m.group(2).strip(), i + 1
        if raw is None and not line[:1] in ".,;:":
            continue
        if not title and i + 1 < len(lines):
            title, nxt = lines[i + 1], i + 2
        if not is_title_like(title, max_len=130) or not title[0].isalpha() or \
                (title.endswith(".") and len(title.split()) > 6):
            continue
        num = raw.translate(OCR_DIGITS) if raw else None
        cands.append((i, int(num) if num and num.isdigit() else None, title, nxt, raw))
    plan, expected = {}, 1
    for k, (i, n, title, nxt, raw) in enumerate(cands):
        nn = next((c[1] for c in cands[k + 1:k + 8]
                   if c[1] is not None and expected <= c[1] <= expected + 6), None)
        toc_ok = n in toc and key(toc[n]) == key(title)
        note = ""
        if n == expected:
            assign = n
            if raw and not raw.isdigit():
                note = f"number read as '{raw}'"
        elif n is None:
            if nn not in (None, expected + 1):
                continue
            assign, note = expected, "article number unreadable"
        elif n == expected + 1:
            if nn == n:
                assign, note = expected, f"number read as {n}"
            else:
                assign, note = n, f"Art. {expected} heading not found"
        elif expected + 2 <= n <= expected + 3 and (nn == n + 1 or toc_ok):
            assign, note = n, f"Art. {expected}–{n - 1} headings not found"
        elif n == expected - 1 and nn == expected + 1:
            assign, note = expected, f"number read as {n}"
        else:
            continue
        plan[i] = (assign, title, nxt, note)
        expected = assign + 1
        if EFFECTIVE_RE.search(title):
            break                  # what follows is the signature block and annexes
    return plan


def heading_title(lines: list[str], i: int, inline: str) -> tuple[str, int]:
    """Title of a CHAPTER/SECTION heading: inline remainder or following upper-case lines."""
    parts, j = ([inline] if inline and not DOT_LEADER_RE.search(inline) else []), i + 1
    while j < len(lines) and lines[j].isupper() and not HEADING_RE.match(lines[j]) \
            and not ARTICLE_RE.match(lines[j]) and len(parts) < 3:
        parts.append(lines[j])
        j += 1
    return title_case(" ".join(parts)), j


# A line starting "(2) of this Article" or "(60) days" continues the line before it.
XREF_TAIL_RE = re.compile(r"(?:\barticles?(?:\s*\d*\s*(?:\(\w+\))*)?|(?<![;,:.] )\band|(?<![;,:.] )\bor|\bto|\bunder|\bone|\btwo|\bthree|"
                          r"\bfour|\bfive|\bsix|\bseven|\beight|\bnine|\bten|\btwelve|\bfourteen|\bfifteen|"
                          r"\btwenty|\bthirty|\bforty|\bfifty|\bsixty|\bninety|\bhundred)\s*$", re.I)
XREF_HEAD_RE = re.compile(r"^(?:\([a-z0-9]+\)\s*)*(?:of|and|or|above|below|hereof|herein|to|through|days?|"
                          r"months?|years?|business|working|consecutive|calendar|percent)\b", re.I)
QUOTES = "\u201c\u201d\u2018\u2019\"'"
DEF_RE = re.compile(rf"^\W{{0,4}}[{QUOTES}]\s*([A-Z(][^{QUOTES}]{{1,90}})[{QUOTES}]")
# What OCR may read in place of each list letter.
CONFUSABLE = {"b": "6", "c": "\u00a2 C Cc \u00a9 \u20ac", "e": "\u20ac @ \u00a9 E & \u00e9", "f": "t [ F \u00a3 {",
              "g": "9 q 8", "h": "H", "i": "1 l I | ! i", "j": "J", "k": "K", "l": "| I 1 !", "m": "rn M",
              "o": "0 O", "p": "P", "q": "g", "s": "S 5", "u": "U", "v": "V", "w": "W"}
ROMAN_FIX = {"li": "ii", "il": "ii", "ll": "ii", "ili": "iii", "iti": "iii", "lii": "iii", "iil": "iii", "iii": "iii",
             "ill": "iii", "lil": "iii", "Vv": "v", "V": "v", "vil": "vii", "vili": "viii", "viil": "viii",
             "iX": "ix", "lili": "iii", "lll": "iii", "li1": "iii", "vill": "viii", "Vi": "vi", "Vii": "vii",
             "viii": "viii", "Vili": "viii", "xiil": "xiii", "xtv": "xiv", "Xx": "x", "X": "x", "Xi": "xi", "xil": "xii", "xili": "xiii", "Xii": "xii"}
ITEM_ANY_RE = re.compile(r"^[(]?([A-Za-z0-9\u00a2\u20ac@\u00a9\u00a3|\[{!&]{1,5})\s?([.,;)])-?\s*[_|]?\s+(.+)$")


class Markers:
    """Recognises sub-article, letter, roman and nested-number markers inside an article.

    Markers must continue the numbering of the article; anything else is treated as running
    text. In OCR text misread letters are repaired from the sequence. Every repair or break is
    recorded in rep.subs for the proofreader."""

    def __init__(self, rep: Report, ocr: bool):
        self.rep, self.ocr, self.art = rep, ocr, None

    def start(self, art: int, title: str) -> None:
        self.art, self.defs = art, bool(re.match(r"\W*Definitions?\b", title, re.I))
        self.sub, self.style = 0, ""
        self._reset_items()

    def _reset_items(self, keep_letter: bool = False) -> None:
        if not keep_letter:
            self.letter = ""
        self.roman, self.nest = 0, 0

    def _note(self, msg: str) -> None:
        self.rep.subs.append(f"Art. {self.art}: {msg}")

    def _sub(self, num: int, rest: str, style: str, note: str = ""):
        if note:
            self._note(note)
        self.sub, self.style = num, self.style or style
        self._reset_items()
        return "sub", num, rest.lstrip("_ |")

    def read(self, line: str, prev: str, nxt: str):
        none = (None, None, "")
        if self.art is None:
            return none
        if self.ocr:
            # page number + signature scrawl, e.g. "54 /:" "42 / a \." "88 / 7 > aN"
            if re.match(r"^\W*\d{1,3}\s+[/.]", line) and not re.search(r"[A-Za-z]{4}", line):
                return "drop", None, ""
            line = re.sub(r"^\W{0,2}(?=\d{1,2}[/)] )", lambda m: "(" if "(" in m.group() else "", line)
            bare = re.match(r"^\W*(\d{1,3})\W*$", line)
            if bare and not re.search(r"[Aa]rticles?$", prev):
                ok = int(bare.group(1)) == self.sub + 1 and re.match(rf"^[A-Z{QUOTES}]", nxt)
                return self._sub(self.sub + 1, "", ".") if ok and not self.defs else ("drop", None, "")
        if self.defs and self.ocr:
            m = re.match(rf"^\W{{0,2}}(\w{{1,3}})?\s*([./)]?)\s*(?=[{QUOTES}])", line)
            body = line[m.end():] if m else line
            d = DEF_RE.match(body)
            if d and (m and m.group(1) or not prev.rstrip().endswith((" the", " a", " or", " and", " of", ","))):
                read = (m.group(1) or "") if m else ""
                note = "" if read == str(self.sub + 1) else \
                    f"definition ({self.sub + 1}) \u201c{d.group(1)[:40]}\u201d: number read as {read or 'nothing'}"
                return self._sub(self.sub + 1, body.strip(), m.group(2) if m else "", note if self.ocr else "")
        xref = XREF_TAIL_RE.search(prev)
        s = SUB_RE.match(line)
        if s:
            num, delim, rest = int(s.group(1)), s.group(2), s.group(3)
            same = not self.style or self.style == delim
            wrapped = xref and (XREF_HEAD_RE.match(rest) or delim == ")" and
                                (num != self.sub + 1 or rest[:1].islower()))
            if not wrapped:
                if num == self.sub + 1 and same:
                    return self._sub(num, rest, delim)
                if (self.letter or self.roman or not same) and num == self.nest + 1 and \
                        not (self.ocr and self._item(line, prev)):
                    self.nest = num
                    return "nested", num, rest
                if same and self.sub + 1 < num <= self.sub + 3 and re.match(rf"[A-Z{QUOTES}]", rest):
                    return self._sub(num, rest, delim, f"sub-article ({num}) follows ({self.sub})")
        elif self.ocr and not xref:
            m = re.match(r"^[(\[{]?([SlIL|\\]|\d[lOS]|[lIS]\d)\s*(/|\)(?=\s))\s*(.*)$", line)
            lost = re.match(r"^/\s*([A-Z].*)$", line)
            if lost:
                return self._sub(self.sub + 1, lost.group(1), "/", f"sub-article ({self.sub + 1}): number lost")
            if m and (not self.style or self.style == m.group(2)) and re.match(rf"[A-Z{QUOTES}]", m.group(3)):
                return self._sub(self.sub + 1, m.group(3), m.group(2),
                                 f"sub-article ({self.sub + 1}): number read as '{m.group(1)}'")
        item = self._item(line, prev)
        if item:
            kind, value, rest, note = item
            if kind == "nested":
                return kind, value, rest
            if note:
                self._note(note)
            if kind == "letter":
                self._reset_items()
                self.letter = value
            else:
                self.roman, self.nest = ROMAN.index(value) + 1, 0
            return kind, value, rest
        return none

    def _item(self, line: str, prev: str):
        m = ITEM_ANY_RE.match(line) if self.ocr else ITEM_RE.match(line)
        if not m:
            return None
        tok, rest = m.group(1), m.group(m.lastindex)
        delim = m.group(2) if self.ocr else ")"
        if XREF_TAIL_RE.search(prev) and XREF_HEAD_RE.match(rest):
            return None
        firm = delim in ".)"
        ended = bool(re.search(r"[:;.,]\W?$|\b(and|or|and/or)\W?$", prev))
        want = chr(ord(self.letter) + 1) if self.letter and self.letter != "z" else "a"
        rom = ROMAN_FIX.get(tok, tok) if self.ocr else tok
        next_rom = ROMAN[self.roman] if self.roman < len(ROMAN) else ""
        # romans: continue a running list, or start one after a colon
        if self.ocr and tok in ("I", "II", "III", "IV") and delim == "." and self.roman and ended:
            return "nested", tok, rest, ""          # upper-case sub-list inside a roman item
        looks_roman = bool(re.fullmatch(r"[liI1|vVxX!]{1,5}", tok)) if self.ocr else rom in ROMAN
        if tok == want and rom != next_rom and (firm or ended):
            return "letter", want, rest, ""
        if rom == next_rom and tok != want and (firm or ended):
            return "roman", rom, rest, ""
        if rom == next_rom and self.roman and (firm or ended):           # e.g. "v" after "iv"
            return "roman", rom, rest, ""
        if rom == next_rom == "i" and not self.letter:
            return "roman", "i", rest, ""
        if self.ocr and self.roman and looks_roman and ended and next_rom and                 (rom not in ROMAN or ROMAN.index(rom) != self.roman + 1):
            note = "" if rom == next_rom else f"item {next_rom}): read as '{tok}'"
            return "roman", next_rom, rest, note
        if tok == "i" and want != "i" and firm and prev.rstrip().endswith(":"):
            return "roman", "i", rest, ""           # a new roman list starts
        if self.ocr and tok in ("1", "l", "I", "|", "i") and not self.roman and want not in ("i", "l") \
                and prev.rstrip().endswith((":", "-")):
            return "roman", "i", rest, ""
        if self.ocr and want == "i" and tok in ("1", "l", "I", "|") and ended:
            return "letter", "i", rest, ""
        if tok == want and (firm or ended):
            return "letter", want, rest, ""
        if tok == "a" and firm and ended:
            return "letter", "a", rest, ""
        if self.ocr and ended and self.letter and tok in CONFUSABLE.get(want, "").split():
            return "letter", want, rest, ""
        if firm and ended and len(tok) == 1 and tok.islower() and self.letter and 2 <= ord(tok) - ord(self.letter) <= 3 \
                and tok not in "ivx":
            return "letter", tok, rest, f"item {tok}) follows {self.letter})"
        if rom in ROMAN and self.roman and 0 < ROMAN.index(rom) - self.roman <= 2 and firm and ended:
            return "roman", rom, rest, f"item {rom}) follows {ROMAN[self.roman - 1]})"
        return None


def parse_body(lines: list[str], toc: dict[int, str], rep: Report, strict_toc: bool) -> list[str]:
    md: list[str] = ["## Preamble", ""]
    para: list[str] = []          # the block being assembled (a paragraph or list item)
    prefix = ""                   # markdown prefix of the current block
    expected = 1
    ocr_plan = None if strict_toc else plan_ocr_articles(lines, toc)
    marks = Markers(rep, ocr=not strict_toc)
    closed = False                # True after the "Effective Date" article: annexes follow

    def flush():
        nonlocal para, prefix
        if para:
            text = ""
            for piece in para:
                if not text:
                    text = piece
                elif text.endswith("-") and piece[:1].islower():
                    text += piece          # keep hyphen, drop the line break
                else:
                    text += " " + piece
            md.extend([prefix + text, ""])
        para, prefix = [], ""

    def article_match(idx: int) -> tuple[int, str, int] | None:
        if closed:
            return None
        if ocr_plan is not None:
            if idx not in ocr_plan:
                return None
            n, title, nxt, note = ocr_plan[idx]
            if note:
                rep.gaps.append(f"Art. {n} ('{title}'): {note}")
            return n, title, nxt
        m = ARTICLE_RE.match(lines[idx])
        if not m:
            return None
        n, title, nxt = int(m.group(1)), m.group(2).strip(), idx + 1
        if not title and idx + 1 < len(lines):
            title, nxt = lines[idx + 1], idx + 2
        if not (expected <= n <= expected + 2) or not is_title_like(title):
            return None
        toc_agrees = n in toc and key(toc[n]) == key(title)
        if strict_toc and n in toc and not toc_agrees:
            return None          # reliable (text-layer) TOC says this is not the article heading
        if n != expected and not toc_agrees:
            return None          # skipping ahead only when the TOC confirms the title
        # Title wrapped onto the next line: complete it when the TOC shows the longer title.
        if toc.get(n) and nxt < len(lines):
            want = re.sub(r"[^a-z]", "", toc[n].lower())
            have = re.sub(r"[^a-z]", "", title.lower())
            longer = re.sub(r"[^a-z]", "", (title + lines[nxt]).lower())
            if len(want) > len(have) and want.startswith(longer[:len(want)]) and \
                    len(longer) <= len(want) + 2:
                title, nxt = f"{title} {lines[nxt]}", nxt + 1
        return n, title, nxt

    i, prev = 0, ""
    while i < len(lines):
        line = lines[i]
        if re.match(r"^(WHEREAS|NOW,?\s*THEREFORE)\b", line, re.I):
            flush()
        elif re.match(r"^Done\s+(at|in)\b", line, re.I):
            flush()                                  # signing block: keep its line breaks
            j = i + 1
            while j < len(lines) and j < i + 6 and not HEADING_RE.match(lines[j]) \
                    and len(lines[j]) < 70:
                j += 1
            md.extend(["  \n".join(lines[i:j]), ""])
            i = j
            continue
        h = HEADING_RE.match(line)
        if h and (h.group(2) in ORDINALS or h.group(2).isdigit()):
            flush()
            kind = h.group(1).title()
            n = ORDINALS.get(h.group(2)) or int(h.group(2))
            title, i = heading_title(lines, i, h.group(3))
            word = h.group(2) if re.fullmatch(r"[IVX]+", h.group(2)) else title_case(h.group(2))
            label = f"{kind} {word}" if not h.group(2).isdigit() else f"{kind} {n}"
            if kind == "Section":
                rep.sections += 1
                md.extend([f"### {label} — {title}" if title else f"### {label}", ""])
            else:
                rep.chapters += 1
                md.extend([f'<a id="{kind.lower()[:2]}-{n}"></a>',
                           f"## {label} — {title}" if title else f"## {label}", ""])
            continue
        sub = re.match(r"^SUB[ -]SECTION\s+(\w+)\s*[:.-]?\s*(.*)$", line)
        if sub:
            flush()
            title, i = heading_title(lines, i, sub.group(2))
            md.extend([f"#### Sub-Section {sub.group(1).title()}: {title}", ""])
            continue
        am = article_match(i)
        if am:
            flush()
            n, title, i = am
            if n != expected and strict_toc:
                rep.gaps.append(f"Art. {expected}–{n - 1} not found before Art. {n}")
            if strict_toc and n in toc and norm_space(toc[n]).lower() != title.lower():
                rep.toc_mismatch.append(f"Art. {n}: body '{title}' vs TOC '{toc[n]}'")
            rep.articles.append(n)
            expected = n + 1
            marks.start(n, title)
            prev = ":"
            closed = bool(EFFECTIVE_RE.search(title))
            md.extend([f'<a id="art-{n}"></a>', f"#### Article {n} — {title}", ""])
            continue
        kind, value, rest = marks.read(line, prev, lines[i + 1] if i + 1 < len(lines) else "")
        if kind == "drop":
            i += 1
            continue
        prev = line
        if kind:
            flush()
            prefix = {"sub": "", "letter": "- ", "roman": "  - ", "nested": "    - "}[kind]
            label = {"sub": f"({value})", "letter": f"{value})", "roman": f"{value})",
                     "nested": f"{value}\\."}[kind]
            para = [f"{label} {rest}".rstrip()]
            i += 1
            continue
        if not para:
            prefix = ""
        para.append(line)
        i += 1
    flush()
    return md


# --------------------------------------------------------------------------- driver
def extract_cached(pdf: Path, digest: str, allow_ocr: bool) -> Extracted:
    """OCR is slow; cache results per file hash in .cache/ (git-ignored)."""
    import json
    cache = ROOT / ".cache" / "extract-v2" / f"{digest}.json"   # v2: orientation detection
    if cache.exists():
        return Extracted(**json.loads(cache.read_text(encoding="utf-8")))
    ex = extract(pdf, allow_ocr)
    if not ex.missing:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(ex.__dict__, ensure_ascii=False), encoding="utf-8")
    return ex


def manual_entry(digest: str) -> dict | None:
    """A hand-transcribed file (front matter `extraction: manual`) for this exact PDF, if any."""
    for md in OUT.glob("*.md"):
        m = re.match(r"^---\n(.*?)\n---\n", md.read_text(encoding="utf-8"), re.S)
        fm = yaml.safe_load(m.group(1)) if m else None
        if fm and fm.get("extraction") == "manual" and fm.get("sha256") == digest:
            return {**fm, "file": f"references/directives/{md.name}"}
    return None


def convert(pdf: Path, allow_ocr: bool) -> dict | None:
    digest = sha256(pdf)
    manual = manual_entry(digest)
    if manual:
        print(f"KEEP  {pdf.name}\n      -> {manual['file']} (manual transcription, not overwritten)")
        return manual
    ex = extract_cached(pdf, digest, allow_ocr)
    if ex.missing:
        print(f"SKIP  {pdf.name}: {len(ex.missing)}/{len(ex.pages)} pages are scanned images "
              f"and Tesseract OCR is not installed.")
        return None
    lines, page_of = clean_lines(ex.pages, with_pages=True)
    start = find_body_start(lines)
    front, body = lines[:start], lines[start:]
    toc = parse_toc(front)
    meta = parse_metadata(pdf, front, body)
    if "number" not in meta:
        print(f"SKIP  {pdf.name}: could not find the directive number.")
        return None
    rep = Report()
    body = apply_corrections(meta["number"], body, rep)
    if ex.ocr_pages:
        body = fix_ocr_words([l for l in body if not is_scan_noise(l)])
    ex.flags = review_flags(ex.flags, page_of[start] if start < len(page_of) else 1)
    annex = SRC / "annexes" / f"{meta['number'].replace('/', '-')}.md"
    if annex.exists():                        # hand-transcribed schedules replace the OCR
        cut = max((i for i, l in enumerate(body) if re.search(r"\bEffective Date$", l, re.I)), default=0)
        cut = next((i for i in range(cut, len(body)) if re.match(r"^(SCHEDULE|ANNEX|APPENDIX)\b", body[i])),
                   len(body))
        body = body[:cut]
    md_body = parse_body(body, toc, rep, strict_toc=not ex.ocr_pages)
    if ex.ocr_pages:                          # OCR reads ";" as ":" at the end of list items
        idx = [i for i, l in enumerate(md_body) if l]
        for x, y in zip(idx, idx[1:]):
            m, n = (re.match(r"( *- )[a-z]+\)", md_body[k]) for k in (x, y))
            if m and n and m.group(1) == n.group(1) and md_body[x].endswith(":"):
                md_body[x] = md_body[x][:-1] + ";"
    if annex.exists():
        md_body += ["", annex.read_text(encoding="utf-8").strip(), ""]
    meta.update(rep.meta)

    num = meta["number"]
    doc_id = f"{meta['type']}-{num.replace('/', '-')}"
    fname = f"{num.replace('/', '-')}-{slugify(meta['title'])}.md"
    fm = {
        "id": doc_id,
        "number": num,
        "type": meta["type"],
        "title": meta["title"],
        "short_title": meta.get("short_title", ""),
        "issued": meta.get("issued", ""),
        "legal_basis": meta.get("legal_basis", ""),
        "status": "in_force",
        "applies_to": [],
        "source_file": pdf.name,
        "sha256": digest,
        "pages": len(ex.pages),
        "extraction": "ocr" if ex.ocr_pages else "text",
        "articles": len(rep.articles),
        "ocr_flags": len(ex.flags),
        "converted": dt.date.today().isoformat(),
        "verified_by": "",
    }
    label = "Proclamation" if meta["type"] == "proclamation" else "Directive"
    header = [
        "---", yaml.safe_dump(fm, sort_keys=False, allow_unicode=True, width=1000).strip(), "---", "",
        f"# {label} No. {num}: {meta['title']}", "",
        f"> Converted from the official PDF `{pdf.name}` ({'OCR' if ex.ocr_pages else 'text layer'}). "
        "The official text published by ECMA prevails. Cite as "
        f"*{label} No. {num}, Art. N(sub)*.", "",
    ]
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / fname).write_text("\n".join(header + md_body).rstrip() + "\n", encoding="utf-8")
    review = REVIEW / fname.replace(".md", "-ocr-flags.md")
    if ex.flags or rep.gaps or rep.subs or rep.toc_mismatch:
        REVIEW.mkdir(exist_ok=True)
        review.write_text("\n".join([
            f"# OCR review: {label} No. {num}", "",
            f"Source `{pdf.name}`, converted {fm['converted']}. Check each item against the PDF page, "
            f"fix the Markdown in `references/directives/{fname}`, then tick it.", "",
            *(f"- [ ] structure | {g}" for g in rep.gaps),
            *(f"- [ ] numbering | {s}" for s in rep.subs),
            *(f"- [ ] title | {t}" for t in rep.toc_mismatch),
            *(f"- [ ] {f}" for f in ex.flags), ""]), encoding="utf-8")
    elif review.exists():
        review.unlink()

    print(f"OK    {pdf.name}\n      -> references/directives/{fname}\n"
          f"      No. {num} | {meta['title']} | issued {fm['issued'] or '?'} | {len(ex.pages)} pages"
          f" | {fm['extraction']} | {rep.chapters} chapters, {rep.sections} sections, "
          f"{len(rep.articles)} articles (TOC lists {len(toc)})")
    for g in rep.gaps:
        print(f"      GAP   {g}")
    print(f"      {len(rep.subs)} numbering breaks")
    for t in rep.toc_mismatch[:15]:
        print(f"      TITLE {t}")
    if toc and set(toc) - set(rep.articles):
        print(f"      MISSING vs TOC: {sorted(set(toc) - set(rep.articles))[:30]}")
    return {**fm, "file": f"references/directives/{fname}"}


def update_manifest(entries: list[dict], full_run: bool) -> None:
    data = yaml.safe_load(MANIFEST.read_text(encoding="utf-8")) if MANIFEST.exists() else None
    previous = (data or {}).get("documents") or []
    # A full run rebuilds the list (dropping entries for removed/renumbered files);
    # human-edited fields carry over by id or by source file.
    docs = {} if full_run else {d["id"]: d for d in previous}
    keep = ("status", "applies_to", "amends", "repealed_by", "verified_by")
    for e in entries:
        old = next((d for d in previous if d["id"] == e["id"]), None) or \
            next((d for d in previous if d.get("source_file") == e["source_file"]), {})
        new = {k: e[k] for k in ("id", "number", "type", "title", "short_title", "issued",
                                 "legal_basis", "status", "applies_to", "source_file", "sha256",
                                 "pages", "extraction", "articles", "ocr_flags", "file", "verified_by")}
        new.setdefault("amends", [])
        new.setdefault("repealed_by", None)
        for k in keep:
            if old.get(k) not in (None, "", []):
                new[k] = old[k]
        docs[e["id"]] = new
    out = {"documents": sorted(docs.values(), key=lambda d: (d["type"] != "proclamation", d["id"]))}
    MANIFEST.write_text(
        "# One entry per source PDF. Written by tools/convert_pdfs.py; human-edited fields\n"
        "# (status, applies_to, amends, repealed_by, verified_by) are preserved on re-runs.\n"
        "# status: in_force | amended | repealed   (drafts are not allowed)\n"
        + yaml.safe_dump(out, sort_keys=False, allow_unicode=True, width=1000), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--only", help="convert only PDFs whose file name contains this text")
    args = ap.parse_args()
    allow_ocr = ocr_available()
    if not allow_ocr:
        print("note: Tesseract not found; scanned PDFs will be skipped.\n")
    pdfs = sorted(p for p in SRC.glob("*.pdf") if not args.only or args.only.lower() in p.name.lower())
    if not pdfs:
        print(f"No PDFs found in {SRC}")
        return 1
    entries = [e for p in pdfs if (e := convert(p, allow_ocr))]
    if not args.only:
        # Remove outputs left behind by earlier runs under old names.
        made = {Path(e["file"]).name for e in entries}
        ids = {str(e["number"]).replace("/", "-") for e in entries}
        for md in OUT.glob("*.md"):
            same = any(md.name.startswith(f"{n}-") for n in ids)
            if md.name not in made and same and "extraction: manual" not in md.read_text(encoding="utf-8"):
                print(f"DEL   stale {md.relative_to(ROOT)}")
                md.unlink()
        for rv in REVIEW.glob("*-ocr-flags.md"):
            if rv.name.replace("-ocr-flags.md", ".md") not in made and \
                    any(rv.name.startswith(f"{n}-") for n in ids):
                rv.unlink()
    if entries:
        update_manifest(entries, full_run=not args.only)
        print(f"\nmanifest: {len(entries)} entr{'y' if len(entries) == 1 else 'ies'} updated in "
              f"{MANIFEST.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
