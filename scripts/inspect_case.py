#!/usr/bin/env python3
"""Phase 0/1 Forensic Inspector for Scientific Data Cleaning.

Inventories an input directory, snapshots raw files with SHA-256 checksums,
parses case metadata / output_contract, and performs byte-level and structural
forensics on tabular inputs (CSV/TSV/TXT/JSON/JSONL/XLSX) using Python stdlib.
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
import sys
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ENGINE_VERSION = "1.0.0"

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

SUSPICIOUS_MISSING_RE = re.compile(
    r"^(?:na|n/a|nan|null|none|nd|n\.d\.|bdl|blq|nr|not\s*reported|"
    r"not\s*available|not\s*detected|unmeasured|missing|-|--|—|–|\.|"
    r"\?|<lod|<loq|<dl|below\s+lod|below\s+loq|-999|-9999|9999|99999|-99)$",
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


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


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

    # Check UTF-16 without BOM heuristic (high proportion of NULs on even/odd bytes)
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


def detect_delimiter_and_header(lines: List[str], ext: str) -> Tuple[str, int, List[str]]:
    """Detect delimiter and potential preamble lines before the header."""
    candidates = ["\t", ",", ";", "|"]
    if ext == ".tsv" or ext == ".tab":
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
    for i, r in enumerate(data_rows, start=header_idx + 2):
        if all(c.strip() == "" for c in r):
            blank_rows.append(i)
        elif len(r) != expected_cols:
            ragged_rows.append({"line_1based": i, "actual_cols": len(r), "expected_cols": expected_cols, "preview": r[:5]})

    col_profiles: List[Dict[str, Any]] = []
    for col_idx, h in enumerate(headers):
        vals = [r[col_idx] if col_idx < len(r) else "" for r in data_rows if not all(c.strip() == "" for c in r)]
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


def inspect_xlsx_stdlib(path: Path) -> Dict[str, Any]:
    """Inspect XLSX sheets with openpyxl if available, else pure stdlib XML."""
    try:
        import openpyxl  # type: ignore

        wb = openpyxl.load_workbook(path, read_only=True, data_only=False)
        sheets = []
        for name in wb.sheetnames:
            ws = wb[name]
            preview = []
            row_count = 0
            for idx, row in enumerate(ws.iter_rows(values_only=True)):
                row_count += 1
                if idx < 5:
                    preview.append([None if v is None else str(v) for v in row[:20]])
            sheets.append({"name": name, "row_count": row_count, "preview_rows": preview})
        wb.close()
        return {"format": "xlsx", "reader": "openpyxl", "sheets": sheets}
    except Exception:
        pass

    # Pure stdlib fallback via zipfile + XML
    try:
        with zipfile.ZipFile(path, "r") as zf:
            names = zf.namelist()
            shared_strings: List[str] = []
            if "xl/sharedStrings.xml" in names:
                root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                for si in root.iter():
                    if si.tag.endswith("}si") or si.tag == "si":
                        texts = [t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t"]
                        shared_strings.append("".join(texts))
            sheet_files = sorted(n for n in names if re.match(r"xl/worksheets/sheet\d+\.xml$", n))
            sheets = []
            for sf in sheet_files:
                root = ET.fromstring(zf.read(sf))
                rows_preview = []
                row_count = 0
                for row_el in root.iter():
                    if row_el.tag.endswith("}row") or row_el.tag == "row":
                        row_count += 1
                        if len(rows_preview) < 5:
                            vals = []
                            for c_el in row_el:
                                if not (c_el.tag.endswith("}c") or c_el.tag == "c"):
                                    continue
                                t_attr = c_el.attrib.get("t", "")
                                v_el = next((ch for ch in c_el if ch.tag.endswith("}v") or ch.tag == "v"), None)
                                is_el = next((ch for ch in c_el if ch.tag.endswith("}is") or ch.tag == "is"), None)
                                if t_attr == "s" and v_el is not None and v_el.text and v_el.text.isdigit():
                                    idx = int(v_el.text)
                                    vals.append(shared_strings[idx] if idx < len(shared_strings) else v_el.text)
                                elif t_attr == "inlineStr" and is_el is not None:
                                    vals.append("".join(x.text or "" for x in is_el.iter() if x.tag.endswith("}t")))
                                elif v_el is not None:
                                    vals.append(v_el.text or "")
                                else:
                                    vals.append("")
                            rows_preview.append(vals[:20])
                sheets.append({"sheet_xml": sf, "row_count": row_count, "preview_rows": rows_preview})
            return {"format": "xlsx", "reader": "stdlib_xml", "sheets": sheets}
    except Exception as exc:
        return {"format": "xlsx", "error": f"xlsx_inspect_failed:{exc}"}


def classify_file(rel_path: str) -> str:
    low = rel_path.lower()
    name = Path(low).name
    ext = Path(low).suffix
    if name == "case.json":
        return "case_metadata"
    if name == "task.md":
        return "task_prompt"
    if any(k in low for k in ("dict", "schema", "rule", "qc", "workorder", "work_order", "spec", "unit")):
        return "dictionary_or_rules"
    if ext in (".csv", ".tsv", ".tab", ".xlsx", ".xls", ".jsonl", ".ndjson"):
        return "tabular_data"
    if ext == ".pdf":
        return "pdf_source"
    if ext in (".json", ".yaml", ".yml", ".md", ".txt"):
        return "text_or_config"
    return "other"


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
        "errors": [],
    }

    if not input_dir.exists():
        report["errors"].append(f"input_dir_not_found:{input_dir}")
        return report

    # Parse case.json if present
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
        if ext in (".csv", ".tsv", ".tab", ".txt", ".json", ".jsonl", ".ndjson"):
            try:
                raw = path.read_bytes()
                text, enc, enc_warnings = decode_bytes_forensic(raw)
                byte_anomalies = scan_text_anomalies(raw, text)
                entry["detected_encoding"] = enc
                entry["encoding_warnings"] = enc_warnings
                entry["byte_anomalies"] = byte_anomalies
                if ext in (".csv", ".tsv", ".tab") or (ext == ".txt" and role == "tabular_data"):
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
                    keys: Counter[str] = Counter()
                    for idx, ln in enumerate(lines, start=1):
                        try:
                            obj = json.loads(ln)
                            valid_objs += 1
                            if isinstance(obj, dict):
                                keys.update(obj.keys())
                        except json.JSONDecodeError as je:
                            bad_lines.append({"line_1based": idx, "error": str(je)})
                    report["tabular_forensics"][rel] = {
                        "encoding": enc,
                        "byte_anomalies": byte_anomalies,
                        "structure": {
                            "format": "jsonl",
                            "record_count": valid_objs,
                            "bad_line_count": len(bad_lines),
                            "bad_line_samples": bad_lines[:10],
                            "key_counts": dict(keys),
                        },
                    }
                elif ext == ".json" and role != "case_metadata":
                    try:
                        obj = json.loads(text)
                        if isinstance(obj, list):
                            keys_set = sorted({k for item in obj[:200] if isinstance(item, dict) for k in item.keys()})
                            report["tabular_forensics"][rel] = {
                                "encoding": enc,
                                "byte_anomalies": byte_anomalies,
                                "structure": {"format": "json_array", "record_count": len(obj), "keys": keys_set},
                            }
                        elif isinstance(obj, dict):
                            entry["json_top_keys"] = list(obj.keys())[:30]
                    except json.JSONDecodeError as je:
                        entry["json_parse_error"] = str(je)
            except Exception as exc:
                entry["inspect_error"] = str(exc)
        elif ext == ".xlsx":
            report["tabular_forensics"][rel] = inspect_xlsx_stdlib(path)

        report["files"].append(entry)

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
        "errors": report["errors"],
        "inspection_report_path": str(args.work_dir / "inspection_report.json"),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if not report["errors"] else 1


if __name__ == "__main__":
    sys.exit(main())
