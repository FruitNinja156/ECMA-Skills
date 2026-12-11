# Source documents

Put the **official PDF** of each issued (in-force) ECMA directive here, plus
Capital Market Proclamation No. 1248/2021.

- No drafts or consultation papers.
- One file per directive. Any file name is fine; `tools/convert_pdfs.py` reads the number and title from the document.
- The PDFs are git-ignored. `manifest.yaml` (with sha256 hashes) is what gets committed, so every Markdown text
  in the skill can be traced back to an exact source file.
- Scanned PDFs (no text layer) are OCR'd with Tesseract when it is installed; otherwise they are reported as skipped.
