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
| `sources/` | Official PDFs (kept local, not committed) and `manifest.yaml` with hashes and metadata |
| `adapters/` | Generated packages for ChatGPT, Gemini, Cursor, Copilot and a generic system prompt |
| `tools/` | `convert_pdfs.py`, `build.py`, `validate.py` |
| `evals/` | Question set with expected citations, plus results per platform |

## Installation
_To be completed at release (Claude Code, Claude.ai, Codex, ChatGPT Custom GPT, Gemini, Cursor, Copilot)._

## Updating the corpus
1. Add the new official PDF to `sources/`.
2. Run `python tools/convert_pdfs.py`, then proofread the Markdown against the PDF and record the reviewer in `manifest.yaml`.
3. Run `python tools/build.py`, then `python tools/validate.py`.
4. Re-run the evals, update `CHANGELOG.md` with the new corpus date, and tag a release.
