# ECMA Directives Skill

An AI skill that answers questions about the **issued directives of the Ethiopian Capital Market Authority (ECMA)**.
Every answer cites the Directive number and Article.

This is a personal project. It is not an official ECMA publication.

It is built once in the open Agent Skills format (`skills/ecma-directives/`) and packaged for
several AI platforms. It is organised so each type of capital market service provider can find its own obligations.

> **Status:** in development. Seven directives (980, 996, 1009, 1030, 1031/2024, 1047/2025 and 1150/2026) are included.
> **None has been proofread by ECMA yet**, and six of the seven were scans. Capital Market Proclamation No. 1248/2021 is not included.
> **Disclaimer:** answers are not legal advice. The official directive texts published by ECMA prevail.

## Repository layout
| Path | Purpose |
|------|---------|
| `skills/ecma-directives/` | The canonical skill: `SKILL.md` plus `references/` (directive texts, index, provider maps, topics, glossary) |
| `Directives/` | Official PDFs (kept local, not committed), `manifest.yaml` with hashes and metadata, `corrections/` for OCR fixes, and `annexes/` for hand-transcribed schedules |
| `review/` | Per-directive OCR checklists (flagged numbers, renumbered headings) for the proofreader |
| `adapters/` | Generated packages for ChatGPT, Gemini, Cursor, Copilot and a generic system prompt |
| `tools/` | `convert_pdfs.py`, `build.py`, `validate.py`, and `maps/` (the quoted provisions behind the provider and topic files) |
| `evals/` | Question set with expected citations, plus results per platform |

## How directives are converted
- **Text PDFs** are converted directly from the text layer.
- **Scanned PDFs** are OCR'd with [Tesseract](https://github.com/UB-Mannheim/tesseract) (install it first; on Windows `winget install UB-Mannheim.TesseractOCR`). Pages are OCR'd twice and any number the two passes disagree on is listed in `review/`. Rotated (landscape) pages are detected and turned upright.
- **OCR mistakes** that break structure (a lost or misread article number, a wrapped heading) are fixed in `Directives/corrections/<number>.yaml`, not in the generated Markdown, so the fixes survive re-runs.
- **Table-heavy directives** can be transcribed by hand: a file in `references/directives/` with `extraction: manual` and the PDF's sha256 in its front matter is never overwritten (the Fee Directive is done this way).

- **Provider and topic files** are generated from `tools/maps/points.psv`. Each point quotes its article word for word, and `tools/validate.py` fails if a quote is not in the article it cites.

## Installation
Run `python tools/build.py --dist` first; it writes the bundles to `dist/`.

| Platform | How |
|---|---|
| Claude Code | Copy `skills/ecma-directives/` to `~/.claude/skills/` |
| Claude.ai | Upload `dist/ecma-directives-skill.zip` as a skill |
| Codex and other Agent Skills tools | Copy `skills/ecma-directives/` into the tool's skills folder |
| ChatGPT (custom GPT) | Unzip `dist/ecma-directives-openai-gpt.zip`; paste `instructions.md`, upload `knowledge/` |
| Gemini (Gem) | Unzip `dist/ecma-directives-gemini.zip`; paste `gem-instructions.md`, upload `knowledge/` |
| Gemini CLI, Cursor, Copilot | Work inside this repository with the file from `adapters/` in the tool's usual location |
| Anything else | Use `adapters/generic/system-prompt.md` with the files in `knowledge/` |

Only Claude Code has been tested so far: 30 of 30 questions answered as expected ([results](evals/results/2026-12-11-claude.md)). The other platforms have not been tried.

## Updating the corpus
1. Add the new official PDF to `Directives/`.
2. Run `python tools/convert_pdfs.py`. Fix structural OCR problems in `Directives/corrections/`, work through the checklist in `review/`, proofread the Markdown against the PDF, and record the reviewer in `Directives/manifest.yaml` (`verified_by`).
3. Run `python tools/build.py`, then `python tools/validate.py`.
4. Re-run the evals, update `CHANGELOG.md` with the new corpus date, and tag a release.

## Licence
The tools, guides and other original work here are under the [MIT licence](LICENSE). It does not cover the directive texts in `skills/ecma-directives/references/directives/` and `Directives/annexes/`, which are ECMA's official documents converted to Markdown. Check the official versions published by ECMA before relying on them.
