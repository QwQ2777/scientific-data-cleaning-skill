#!/usr/bin/env python3
"""Phase 0/1 Forensic Inspector & Auto-Rules Synthesizer for Scientific Data Cleaning.

Inventories an input directory, snapshots raw files with SHA-256 checksums,
parses case metadata / output_contract, performs byte-level and structural
forensics on tabular inputs (CSV/TSV/TXT/DATA/JSON/JSONL/XLSX/SQLite) using
Python stdlib, and synthesizes a dictionary-aware /app/work/auto_rules.json
starting configuration (preserving imputation_policy='forbid').
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import sys
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ENGINE_VERSION = "2.0.0"

MOJIBAKE_PATTERNS: Dict[str, str] = {
    "Î¼": "μ (UTF-8 Greek mu decoded as Latin-1/CP1252)",
    "Âµ": "µ (UTF-8 micro sign decoded as Latin-1/CP1252)",
    "Â±": "± (UTF-8 plus-minus decoded as Latin-1/CP1252)",
    "Â°": "° (UTF-8 degree sign decoded as Latin-1/CP1252)",
    "Ã—": "× (UTF-8 multiplication sign decoded as Latin-1/CP1252)",
    "âˆ’": "− (UTF-8 minus sign decoded as Latin-1/CP1252)",
    "â€“": "– (UTF-8 en-dash decoded as Latin-1/CP1252)",
    "â€”": "— (UTF-8 em-dash decoded as Latin-1/CP1252)",
    "â‰¤": "≤ (UTF-8 less-equal decoded as Latin-1/CP1252)",
    "â‰¥": "≥ (UTF-8 greater-equal decoded as Latin-1/CP1252)",
    "â€‹": "ZWSP (UTF-8 zero-width space decoded as Latin-1/CP1252)",
    "ï»¿": "UTF-8 BOM decoded as Latin-1/CP1252",
    "Â ": "NBSP (UTF-8 non-breaking space decoded as Latin-1/CP1252)",
    "\ufffd": "Unicode replacement character (prior lossy decoding)",
}

MOJIBAKE_CLEAN_PAIRS: List[Tuple[str, str]] = [
    ("ï»¿", ""),
    ("Î¼", "μ"),
    ("Âµ", "µ"),
    ("Â±", "±"),
    ("Â°", "°"),
    ("Ã—", "×"),
    ("âˆ’", "−"),
    ("â€“", "–"),
    ("â€”", "—"),
    ("â‰¤", "≤"),
    ("â‰¥", "≥"),
    ("â€‹", ""),
    ("Â\u00a0", " "),
    ("Â ", " "),
]

SUSPICIOUS_MISSING_RE = re.compile(
    r"^(?:na|n/a|nan|null|none|nd|n\.d\.|bdl|blq|nr|not\s*reported|"
    r"not\s*available|not\s*detected|unmeasured|missing|-|--|—|–|\.|"
    r"\?|<lod|<loq|<dl|below\s+lod|below\s+loq|-999|-9999|9999|99999|-99)$",
    re.IGNORECASE,
)
NON_SENTINEL_MISSING_RE = re.compile(
    r"^(?:na|n/a|nan|null|none|nd|n\.d\.|n/d|bdl|blq|nr|not\s*reported|"
    r"not\s*available|not\s*detected|not\s*applicable|unmeasured|missing|"
    r"-|--|—|–|\.|\?|<lod|<loq|<dl|below\s+lod|below\s+loq)$",
    re.IGNORECASE,
)
CENSORED_RE = re.compile(r"^[<>≤≥]=?\s*[+-]?\d")
FOOTNOTE_RE = re.compile(r"[*†‡§¶¹²³⁴⁵⁶⁷⁸⁹⁰]+$")
PLUS_MINUS_RE = re.compile(r"[±]|(?:\+/-)")
INLINE_UNIT_RE = re.compile(
    r"^[+-]?\d+(?:[.,]\d+)?(?:[eE][+-]?\d+)?\s*(?:%|‰|ppm|ppb|"
    r"[munµμkcMG]?[gLmMsSVWJKN]|mg/L|μg/mL|µg/mL|ug/mL|ng/mL|mmol/L|"
    r"μmol/L|µmol/L|umol/L|mg/dL|kPa|MPa|mmHg|°C|°F|degC|K)\b"
)
SCI_UNICODE_RE = re.compile(r"\d\s*[×xX*]\s*10(?:\^|\*\*|[⁻⁺⁰¹²³⁴⁵⁶⁷⁸⁹]+)")
DATE_LIKE_RE = re.compile(
    r"^(?:\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/]\d{1,2}[-/]\d{2,4}|"
    r"\d{1,2}-[A-Za-z]{3}-\d{2,4})(?:[T\s]\d{1,2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?)?$"
)
FULLWIDTH_TRANS = str.maketrans(
    {chr(c): chr(c - 0xFEE0) for c in range(0xFF01, 0xFF5F)} | {"\u3000": " "}
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def clean_header_preview(h: str) -> str:
    s = h.lstrip("\ufeff").replace("\x00", "")
    for bad, good in MOJIBAKE_CLEAN_PAIRS:
        s = s.replace(bad, good)
    s = re.sub(r"[\u200b\u200c\u200d\ufeff]", "", s)
    s = s.replace("\u00a0", " ").replace("\u202f", " ").translate(FULLWIDTH_TRANS)
    return s.strip()


def detect_bom(raw: bytes) -> Optional[str]:
    if raw.startswith(b"\xef\xbb\xbf"):
        return "UTF-8-BOM"
    if raw.startswith(b"\xff\xfe\x00\x00"):
        return "UTF-32LE-BOM"
    if raw.startswith(b"\x00\x00\xfe\xff"):
        return "UTF-32BE-BOM"
    if raw.startswith(b"\xff\xfe"):
        return "UTF-16LE-BOM"
    if raw.startswith(b"\xfe\xff"):
        return "UTF-16BE-BOM"
    return None


def decode_bytes_forensic(raw: bytes) -> Tuple[str, str, List[str]]:
    """Decode bytes while recording detected encoding and warnings."""
    warnings: List[str] = []
    bom = detect_bom(raw)
    if bom == "UTF-8-BOM":
        try:
            return raw.decode("utf-8-sig"), "utf-8-sig", ["bom_present:UTF-8-BOM"]
        except UnicodeDecodeError:
            warnings.append("utf8_bom_present_but_invalid_utf8_payload")
    elif bom in ("UTF-16LE-BOM", "UTF-16BE-BOM"):
        try:
            return raw.decode("utf-16"), "utf-16", [f"bom_present:{bom}"]
        except UnicodeDecodeError:
            warnings.append(f"{bom}_decode_failed")
    elif bom in ("UTF-32LE-BOM", "UTF-32BE-BOM"):
        try:
            return raw.decode("utf-32"), "utf-32", [f"bom_present:{bom}"]
        except UnicodeDecodeError:
            warnings.append(f"{bom}_decode_failed")

    if len(raw) >= 4 and b"\x00" in raw[:200]:
        even_nuls = sum(1 for i in range(0, min(len(raw), 400), 2) if raw[i] == 0)
        odd_nuls = sum(1 for i in range(1, min(len(raw), 400), 2) if raw[i] == 0)
        sample_pairs = min(len(raw), 400) // 2
        if sample_pairs > 0:
            if odd_nuls / sample_pairs > 0.4 and even_nuls / sample_pairs < 0.1:
                try:
                    return raw.decode("utf-16-le"), "utf-16-le", ["bomless_utf16le_detected"]
                except UnicodeDecodeError:
                    pass
            elif even_nuls / sample_pairs > 0.4 and odd_nuls / sample_pairs < 0.1:
                try:
                    return raw.decode("utf-16-be"), "utf-16-be", ["bomless_utf16be_detected"]
                except UnicodeDecodeError:
                    pass

    for enc in ("utf-8", "gb18030", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            if enc != "utf-8":
                warnings.append(f"non_utf8_encoding:{enc}")
            return text, enc, warnings
        except UnicodeDecodeError:
            continue

    warnings.append("fallback_utf8_replace_lossy")
    return raw.decode("utf-8", errors="replace"), "utf-8-lossy", warnings


def scan_text_anomalies(raw: bytes, text: str) -> Dict[str, Any]:
    nul_count = raw.count(b"\x00")
    crlf_count = text.count("\r\n")
    bare_cr_count = text.count("\r") - crlf_count
    bare_lf_count = text.count("\n") - crlf_count
    endings = []
    if crlf_count:
        endings.append("CRLF")
    if bare_lf_count:
        endings.append("LF")
    if bare_cr_count:
        endings.append("CR")
    line_ending = "MIXED:" + "+".join(endings) if len(endings) > 1 else (endings[0] if endings else "NONE")

    ctrl_chars = Counter()
    zw_chars = Counter()
    nbsp_count = 0
    fullwidth_count = 0
    unicode_minus_count = 0
    for ch in text:
        cp = ord(ch)
        if cp < 32 and ch not in ("\t", "\n", "\r"):
            ctrl_chars[f"U+{cp:04X}"] += 1
        elif ch in ("\u200b", "\u200c", "\u200d", "\ufeff"):
            zw_chars[f"U+{cp:04X}"] += 1
        elif ch in ("\u00a0", "\u202f"):
            nbsp_count += 1
        elif 0xFF01 <= cp <= 0xFF5E or cp == 0x3000:
            fullwidth_count += 1
        elif ch == "\u2212":
            unicode_minus_count += 1

    mojibake_hits = {}
    for seq, desc in MOJIBAKE_PATTERNS.items():
        cnt = text.count(seq)
        if cnt:
            mojibake_hits[seq] = {"count": cnt, "likely_meaning": desc}

    return {
        "bom": detect_bom(raw),
        "nul_byte_count": nul_count,
        "line_ending": line_ending,
        "control_chars": dict(ctrl_chars),
        "zero_width_or_mid_bom_chars": dict(zw_chars),
        "nbsp_count": nbsp_count,
        "fullwidth_char_count": fullwidth_count,
        "unicode_minus_count": unicode_minus_count,
        "mojibake_hits": mojibake_hits,
    }


def profile_columns_from_rows(headers: List[str], data_rows: List[List[str]]) -> List[Dict[str, Any]]:
    col_profiles: List[Dict[str, Any]] = []
    non_blank_rows = [r for r in data_rows if not all(str(c).strip() == "" for c in r)]
    for col_idx, h in enumerate(headers):
        vals = [str(r[col_idx]) if col_idx < len(r) and r[col_idx] is not None else "" for r in non_blank_rows]
        non_empty = [v for v in vals if v.strip() != ""]
        stripped = [v.strip() for v in non_empty]
        suspicious_missing = Counter(v for v in stripped if SUSPICIOUS_MISSING_RE.match(v))
        censored = [v for v in stripped if CENSORED_RE.match(v)]
        footnotes = [v for v in stripped if FOOTNOTE_RE.search(v) and any(ch.isdigit() for ch in v)]
        plus_minus = [v for v in stripped if PLUS_MINUS_RE.search(v)]
        inline_units = [v for v in stripped if INLINE_UNIT_RE.match(v)]
        sci_unicode = [v for v in stripped if SCI_UNICODE_RE.search(v)]
        date_like = [v for v in stripped if DATE_LIKE_RE.match(v)]

        col_profiles.append({
            "index": col_idx,
            "raw_header": h,
            "cleaned_header_preview": clean_header_preview(h),
            "non_empty_count": len(non_empty),
            "blank_count": len(vals) - len(non_empty),
            "all_null": len(vals) > 0 and len(non_empty) == 0,
            "distinct_non_empty": len(set(stripped)),
            "sample_values": list(dict.fromkeys(stripped))[:8],
            "suspicious_missing_tokens": dict(suspicious_missing.most_common(10)),
            "censored_token_count": len(censored),
            "censored_samples": censored[:5],
            "footnote_marked_numeric_count": len(footnotes),
            "footnote_samples": footnotes[:5],
            "plus_minus_count": len(plus_minus),
            "inline_unit_count": len(inline_units),
            "inline_unit_samples": inline_units[:5],
            "unicode_sci_notation_count": len(sci_unicode),
            "date_like_count": len(date_like),
        })
    return col_profiles


def detect_delimiter_and_header(lines: List[str], ext: str) -> Tuple[str, int, List[str]]:
    """Detect delimiter and potential preamble lines before the header."""
    candidates = ["\t", ",", ";", "|"]
    non_empty = [(idx, ln) for idx, ln in enumerate(lines[:50]) if ln.strip()]
    if not non_empty:
        return ("," if ext != ".tsv" else "\t"), 0, []

    best_delim = "\t" if ext in (".tsv", ".tab") else ","
    best_score = -1.0
    best_header_idx = non_empty[0][0]
    notes: List[str] = []

    for delim in candidates:
        widths = []
        for idx, ln in non_empty:
            if ln.lstrip().startswith("#"):
                widths.append((idx, 0))
                continue
            try:
                parsed = next(csv.reader([ln], delimiter=delim))
                widths.append((idx, len(parsed)))
            except csv.Error:
                widths.append((idx, 1))
        multi_widths = [w for _, w in widths if w >= 2]
        if not multi_widths:
            continue
        mode_w, mode_cnt = Counter(multi_widths).most_common(1)[0]
        consistency = mode_cnt / max(len(multi_widths), 1)
        score = mode_cnt * consistency * (1.0 + min(mode_w, 20) * 0.05)
        if score > best_score:
            best_score = score
            best_delim = delim
            for idx, w in widths:
                if w == mode_w:
                    best_header_idx = idx
                    break

    if best_header_idx > 0:
        notes.append(f"detected_preamble_lines_before_header:{best_header_idx}")
    return best_delim, best_header_idx, notes


def inspect_delimited_text(text: str, ext: str) -> Dict[str, Any]:
    clean_text = text.replace("\x00", "")
    lines = clean_text.splitlines()
    if not any(ln.strip() for ln in lines):
        return {
            "format": "delimited",
            "status": "empty_file",
            "total_lines": len(lines),
            "data_rows": 0,
            "headers": [],
            "anomalies": ["empty_or_whitespace_only_file"],
        }

    delim, header_idx, notes = detect_delimiter_and_header(lines, ext)
    body_text = "\n".join(lines[header_idx:])
    reader = csv.reader(io.StringIO(body_text), delimiter=delim)
    rows: List[List[str]] = []
    parse_errors: List[Dict[str, Any]] = []
    try:
        for r in reader:
            rows.append(r)
    except csv.Error as exc:
        parse_errors.append({"error": str(exc), "rows_parsed_before_error": len(rows)})

    if not rows:
        return {
            "format": "delimited",
            "delimiter": delim,
            "header_line_index_0based": header_idx,
            "status": "no_rows_parsed",
            "parse_errors": parse_errors,
        }

    headers = rows[0]
    data_rows = rows[1:]
    header_issues: List[str] = []
    if any(h.startswith("\ufeff") for h in headers):
        header_issues.append("bom_attached_to_header")
    if any(h != h.strip() for h in headers):
        header_issues.append("leading_or_trailing_whitespace_in_header")
    if any(h.strip() == "" for h in headers):
        header_issues.append("empty_header_name")
    dup_headers = [k for k, v in Counter(h.strip() for h in headers).items() if v > 1 and k]
    if dup_headers:
        header_issues.append(f"duplicate_headers:{dup_headers}")

    expected_cols = len(headers)
    ragged_rows = []
    blank_rows = []
    valid_rows: List[List[str]] = []
    for i, r in enumerate(data_rows, start=header_idx + 2):
        if all(c.strip() == "" for c in r):
            blank_rows.append(i)
        elif len(r) != expected_cols:
            ragged_rows.append({"line_1based": i, "actual_cols": len(r), "expected_cols": expected_cols, "preview": r[:5]})
        else:
            valid_rows.append(r)

    col_profiles = profile_columns_from_rows(headers, valid_rows)

    return {
        "format": "delimited",
        "delimiter": "\\t" if delim == "\t" else delim,
        "header_line_index_0based": header_idx,
        "preamble_preview": lines[:header_idx] if header_idx > 0 else [],
        "notes": notes,
        "headers": headers,
        "header_issues": header_issues,
        "total_lines": len(lines),
        "raw_data_rows": len(data_rows),
        "blank_row_lines_1based": blank_rows[:50],
        "blank_row_count": len(blank_rows),
        "ragged_row_count": len(ragged_rows),
        "ragged_row_samples": ragged_rows[:20],
        "parse_errors": parse_errors,
        "columns": col_profiles,
    }


def _col_letters_to_idx(cell_ref: str) -> Optional[int]:
    m = re.match(r"^([A-Za-z]+)", cell_ref or "")
    if not m:
        return None
    idx = 0
    for ch in m.group(1).upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def extract_xlsx_sheets_stdlib(path: Path) -> Tuple[str, List[Dict[str, Any]]]:
    """Read all sheets and rows from XLSX using openpyxl if present, else pure stdlib XML."""
    try:
        import openpyxl  # type: ignore

        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        sheets = []
        for name in wb.sheetnames:
            ws = wb[name]
            all_rows: List[List[str]] = []
            for row in ws.iter_rows(values_only=True):
                all_rows.append(["" if v is None else str(v) for v in row])
            while all_rows and all(c.strip() == "" for c in all_rows[-1]):
                all_rows.pop()
            sheets.append({"name": name, "rows": all_rows})
        wb.close()
        return "openpyxl", sheets
    except Exception:
        pass

    with zipfile.ZipFile(path, "r") as zf:
        names = zf.namelist()
        shared_strings: List[str] = []
        if "xl/sharedStrings.xml" in names:
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in root.iter():
                if si.tag.endswith("}si") or si.tag == "si":
                    texts = [t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t"]
                    shared_strings.append("".join(texts))

        # Map workbook sheet names if possible
        sheet_names_map: Dict[str, str] = {}
        if "xl/workbook.xml" in names:
            wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
            s_idx = 1
            for el in wb_root.iter():
                if el.tag.endswith("}sheet") or el.tag == "sheet":
                    sname = el.attrib.get("name", f"Sheet{s_idx}")
                    sheet_names_map[f"xl/worksheets/sheet{s_idx}.xml"] = sname
                    s_idx += 1

        sheet_files = sorted(n for n in names if re.match(r"xl/worksheets/sheet\d+\.xml$", n))
        sheets = []
        for sf in sheet_files:
            root = ET.fromstring(zf.read(sf))
            all_rows = []
            for row_el in root.iter():
                if not (row_el.tag.endswith("}row") or row_el.tag == "row"):
                    continue
                vals_by_idx: Dict[int, str] = {}
                next_idx = 0
                for c_el in row_el:
                    if not (c_el.tag.endswith("}c") or c_el.tag == "c"):
                        continue
                    c_idx = _col_letters_to_idx(c_el.attrib.get("r", ""))
                    if c_idx is None:
                        c_idx = next_idx
                    next_idx = c_idx + 1
                    t_attr = c_el.attrib.get("t", "")
                    v_el = next((ch for ch in c_el if ch.tag.endswith("}v") or ch.tag == "v"), None)
                    is_el = next((ch for ch in c_el if ch.tag.endswith("}is") or ch.tag == "is"), None)
                    if t_attr == "s" and v_el is not None and v_el.text and v_el.text.isdigit():
                        idx = int(v_el.text)
                        val = shared_strings[idx] if idx < len(shared_strings) else v_el.text
                    elif t_attr == "inlineStr" and is_el is not None:
                        val = "".join(x.text or "" for x in is_el.iter() if x.tag.endswith("}t") or x.tag == "t")
                    elif v_el is not None:
                        val = v_el.text or ""
                    else:
                        val = ""
                    vals_by_idx[c_idx] = val
                if vals_by_idx:
                    max_col = max(vals_by_idx.keys())
                    all_rows.append([vals_by_idx.get(i, "") for i in range(max_col + 1)])
                else:
                    all_rows.append([])
            sheets.append({"name": sheet_names_map.get(sf, sf), "sheet_xml": sf, "rows": all_rows})
        return "stdlib_xml", sheets


def inspect_xlsx_stdlib(path: Path) -> Dict[str, Any]:
    """Inspect XLSX sheets and profile the primary non-empty sheet."""
    try:
        reader_name, raw_sheets = extract_xlsx_sheets_stdlib(path)
        sheets_summary = []
        primary_structure: Optional[Dict[str, Any]] = None
        for sh in raw_sheets:
            rows = sh["rows"]
            non_empty_rows = [r for r in rows if any(str(c).strip() != "" for c in r)]
            sheets_summary.append({
                "name": sh["name"],
                "row_count": len(rows),
                "non_empty_row_count": len(non_empty_rows),
                "preview_rows": rows[:5],
            })
            if primary_structure is None and non_empty_rows:
                headers = non_empty_rows[0]
                data_rows = non_empty_rows[1:]
                primary_structure = {
                    "primary_sheet": sh["name"],
                    "headers": headers,
                    "raw_data_rows": len(data_rows),
                    "columns": profile_columns_from_rows(headers, data_rows),
                }
        out: Dict[str, Any] = {"format": "xlsx", "reader": reader_name, "sheets": sheets_summary}
        if primary_structure:
            out["structure"] = {"format": "xlsx", **primary_structure}
        return out
    except Exception as exc:
        return {"format": "xlsx", "error": f"xlsx_inspect_failed:{exc}"}


def _connect_sqlite_ro(path: Path) -> sqlite3.Connection:
    try:
        uri = path.resolve().as_uri() + "?mode=ro"
        return sqlite3.connect(uri, uri=True)
    except Exception:
        return sqlite3.connect(str(path))


def inspect_sqlite_stdlib(path: Path) -> Dict[str, Any]:
    """Inspect SQLite database tables, schemas, foreign keys, and profile primary table."""
    try:
        conn = _connect_sqlite_ro(path)
        cur = conn.cursor()
        tables_raw = cur.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        table_names = [r[0] for r in tables_raw]
        tables_info: List[Dict[str, Any]] = []
        primary_table_name: Optional[str] = None
        best_score = -1

        for tname in table_names:
            q_name = '"' + tname.replace('"', '""') + '"'
            pragma_cols = cur.execute(f"PRAGMA table_info({q_name})").fetchall()
            fks = cur.execute(f"PRAGMA foreign_key_list({q_name})").fetchall()
            row_cnt = cur.execute(f"SELECT COUNT(*) FROM {q_name}").fetchone()[0]
            sample_rows = cur.execute(f"SELECT * FROM {q_name} LIMIT 1000").fetchall()
            headers = [c[1] for c in pragma_cols]
            pk_cols = [c[1] for c in sorted(pragma_cols, key=lambda x: x[5]) if c[5] > 0]
            str_rows = [["" if v is None else str(v) for v in r] for r in sample_rows]

            t_entry = {
                "table_name": tname,
                "row_count": row_cnt,
                "columns_schema": [
                    {"cid": c[0], "name": c[1], "declared_type": c[2], "notnull": bool(c[3]), "pk_index": c[5]}
                    for c in pragma_cols
                ],
                "declared_primary_key": pk_cols,
                "foreign_keys": [{"from": fk[3], "table": fk[2], "to": fk[4]} for fk in fks],
                "preview_rows": str_rows[:5],
                "columns": profile_columns_from_rows(headers, str_rows),
            }
            tables_info.append(t_entry)

            is_meta = any(k in tname.lower() for k in ("meta", "dict", "unit", "schema", "readme", "lookup", "rule"))
            score = (0 if is_meta else 100000) + int(row_cnt) * max(len(headers), 1)
            if score > best_score and len(headers) >= 1:
                best_score = score
                primary_table_name = tname

        conn.close()
        primary_tbl = next((t for t in tables_info if t["table_name"] == primary_table_name), None)
        out: Dict[str, Any] = {
            "format": "sqlite",
            "table_names": table_names,
            "primary_table": primary_table_name,
            "tables": tables_info,
        }
        if primary_tbl:
            out["structure"] = {
                "format": "sqlite",
                "sqlite_table": primary_tbl["table_name"],
                "headers": [c["name"] for c in primary_tbl["columns_schema"]],
                "declared_primary_key": primary_tbl["declared_primary_key"],
                "raw_data_rows": primary_tbl["row_count"],
                "columns": primary_tbl["columns"],
            }
        return out
    except Exception as exc:
        return {"format": "sqlite", "error": f"sqlite_inspect_failed:{exc}"}


def classify_file(rel_path: str) -> str:
    low = rel_path.lower()
    name = Path(low).name
    ext = Path(low).suffix
    if name == "case.json":
        return "case_metadata"
    if name == "task.md":
        return "task_prompt"
    if ext in (".db", ".sqlite", ".sqlite3"):
        return "tabular_data"
    if any(k in low for k in ("dict", "schema", "rule", "qc", "workorder", "work_order", "spec", "unit")):
        return "dictionary_or_rules"
    if ext in (".csv", ".tsv", ".tab", ".data", ".xlsx", ".xls", ".jsonl", ".ndjson"):
        return "tabular_data"
    if ext == ".pdf":
        return "pdf_source"
    if ext in (".json", ".yaml", ".yml", ".md", ".txt"):
        return "text_or_config"
    return "other"


def _harvest_dictionary_hints(input_dir: Path, files: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Harvest explicit schema, unit, sentinel, and QC hints from JSON/CSV dictionary files."""
    hints: Dict[str, Any] = {
        "primary_key": [],
        "column_map": {},
        "columns": {},
        "custom_unit_conversions": {},
        "source_files": [],
    }
    for f_entry in files:
        if f_entry.get("role") not in ("dictionary_or_rules", "text_or_config"):
            continue
        p = Path(f_entry["absolute_path"])
        ext = p.suffix.lower()
        try:
            if ext == ".json":
                obj = json.loads(p.read_text(encoding="utf-8-sig"))
                if not isinstance(obj, dict):
                    continue
                hints["source_files"].append(f_entry["relative_path"])
                pk = obj.get("primary_key") or obj.get("primary_keys") or obj.get("key_columns")
                if isinstance(pk, list) and pk and not hints["primary_key"]:
                    hints["primary_key"] = [str(x) for x in pk]
                cmap = obj.get("column_map") or obj.get("header_map")
                if isinstance(cmap, dict):
                    hints["column_map"].update({str(k): str(v) for k, v in cmap.items()})
                if isinstance(obj.get("custom_unit_conversions"), dict):
                    hints["custom_unit_conversions"].update(obj["custom_unit_conversions"])

                col_container = (
                    obj.get("columns")
                    or obj.get("fields")
                    or obj.get("variables")
                    or obj.get("metrics")
                    or obj.get("dictionary")
                )
                items: List[Tuple[str, Dict[str, Any]]] = []
                if isinstance(col_container, dict):
                    items = [(str(k), v) for k, v in col_container.items() if isinstance(v, dict)]
                elif isinstance(col_container, list):
                    for it in col_container:
                        if isinstance(it, dict):
                            cname = it.get("name") or it.get("column") or it.get("canonical_name") or it.get("field")
                            if cname:
                                items.append((str(cname), it))
                for cname, meta in items:
                    aliases = meta.get("aliases") or meta.get("raw_headers") or []
                    if isinstance(meta.get("raw_header"), str):
                        aliases = list(aliases) + [meta["raw_header"]]
                    for al in aliases:
                        hints["column_map"][str(al)] = cname
                    ch: Dict[str, Any] = hints["columns"].setdefault(cname, {})
                    for src_k, dst_k in (
                        ("dtype", "dtype"),
                        ("type", "dtype"),
                        ("data_type", "dtype"),
                        ("target_unit", "target_unit"),
                        ("standard_unit", "target_unit"),
                        ("canonical_unit", "target_unit"),
                        ("unit_column", "unit_column"),
                        ("unit_col", "unit_column"),
                        ("precision_digits", "precision_digits"),
                        ("decimals", "precision_digits"),
                    ):
                        if meta.get(src_k) is not None and dst_k not in ch:
                            ch[dst_k] = meta[src_k]
                    sents = meta.get("sentinel_values") or meta.get("sentinels")
                    if isinstance(sents, list) and sents:
                        ch["sentinel_values"] = [str(x) for x in sents]
                    if meta.get("is_primary_key") is True and cname not in hints["primary_key"]:
                        hints["primary_key"].append(cname)
                    qc: Dict[str, Any] = ch.setdefault("qc_rules", {})
                    if isinstance(meta.get("qc_rules"), dict):
                        qc.update(meta["qc_rules"])
                    for src_q, dst_q in (
                        ("min_valid", "min_valid"),
                        ("min", "min_valid"),
                        ("lower_bound", "min_valid"),
                        ("max_valid", "max_valid"),
                        ("max", "max_valid"),
                        ("upper_bound", "max_valid"),
                        ("non_negative", "non_negative"),
                        ("integer_only", "integer_only"),
                    ):
                        if meta.get(src_q) is not None and dst_q not in qc:
                            qc[dst_q] = meta[src_q]
                    if isinstance(meta.get("allowed_values"), list):
                        ch["allowed_values"] = meta["allowed_values"]
            elif ext in (".csv", ".tsv"):
                raw = p.read_bytes()
                txt, _, _ = decode_bytes_forensic(raw)
                delim = "\t" if ext == ".tsv" else ","
                rows = list(csv.DictReader(io.StringIO(txt), delimiter=delim))
                if not rows:
                    continue
                low_keys = {k.lower().strip(): k for k in (rows[0].keys() if rows[0] else []) if k}
                name_k = next((low_keys[k] for k in ("column", "column_name", "field", "variable", "metric", "canonical_name", "name") if k in low_keys), None)
                if not name_k:
                    continue
                hints["source_files"].append(f_entry["relative_path"])
                for r in rows:
                    cname = (r.get(name_k) or "").strip()
                    if not cname:
                        continue
                    ch = hints["columns"].setdefault(cname, {})
                    for cand, dst in (("raw_header", "raw_header"), ("type", "dtype"), ("dtype", "dtype"), ("target_unit", "target_unit"), ("standard_unit", "target_unit"), ("unit", "target_unit"), ("unit_column", "unit_column")):
                        if cand in low_keys and (r.get(low_keys[cand]) or "").strip():
                            val = r[low_keys[cand]].strip()
                            if dst == "raw_header":
                                hints["column_map"][val] = cname
                            else:
                                ch.setdefault(dst, val)
                    for b_cand, b_dst in (("min", "min_valid"), ("min_valid", "min_valid"), ("max", "max_valid"), ("max_valid", "max_valid")):
                        if b_cand in low_keys and (r.get(low_keys[b_cand]) or "").strip():
                            try:
                                float(r[low_keys[b_cand]].strip())
                                ch.setdefault("qc_rules", {})[b_dst] = float(r[low_keys[b_cand]].strip())
                            except ValueError:
                                pass
        except Exception:
            continue
    return hints


