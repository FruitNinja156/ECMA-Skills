# ECMA Directives Skill

An AI skill that answers questions about the **issued directives of the Ethiopian Capital Market Authority (ECMA)**
and Capital Market Proclamation No. 1248/2021. Every answer cites the Directive number and Article.

It is built once in the open Agent Skills format (`skills/ecma-directives/`) and packaged for
several AI platforms. It is organised so each type of capital market service provider can find its own obligations.

> **Status:** in development. **Corpus date:** TBD.
> **Disclaimer:** answers are not legal advice. The official directive texts published by ECMA prevail.

## Repository layout
| Path | Purpose |
|------|---------|
| `skills/ecma-directives/` | The canonical skill: `SKILL.md` plus `references/` (directive texts, index, provider maps, topics, glossary) |
| `Directives/` | Official PDFs (kept local, not committed), `manifest.yaml` with hashes and metadata, and `corrections/` for reviewed OCR fixes |
| `review/` | Per-directive OCR checklists (flagged numbers, renumbered headings) for the proofreader |
| `adapters/` | Generated packages for ChatGPT, Gemini, Cursor, Copilot and a generic system prompt |
| `tools/` | `convert_pdfs.py`, `build.py`, `validate.py` |
| `evals/` | Question set with expected citations, plus results per platform |

## How directives are converted
- **Text PDFs** are converted directly from the text layer.
- **Scanned PDFs** are OCR'd with [Tesseract](https://github.com/UB-Mannheim/tesseract) (install it first; on Windows `winget install UB-Mannheim.TesseractOCR`). Pages are OCR'd twice and any number the two passes disagree on is listed in `review/`. Rotated (landscape) pages are detected and turned upright.
- **OCR mistakes** that break structure (a lost or misread article number, a wrapped heading) are fixed in `Directives/corrections/<number>.yaml`, not in the generated Markdown, so the fixes survive re-runs.
- **Table-heavy directives** can be transcribed by hand: a file in `references/directives/` with `extraction: manual` and the PDF's sha256 in its front matter is never overwritten (the Fee Directive is done this way).

## Installation
_To be completed at release (Claude Code, Claude.ai, Codex, ChatGPT Custom GPT, Gemini, Cursor, Copilot)._

## Updating the corpus
1. Add the new official PDF to `Directives/`.
2. Run `python tools/convert_pdfs.py`. Fix structural OCR problems in `Directives/corrections/`, work through the checklist in `review/`, proofread the Markdown against the PDF, and record the reviewer in `Directives/manifest.yaml` (`verified_by`).
3. Run `python tools/build.py`, then `python tools/validate.py`.
4. Re-run the evals, update `CHANGELOG.md` with the new corpus date, and tag a release.
