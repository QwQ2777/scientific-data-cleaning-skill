#!/usr/bin/env python3
"""Source PDF Evidence Extraction & Page Rendering Helper.

Discovers PDF files under an input directory, detects available runtime tools
(pdftotext, pdftoppm, pypdf/pypdf2, pdfplumber, pymupdf/fitz), extracts
page-indexed text snippets matching keywords/table markers, and optionally
renders specific pages to PNG for visual verification of corrupted table cells
and footnotes.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


def detect_pdf_tools() -> Dict[str, Any]:
    tools: Dict[str, Any] = {
        "pdftotext": shutil.which("pdftotext"),
        "pdftoppm": shutil.which("pdftoppm"),
        "pdfinfo": shutil.which("pdfinfo"),
        "tesseract": shutil.which("tesseract"),
        "python_libs": {},
    }
    for mod in ("pypdf", "PyPDF2", "pdfplumber", "fitz"):
        try:
            __import__(mod)
            tools["python_libs"][mod] = True
        except ImportError:
            tools["python_libs"][mod] = False
    return tools


def extract_pages_text(pdf_path: Path, tools: Dict[str, Any]) -> Tuple[List[str], str]:
    # Prefer pdftotext -layout for preserving table columns
    if tools.get("pdftotext"):
        proc = subprocess.run(
            [tools["pdftotext"], "-layout", str(pdf_path), "-"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if proc.returncode == 0 and proc.stdout:
            pages = proc.stdout.split("\f")
            if pages and pages[-1].strip() == "":
                pages = pages[:-1]
            return pages, "pdftotext -layout"

    if tools["python_libs"].get("pdfplumber"):
        import pdfplumber  # type: ignore

        pages = []
        with pdfplumber.open(pdf_path) as pdf:
            for p in pdf.pages:
                pages.append(p.extract_text(layout=True) or "")
        return pages, "pdfplumber"

    if tools["python_libs"].get("fitz"):
        import fitz  # type: ignore

        doc = fitz.open(pdf_path)
        pages = [page.get_text("text") for page in doc]
        doc.close()
        return pages, "pymupdf"

    for mod_name in ("pypdf", "PyPDF2"):
        if tools["python_libs"].get(mod_name):
            mod = __import__(mod_name)
            reader = mod.PdfReader(str(pdf_path))
            return [p.extract_text() or "" for p in reader.pages], mod_name

    return [], "none_available"


def render_pages_png(pdf_path: Path, page_nums_1based: List[int], out_dir: Path, tools: Dict[str, Any], dpi: int = 200) -> List[str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    rendered: List[str] = []
    stem = pdf_path.stem
    if tools.get("pdftoppm"):
        for pno in page_nums_1based:
            prefix = out_dir / f"{stem}_page_{pno}"
            proc = subprocess.run(
                [tools["pdftoppm"], "-png", "-r", str(dpi), "-f", str(pno), "-l", str(pno), str(pdf_path), str(prefix)],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode == 0:
                for img in sorted(out_dir.glob(f"{stem}_page_{pno}*.png")):
                    rendered.append(str(img))
        return rendered

    if tools["python_libs"].get("fitz"):
        import fitz  # type: ignore

        doc = fitz.open(pdf_path)
        for pno in page_nums_1based:
            if 1 <= pno <= len(doc):
                pix = doc[pno - 1].get_pixmap(dpi=dpi)
                dest = out_dir / f"{stem}_page_{pno}.png"
                pix.save(str(dest))
                rendered.append(str(dest))
        doc.close()
    return rendered


def main() -> int:
    parser = argparse.ArgumentParser(description="Extract page-indexed text & table evidence from source PDFs.")
    parser.add_argument("--input-dir", type=Path, default=Path("/input"), help="Input directory to scan for PDFs.")
    parser.add_argument("--work-dir", type=Path, default=Path("/app/work/pdf_evidence"), help="Output directory for text & renders.")
    parser.add_argument("--search", action="append", default=[], help="Keyword/regex to locate relevant table pages (repeatable).")
    parser.add_argument("--render-pages", type=str, default="", help="Comma-separated 1-based page numbers to render as PNG.")
    args = parser.parse_args()

    tools = detect_pdf_tools()
    pdfs = sorted(args.input_dir.rglob("*.pdf")) if args.input_dir.exists() else []
    args.work_dir.mkdir(parents=True, exist_ok=True)

    render_list = [int(x.strip()) for x in args.render_pages.split(",") if x.strip().isdigit()]
    patterns = [re.compile(kw, re.IGNORECASE) for kw in (args.search or [r"table\s+\d+", r"footnote|note:|lod|loq|nd"])]

    summary: Dict[str, Any] = {
        "available_tools": tools,
        "pdfs_found": [str(p) for p in pdfs],
        "results": [],
    }

    for pdf in pdfs:
        pages, extractor = extract_pages_text(pdf, tools)
        full_txt_path = args.work_dir / f"{pdf.stem}_pages.txt"
        with full_txt_path.open("w", encoding="utf-8") as f:
            for idx, txt in enumerate(pages, start=1):
                f.write(f"===== PAGE {idx} =====\n{txt}\n\n")

        matches: List[Dict[str, Any]] = []
        empty_pages = 0
        for idx, txt in enumerate(pages, start=1):
            if not txt.strip():
                empty_pages += 1
                continue
            lines = txt.splitlines()
            for lno, ln in enumerate(lines, start=1):
                if any(pat.search(ln) for pat in patterns):
                    ctx_start = max(0, lno - 2)
                    ctx_end = min(len(lines), lno + 3)
                    matches.append({
                        "page_1based": idx,
                        "line_1based": lno,
                        "matched_line": ln[:200],
                        "context": "\n".join(lines[ctx_start:ctx_end])[:600],
                    })
                    if len(matches) >= 50:
                        break
            if len(matches) >= 50:
                break

        rendered = render_pages_png(pdf, render_list, args.work_dir, tools) if render_list else []
        summary["results"].append({
            "pdf": str(pdf),
            "extractor_used": extractor,
            "page_count": len(pages),
            "empty_text_pages_may_need_ocr": empty_pages,
            "extracted_text_file": str(full_txt_path),
            "match_count": len(matches),
            "matches_preview": matches[:15],
            "rendered_pngs": rendered,
        })

    out_json = args.work_dir / "pdf_evidence_summary.json"
    out_json.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