def _infer_col_dtype_from_samples(canon_name: str, col_prof: Dict[str, Any]) -> str:
    low_name = canon_name.lower()
    samples = col_prof.get("sample_values") or []
    if not samples:
        if any(k in low_name for k in ("_id", "id_", "code", "key")) or low_name in ("id", "study_id", "sample_id", "batch_id"):
            return "identifier"
        return "string"
    if col_prof.get("date_like_count", 0) > 0 and col_prof.get("date_like_count", 0) >= max(1, int(0.6 * min(len(samples), col_prof.get("non_empty_count", 1)))):
        return "date"
    if any(k in low_name for k in ("_id", "study_id", "sample_id", "batch_id", "patient_id", "subject_id", "record_id")) or low_name == "id":
        # Check if identifier has alphanumeric tokens
        if any(not re.match(r"^[+-]?\d+$", s) for s in samples):
            return "identifier"

    # Check if numeric tokens dominate after excluding missing/censored/footnotes/inline-units
    num_hits = 0
    int_hits = 0
    checked = 0
    for s in samples:
        st = s.strip()
        if not st or NON_SENTINEL_MISSING_RE.match(st):
            continue
        checked += 1
        st_clean = re.sub(r"[*†‡§¶¹²³⁴⁵⁶⁷⁸⁹⁰]+$", "", st).strip()
        st_clean = re.sub(r"^[<>≤≥]=?\s*", "", st_clean).strip()
        st_clean = st_clean.replace("−", "-").translate(FULLWIDTH_TRANS)
        if SCI_UNICODE_RE.search(st_clean) or INLINE_UNIT_RE.match(st_clean):
            num_hits += 1
            continue
        st_num = st_clean.replace(",", "") if re.match(r"^[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?$", st_clean) else st_clean
        try:
            d = Decimal(st_num)
            if not d.is_nan() and not d.is_infinite():
                num_hits += 1
                if d == d.to_integral_value() and "." not in st_num and "e" not in st_num.lower():
                    int_hits += 1
        except InvalidOperation:
            pass

    if checked > 0 and num_hits / checked >= 0.75:
        if int_hits == num_hits and (low_name in ("n", "count", "sample_n", "total_n", "age_years") or low_name.endswith(("_n", "_count"))):
            return "int"
        return "numeric"
    return "string"


