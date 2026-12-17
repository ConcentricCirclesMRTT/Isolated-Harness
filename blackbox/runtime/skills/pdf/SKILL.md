---
name: pdf
description: Extract or create PDF documents, including scanned pages and diagrams.
---

Inspect page count, size and text with pdfinfo, PyMuPDF or pdfplumber. Use one-based page numbers in references. For scans, render the relevant area at readable resolution, then use Tesseract with eng or chi_sim. Check dimensions and symbols against the page image.

Build vector pages with ReportLab. Use an embedded font that covers the text. Render the exported PDF with pdftoppm and check clipping, page breaks and missing characters. Put the finished PDF in /output.
