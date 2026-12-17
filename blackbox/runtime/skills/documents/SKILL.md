---
name: documents
description: Read or generate Word documents and verify page layout.
---

Use python-docx to inspect paragraph styles, headings, tables and sections. Edit a copy under /output. Preserve unrelated content, page settings and headers. Use real headings, lists and tables.

Render a review copy using `soffice -env:UserInstallation=file:///tmp/lo-doc --headless --convert-to pdf --outdir /tmp /output/report.docx` with the actual file path. Inspect the PDF pages and reopen the DOCX to verify edits.