def synthesize_auto_rules(report: Dict[str, Any], dict_hints: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Synthesize a clean, schema-valid /app/work/auto_rules.json for the primary tabular dataset."""
    tf_map: Dict[str, Any] = report.get("tabular_forensics") or {}
    if not tf_map:
        return None

    # Choose primary data file (prefer non-dictionary tabular_data with largest row count)
    role_by_rel = {f["relative_path"]: f.get("role") for f in report.get("files", [])}
    best_rel = None
    best_rows = -1
    for rel, tf in tf_map.items():
        st = tf.get("structure") or {}
        if not st:
            continue
        rows_cnt = int(st.get("raw_data_rows", st.get("record_count", 0)) or 0)
        bonus = 100000 if role_by_rel.get(rel) == "tabular_data" else 0
        if bonus + rows_cnt > best_rows:
            best_rows = bonus + rows_cnt
            best_rel = rel

    if best_rel is None:
        return None

    tf = tf_map[best_rel]
    st = tf.get("structure") or {}
    col_profiles = st.get("columns") or []
    raw_headers = st.get("headers") or st.get("keys") or [c.get("raw_header", "") for c in col_profiles]

    enc_used = tf.get("encoding")
    delim = st.get("delimiter")
    if delim == "\\t":
        delim = "\t"
    header_idx = int(st.get("header_line_index_0based", 0) or 0)

    column_map: Dict[str, str] = {}
    canonical_headers: List[str] = []
    hint_cmap = dict_hints.get("column_map") or {}
    hint_cmap_low = {k.lower().strip(): v for k, v in hint_cmap.items()}

    for rh in raw_headers:
        cleaned_h = clean_header_preview(rh)
        canon = (
            hint_cmap.get(rh)
            or hint_cmap.get(cleaned_h)
            or hint_cmap_low.get(cleaned_h.lower())
            or cleaned_h
        )
        if canon != rh:
            column_map[rh] = canon
        if canon not in canonical_headers:
            canonical_headers.append(canon)

    # Identify unit columns (e.g. conc_unit, unit, temp_unit)
    unit_cols = [c for c in canonical_headers if c.lower() == "unit" or c.lower().endswith("_unit") or c.lower().endswith("units")]

    columns_cfg: Dict[str, Dict[str, Any]] = {}
    prof_by_canon: Dict[str, Dict[str, Any]] = {}
    for idx, rh in enumerate(raw_headers):
        canon = column_map.get(rh, clean_header_preview(rh))
        if idx < len(col_profiles):
            prof_by_canon[canon] = col_profiles[idx]

    hint_cols = dict_hints.get("columns") or {}
    hint_cols_low = {k.lower(): v for k, v in hint_cols.items()}

    for canon in canonical_headers:
        prof = prof_by_canon.get(canon, {})
        h_meta = dict(hint_cols.get(canon) or hint_cols_low.get(canon.lower()) or {})
        dtype = h_meta.get("dtype") or _infer_col_dtype_from_samples(canon, prof)
        low_d = str(dtype).lower()
        if low_d in ("float", "double", "number", "decimal", "numeric", "continuous"):
            dtype = "numeric"
        elif low_d in ("int", "integer", "count"):
            dtype = "int"
        elif low_d in ("id", "identifier", "key"):
            dtype = "identifier"
        elif low_d in ("date", "datetime", "timestamp"):
            dtype = "date"
        else:
            dtype = "string"

        c_entry: Dict[str, Any] = {"dtype": dtype}
        if dtype in ("numeric", "int"):
            c_entry["measurement_level"] = "aggregate_summary" if dtype == "numeric" else "ratio"
            c_entry["imputation_policy"] = "forbid"
            if h_meta.get("unit_column") and h_meta["unit_column"] in canonical_headers:
                c_entry["unit_column"] = h_meta["unit_column"]
            else:
                # Auto-pair prefix_metric with prefix_unit or single unit column
                prefix = canon.split("_")[0].lower()
                paired_u = next((uc for uc in unit_cols if uc.lower() == f"{canon.lower()}_unit" or uc.lower() == f"{prefix}_unit"), None)
                if paired_u:
                    c_entry["unit_column"] = paired_u
            if h_meta.get("target_unit"):
                c_entry["target_unit"] = h_meta["target_unit"]
            if h_meta.get("precision_digits") is not None:
                c_entry["precision_digits"] = int(h_meta["precision_digits"])
            if h_meta.get("sentinel_values"):
                c_entry["sentinel_values"] = h_meta["sentinel_values"]

            qc_rules = dict(h_meta.get("qc_rules") or {})
            low_c = canon.lower()
            if dtype == "int":
                qc_rules.setdefault("integer_only", True)
            if any(tok in low_c for tok in ("sd", "se", "sem", "conc", "count", "sample_n", "weight", "mass", "volume")) or low_c in ("n", "sd", "se"):
                qc_rules.setdefault("non_negative", True)
            if qc_rules:
                qc_rules.setdefault("qc_action", "flag_only")
                c_entry["qc_rules"] = qc_rules
        else:
            c_entry["measurement_level"] = "nominal"
            if h_meta.get("allowed_values"):
                c_entry["allowed_values"] = h_meta["allowed_values"]

        columns_cfg[canon] = c_entry

    # Determine primary key
    pk_cols = [c for c in (dict_hints.get("primary_key") or st.get("declared_primary_key") or []) if c in canonical_headers]
    if not pk_cols:
        id_candidates = [
            c for c in canonical_headers
            if columns_cfg.get(c, {}).get("dtype") == "identifier"
            or c.lower() in ("id", "record_id", "row_id", "sample_id", "study_id", "group_id", "cohort", "arm", "batch_id", "timepoint")
        ]
        if id_candidates:
            pk_cols = id_candidates[:4]

    # Candidate aggregate cross-column invariants
    invariants: List[Dict[str, Any]] = []
    lower_to_canon = {c.lower(): c for c in canonical_headers}
    for c in canonical_headers:
        lc = c.lower()
        if lc.startswith("mean_"):
            suf = lc[len("mean_"):]
            if f"min_{suf}" in lower_to_canon:
                invariants.append({"id": f"INV_MIN_LE_MEAN_{suf.upper()}", "type": "order_le", "left": lower_to_canon[f"min_{suf}"], "right": c})
            if f"max_{suf}" in lower_to_canon:
                invariants.append({"id": f"INV_MEAN_LE_MAX_{suf.upper()}", "type": "order_le", "left": c, "right": lower_to_canon[f"max_{suf}"]})
        elif lc.endswith("_mean"):
            pre = lc[:-len("_mean")]
            if f"{pre}_min" in lower_to_canon:
                invariants.append({"id": f"INV_MIN_LE_MEAN_{pre.upper()}", "type": "order_le", "left": lower_to_canon[f"{pre}_min"], "right": c})
            if f"{pre}_max" in lower_to_canon:
                invariants.append({"id": f"INV_MEAN_LE_MAX_{pre.upper()}", "type": "order_le", "left": c, "right": lower_to_canon[f"{pre}_max"]})
    if "min" in lower_to_canon and "mean" in lower_to_canon:
        invariants.append({"id": "INV_MIN_LE_MEAN", "type": "order_le", "left": lower_to_canon["min"], "right": lower_to_canon["mean"]})
    if "mean" in lower_to_canon and "max" in lower_to_canon:
        invariants.append({"id": "INV_MEAN_LE_MAX", "type": "order_le", "left": lower_to_canon["mean"], "right": lower_to_canon["max"]})
    if "ci_low" in lower_to_canon and "ci_high" in lower_to_canon:
        invariants.append({"id": "INV_CI_BOUNDS", "type": "order_le", "left": lower_to_canon["ci_low"], "right": lower_to_canon["ci_high"]})

    auto_rules: Dict[str, Any] = {
        "schema_version": "2.0",
        "_auto_generated_from": best_rel,
        "_dictionary_sources_used": dict_hints.get("source_files", []),
        "_review_note": "Review against task.md, data dictionary, unit/QC rules, and source PDF before final cleaning run.",
        "table_nature": "published_aggregate",
        "workorder_authorized_imputation": False,
        "emit_status_columns": True,
        "emit_qc_flags_column": True,
        "encoding_repair": {
            "source_encoding": enc_used if enc_used and enc_used not in ("utf-8", "utf-8-lossy") else None,
            "delimiter": delim,
            "skip_preamble_lines": header_idx,
            "skip_footer_lines": 0,
            "strip_bom": True,
            "strip_nul": True,
            "repair_mojibake": True,
            "strip_zero_width": True,
            "strip_control_chars": True,
            "normalize_nbsp": True,
            "normalize_fullwidth": True,
            "normalize_unicode_nfc": True,
            "trim_whitespace": True,
        },
        "column_map": column_map,
        "primary_key": pk_cols,
        "deduplication": {
            "normalize_case": True,
            "collapse_whitespace": True,
            "normalize_separators": False,
            "conflict_policy": "keep_all_flagged",
            "tie_breakers": [],
        },
        "custom_unit_conversions": dict_hints.get("custom_unit_conversions", {}),
        "columns": columns_cfg,
        "cross_column_invariants": invariants,
        "explicit_cell_repairs": [],
    }
    if st.get("sqlite_table"):
        auto_rules["sqlite_table"] = st["sqlite_table"]
    if st.get("primary_sheet"):
        auto_rules["xlsx_sheet"] = st["primary_sheet"]
    return auto_rules


def inspect_case(input_dir: Path, work_dir: Path, case_json_path: Optional[Path], snapshot: bool) -> Dict[str, Any]:
    work_dir.mkdir(parents=True, exist_ok=True)
    snap_dir = work_dir / "raw_snapshot"
    if snapshot:
        snap_dir.mkdir(parents=True, exist_ok=True)

    report: Dict[str, Any] = {
        "engine_version": ENGINE_VERSION,
        "inspected_at_utc": datetime.now(timezone.utc).isoformat(),
        "input_dir": str(input_dir),
        "work_dir": str(work_dir),
        "snapshot_dir": str(snap_dir) if snapshot else None,
        "case_summary": {},
        "files": [],
        "tabular_forensics": {},
        "auto_rules_path": None,
        "primary_tabular_input": None,
        "errors": [],
    }

    if not input_dir.exists():
        report["errors"].append(f"input_dir_not_found:{input_dir}")
        return report

    cj = case_json_path if case_json_path else (input_dir / "case.json")
    if cj.exists():
        try:
            case_data = json.loads(cj.read_text(encoding="utf-8-sig"))
            report["case_summary"] = {
                "case_json_path": str(cj),
                "case_id": case_data.get("case_id") or case_data.get("id"),
                "top_level_keys": list(case_data.keys()),
                "output_contract": case_data.get("output_contract"),
            }
        except Exception as exc:
            report["errors"].append(f"case_json_parse_error:{exc}")

    for path in sorted(input_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(input_dir).as_posix()
        role = classify_file(rel)
        entry: Dict[str, Any] = {
            "relative_path": rel,
            "absolute_path": str(path),
            "role": role,
            "extension": path.suffix.lower(),
        }
        try:
            stat = path.stat()
            entry["size_bytes"] = stat.st_size
            entry["sha256"] = sha256_file(path)
            if snapshot:
                dest = snap_dir / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, dest)
                entry["snapshot_path"] = str(dest)
        except PermissionError as exc:
            entry["error"] = f"permission_denied:{exc}"
            report["errors"].append(f"permission_denied:{rel}")
            report["files"].append(entry)
            continue
        except OSError as exc:
            entry["error"] = f"read_error:{exc}"
            report["errors"].append(f"read_error:{rel}:{exc}")
            report["files"].append(entry)
            continue

        ext = path.suffix.lower()
        if ext in (".db", ".sqlite", ".sqlite3"):
            report["tabular_forensics"][rel] = inspect_sqlite_stdlib(path)
        elif ext in (".xlsx",):
            report["tabular_forensics"][rel] = inspect_xlsx_stdlib(path)
        elif ext in (".csv", ".tsv", ".tab", ".data", ".txt", ".json", ".jsonl", ".ndjson"):
            try:
                raw = path.read_bytes()
                text, enc, enc_warnings = decode_bytes_forensic(raw)
                byte_anomalies = scan_text_anomalies(raw, text)
                entry["detected_encoding"] = enc
                entry["encoding_warnings"] = enc_warnings
                entry["byte_anomalies"] = byte_anomalies
                if ext in (".csv", ".tsv", ".tab", ".data") or (ext == ".txt" and role == "tabular_data"):
                    report["tabular_forensics"][rel] = {
                        "encoding": enc,
                        "encoding_warnings": enc_warnings,
                        "byte_anomalies": byte_anomalies,
                        "structure": inspect_delimited_text(text, ext),
                    }
                elif ext in (".jsonl", ".ndjson"):
                    lines = [ln for ln in text.splitlines() if ln.strip()]
                    valid_objs = 0
                    bad_lines = []
                    records_preview: List[Dict[str, Any]] = []
                    keys: Counter[str] = Counter()
                    for idx, ln in enumerate(lines, start=1):
                        try:
                            obj = json.loads(ln)
                            valid_objs += 1
                            if isinstance(obj, dict):
                                keys.update(obj.keys())
                                if len(records_preview) < 1000:
                                    records_preview.append(obj)
                        except json.JSONDecodeError as je:
                            bad_lines.append({"line_1based": idx, "error": str(je)})
                    headers_j = list(keys.keys())
                    rows_j = [["" if r.get(h) is None else str(r.get(h)) for h in headers_j] for r in records_preview]
                    report["tabular_forensics"][rel] = {
                        "encoding": enc,
                        "byte_anomalies": byte_anomalies,
                        "structure": {
                            "format": "jsonl",
                            "record_count": valid_objs,
                            "bad_line_count": len(bad_lines),
                            "bad_line_samples": bad_lines[:10],
                            "key_counts": dict(keys),
                            "headers": headers_j,
                            "columns": profile_columns_from_rows(headers_j, rows_j),
                        },
                    }
                elif ext == ".json" and role != "case_metadata":
                    try:
                        obj = json.loads(text)
                        if isinstance(obj, list) and all(isinstance(it, dict) for it in obj[:50]):
                            headers_j = list(dict.fromkeys(k for item in obj[:200] if isinstance(item, dict) for k in item.keys()))
                            rows_j = [["" if r.get(h) is None else str(r.get(h)) for h in headers_j] for r in obj[:1000] if isinstance(r, dict)]
                            report["tabular_forensics"][rel] = {
                                "encoding": enc,
                                "byte_anomalies": byte_anomalies,
                                "structure": {
                                    "format": "json_array",
                                    "record_count": len(obj),
                                    "keys": headers_j,
                                    "headers": headers_j,
                                    "columns": profile_columns_from_rows(headers_j, rows_j),
                                },
                            }
                        elif isinstance(obj, dict):
                            entry["json_top_keys"] = list(obj.keys())[:30]
                    except json.JSONDecodeError as je:
                        entry["json_parse_error"] = str(je)
            except Exception as exc:
                entry["inspect_error"] = str(exc)

        report["files"].append(entry)

    # Synthesize /app/work/auto_rules.json from forensics + dictionary hints
    dict_hints = _harvest_dictionary_hints(input_dir, report["files"])
    auto_rules = synthesize_auto_rules(report, dict_hints)
    if auto_rules is not None:
        auto_rules_path = work_dir / "auto_rules.json"
        auto_rules_path.write_text(json.dumps(auto_rules, ensure_ascii=False, indent=2), encoding="utf-8")
        report["auto_rules_path"] = str(auto_rules_path)
        report["primary_tabular_input"] = auto_rules.get("_auto_generated_from")

    out_path = work_dir / "inspection_report.json"
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Forensic inspector for scientific data cleaning cases.")
    parser.add_argument("--input-dir", type=Path, default=Path("/input"), help="Read-only input directory.")
    parser.add_argument("--work-dir", type=Path, default=Path("/app/work"), help="Working directory for snapshots & report.")
    parser.add_argument("--case-json", type=Path, default=None, help="Optional explicit path to case.json.")
    parser.add_argument("--no-snapshot", action="store_true", help="Skip copying raw snapshot files.")
    args = parser.parse_args()

    report = inspect_case(args.input_dir, args.work_dir, args.case_json, snapshot=not args.no_snapshot)

    summary = {
        "case_id": report["case_summary"].get("case_id"),
        "output_contract_present": report["case_summary"].get("output_contract") is not None,
        "file_count": len(report["files"]),
        "files_by_role": dict(Counter(f["role"] for f in report["files"])),
        "tabular_files_inspected": list(report["tabular_forensics"].keys()),
        "primary_tabular_input": report.get("primary_tabular_input"),
        "auto_rules_path": report.get("auto_rules_path"),
        "errors": report["errors"],
        "inspection_report_path": str(args.work_dir / "inspection_report.json"),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if not report["errors"] else 1


if __name__ == "__main__":
    sys.exit(main())
