#!/usr/bin/env python3
"""Rule-Driven Deterministic Scientific Data Cleaning & Audit Engine.

Zero mandatory third-party dependencies (pure Python 3 stdlib + Decimal).
Designed for published aggregate table transcriptions and scientific datasets:
- Immutable raw inputs (never modifies source files).
- Audited byte/encoding/mojibake/Unicode/footnote repairs.
- Strict missingness taxonomy (true_zero vs ND vs <LOD vs missing vs sentinel).
- Hard no-imputation guard by default (Revision 2 compliant).
- Lossless Decimal unit conversion with reversibility map and dimension guard.
- Composite primary-key exact, normalized, superset, and conflict deduplication.
- Per-metric physical QC bounds and aggregate-table cross-column invariants.
- Full cell-level change_log.jsonl, row_lineage.json, exceptions.json,
  run_manifest.json, and programmatic quality_report.{json,md}.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import os
import re
import sqlite3
import sys
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ENGINE_VERSION = "2.0.0"

# Exact Decimal unit registry: dimension -> canonical_unit -> factor to base SI unit
UNIT_DIMENSIONS: Dict[str, Dict[str, Decimal]] = {
    "mass_concentration": {
        "g/l": Decimal("1"),
        "kg/m3": Decimal("1"),
        "mg/ml": Decimal("1"),
        "mg/l": Decimal("1e-3"),
        "ug/ml": Decimal("1e-3"),
        "g/m3": Decimal("1e-3"),
        "ug/l": Decimal("1e-6"),
        "ng/ml": Decimal("1e-6"),
        "mg/m3": Decimal("1e-6"),
        "ng/l": Decimal("1e-9"),
        "pg/ml": Decimal("1e-9"),
        "ug/m3": Decimal("1e-9"),
        "pg/l": Decimal("1e-12"),
        "g/dl": Decimal("10"),
        "mg/dl": Decimal("1e-2"),
        "ug/dl": Decimal("1e-5"),
        "g/ml": Decimal("1000"),
    },
    "molar_concentration": {
        "mol/l": Decimal("1"),
        "m": Decimal("1"),
        "mmol/l": Decimal("1e-3"),
        "mm": Decimal("1e-3"),
        "mol/m3": Decimal("1e-3"),
        "umol/l": Decimal("1e-6"),
        "um": Decimal("1e-6"),
        "mmol/m3": Decimal("1e-6"),
        "nmol/l": Decimal("1e-9"),
        "nm": Decimal("1e-9"),
        "pmol/l": Decimal("1e-12"),
        "pm": Decimal("1e-12"),
    },
    "dimensionless_ratio": {
        "fraction": Decimal("1"),
        "1": Decimal("1"),
        "ratio": Decimal("1"),
        "%": Decimal("1e-2"),
        "percent": Decimal("1e-2"),
        "pct": Decimal("1e-2"),
        "permille": Decimal("1e-3"),
        "‰": Decimal("1e-3"),
        "ppm": Decimal("1e-6"),
        "ppb": Decimal("1e-9"),
        "ppt": Decimal("1e-12"),
    },
    "mass": {
        "t": Decimal("1e6"),
        "kg": Decimal("1e3"),
        "g": Decimal("1"),
        "mg": Decimal("1e-3"),
        "ug": Decimal("1e-6"),
        "ng": Decimal("1e-9"),
        "pg": Decimal("1e-12"),
        "lb": Decimal("453.59237"),
        "oz": Decimal("28.349523125"),
    },
    "volume": {
        "m3": Decimal("1e3"),
        "l": Decimal("1"),
        "dl": Decimal("1e-1"),
        "cl": Decimal("1e-2"),
        "ml": Decimal("1e-3"),
        "cm3": Decimal("1e-3"),
        "ul": Decimal("1e-6"),
        "mm3": Decimal("1e-6"),
        "nl": Decimal("1e-9"),
        "pl": Decimal("1e-12"),
    },
    "length": {
        "km": Decimal("1e3"),
        "m": Decimal("1"),
        "dm": Decimal("1e-1"),
        "cm": Decimal("1e-2"),
        "mm": Decimal("1e-3"),
        "um": Decimal("1e-6"),
        "nm": Decimal("1e-9"),
        "pm": Decimal("1e-12"),
        "angstrom": Decimal("1e-10"),
        "å": Decimal("1e-10"),
    },
    "time": {
        "d": Decimal("86400"),
        "day": Decimal("86400"),
        "days": Decimal("86400"),
        "h": Decimal("3600"),
        "hr": Decimal("3600"),
        "hrs": Decimal("3600"),
        "hour": Decimal("3600"),
        "hours": Decimal("3600"),
        "min": Decimal("60"),
        "mins": Decimal("60"),
        "minute": Decimal("60"),
        "minutes": Decimal("60"),
        "s": Decimal("1"),
        "sec": Decimal("1"),
        "second": Decimal("1"),
        "seconds": Decimal("1"),
        "ms": Decimal("1e-3"),
        "us": Decimal("1e-6"),
        "ns": Decimal("1e-9"),
    },
    "pressure": {
        "gpa": Decimal("1e9"),
        "mpa": Decimal("1e6"),
        "kpa": Decimal("1e3"),
        "pa": Decimal("1"),
        "bar": Decimal("1e5"),
        "mbar": Decimal("1e2"),
        "atm": Decimal("101325"),
        "mmhg": Decimal("133.322387415"),
        "torr": Decimal("133.32236842105263"),
        "psi": Decimal("6894.757293168361"),
    },
    "energy": {
        "mj": Decimal("1e6"),
        "kj": Decimal("1e3"),
        "j": Decimal("1"),
        "kcal": Decimal("4184"),
        "cal": Decimal("4.184"),
        "kwh": Decimal("3600000"),
        "wh": Decimal("3600"),
        "ev": Decimal("1.602176634e-19"),
        "milliev": Decimal("1.602176634e-22"),
        "mev": Decimal("1.602176634e-13"),
        "kev": Decimal("1.602176634e-16"),
    },
    "frequency": {
        "ghz": Decimal("1e9"),
        "mhz": Decimal("1e6"),
        "khz": Decimal("1e3"),
        "hz": Decimal("1"),
    },
    "area": {
        "km2": Decimal("1e6"),
        "ha": Decimal("1e4"),
        "m2": Decimal("1"),
        "cm2": Decimal("1e-4"),
        "mm2": Decimal("1e-6"),
        "um2": Decimal("1e-12"),
    },
    "power": {
        "mw": Decimal("1e6"),
        "kw": Decimal("1e3"),
        "w": Decimal("1"),
        "milliw": Decimal("1e-3"),
        "uw": Decimal("1e-6"),
    },
}

# Case-sensitive disambiguation before lowercasing (e.g., M vs m, mW vs MW, mM vs mm, s vs S)
CASE_SENSITIVE_UNIT_ALIASES: Dict[str, Tuple[str, str]] = {
    "M": ("molar_concentration", "m"),
    "mM": ("molar_concentration", "mm"),
    "uM": ("molar_concentration", "um"),
    "μM": ("molar_concentration", "um"),
    "µM": ("molar_concentration", "um"),
    "nM": ("molar_concentration", "nm"),
    "pM": ("molar_concentration", "pm"),
    "m": ("length", "m"),
    "mm": ("length", "mm"),
    "um": ("length", "um"),
    "μm": ("length", "um"),
    "µm": ("length", "um"),
    "nm": ("length", "nm"),
    "pm": ("length", "pm"),
    "MW": ("power", "mw"),
    "mW": ("power", "milliw"),
    "MeV": ("energy", "mev"),
    "meV": ("energy", "milliev"),
}

TEMP_ALIASES: Dict[str, str] = {
    "k": "K",
    "kelvin": "K",
    "c": "C",
    "°c": "C",
    "degc": "C",
    "deg c": "C",
    "celsius": "C",
    "f": "F",
    "°f": "F",
    "degf": "F",
    "deg f": "F",
    "fahrenheit": "F",
}

SUPERSCRIPT_MAP = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻", "0123456789+-")
FULLWIDTH_TRANS = str.maketrans(
    {chr(c): chr(c - 0xFEE0) for c in range(0xFF01, 0xFF5F)} | {"\u3000": " "}
)
MOJIBAKE_REPLACERS: List[Tuple[str, str]] = [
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

DEFAULT_STRING_MISSING_MAP: Dict[str, str] = {
    "": "missing_entry",
    "na": "missing_entry",
    "n/a": "missing_entry",
    "nan": "missing_entry",
    "null": "missing_entry",
    "none": "missing_entry",
    "nr": "missing_entry",
    "not reported": "missing_entry",
    "not available": "missing_entry",
    "missing": "missing_entry",
    "-": "missing_entry",
    "--": "missing_entry",
    "—": "missing_entry",
    "–": "missing_entry",
    "?": "missing_entry",
    "not applicable": "not_applicable",
}

DEFAULT_MISSING_MAP: Dict[str, str] = {
    "": "missing_entry",
    "na": "missing_entry",
    "n/a": "missing_entry",
    "nan": "missing_entry",
    "null": "missing_entry",
    "none": "missing_entry",
    "nr": "missing_entry",
    "not reported": "missing_entry",
    "not available": "missing_entry",
    "unmeasured": "missing_entry",
    "missing": "missing_entry",
    "-": "missing_entry",
    "--": "missing_entry",
    "—": "missing_entry",
    "–": "missing_entry",
    ".": "missing_entry",
    "?": "missing_entry",
    "nd": "not_detected",
    "n.d.": "not_detected",
    "n/d": "not_detected",
    "not detected": "not_detected",
    "bdl": "below_lod",
    "<lod": "below_lod",
    "<dl": "below_lod",
    "below lod": "below_lod",
    "below detection limit": "below_lod",
    "blq": "below_loq",
    "<loq": "below_loq",
    "below loq": "below_loq",
    "not applicable": "not_applicable",
}

FOOTNOTE_SUFFIX_RE = re.compile(r"(?P<core>.*?)(?P<fn>[*†‡§¶¹²³⁴⁵⁶⁷⁸⁹⁰]+)\s*$")
CENSORED_VALUE_RE = re.compile(r"^\s*(?P<op><=|>=|<|>|≤|≥)\s*(?P<rest>.+?)\s*$")
SCI_X10_RE = re.compile(
    r"^\s*(?P<mant>[+-]?\d+(?:\.\d+)?)\s*[×xX*]\s*10(?:\^|\*\*)?(?P<exp>[+-]?\d+|[⁺⁻⁰¹²³⁴⁵⁶⁷⁸⁹]+)\s*$"
)
INLINE_NUM_UNIT_RE = re.compile(
    r"^\s*(?P<num>[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*(?P<unit>[%‰A-Za-zμµ°Å/][A-Za-z0-9μµ°Å/._^-]*)\s*$"
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def format_decimal(d: Decimal, precision_digits: Optional[int] = None) -> str:
    if precision_digits is not None:
        quant = Decimal("1").scaleb(-precision_digits)
        d = d.quantize(quant, rounding=ROUND_HALF_UP)
        return format(d, "f")
    normalized = d.normalize()
    text = format(normalized, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    if text == "-0":
        text = "0"
    return text


def repair_text_lossless(text: str, cfg: Dict[str, Any]) -> Tuple[str, List[str]]:
    """Apply deterministic, auditable text/encoding repairs."""
    actions: List[str] = []
    cur = text

    if cfg.get("strip_bom", True) and cur.startswith("\ufeff"):
        cur = cur.lstrip("\ufeff")
        actions.append("strip_leading_bom")

    if cfg.get("strip_nul", True) and "\x00" in cur:
        cur = cur.replace("\x00", "")
        actions.append("strip_nul_bytes")

    if cfg.get("repair_mojibake", True):
        for bad, good in MOJIBAKE_REPLACERS:
            if bad in cur:
                cur = cur.replace(bad, good)
                actions.append(f"repair_mojibake:{bad}->{good}")

    if cfg.get("strip_zero_width", True):
        cleaned = re.sub(r"[\u200b\u200c\u200d\ufeff]", "", cur)
        if cleaned != cur:
            cur = cleaned
            actions.append("strip_zero_width_chars")

    if cfg.get("strip_control_chars", True):
        cleaned = "".join(ch for ch in cur if ord(ch) >= 32 or ch in ("\t", "\n", "\r"))
        if cleaned != cur:
            cur = cleaned
            actions.append("strip_control_chars")

    if cfg.get("normalize_nbsp", True):
        cleaned = cur.replace("\u00a0", " ").replace("\u202f", " ")
        if cleaned != cur:
            cur = cleaned
            actions.append("normalize_nbsp")

    if cfg.get("normalize_fullwidth", True):
        cleaned = cur.translate(FULLWIDTH_TRANS)
        if cleaned != cur:
            cur = cleaned
            actions.append("normalize_fullwidth_ascii")

    if cfg.get("normalize_unicode_nfc", True):
        cleaned = unicodedata.normalize("NFC", cur)
        if cleaned != cur:
            cur = cleaned
            actions.append("normalize_unicode_nfc")

    if cfg.get("trim_whitespace", True):
        cleaned = cur.strip()
        if cleaned != cur:
            cur = cleaned
            actions.append("trim_whitespace")

    return cur, actions


def canonicalize_unit_token(unit_raw: str) -> str:
    u = unicodedata.normalize("NFC", unit_raw.strip())
    for bad, good in MOJIBAKE_REPLACERS:
        u = u.replace(bad, good)
    u = u.replace("µ", "u").replace("μ", "u").replace("mcg", "ug")
    u = re.sub(r"\s+", "", u)
    # Normalize common notation variants like mg·L^-1 or mg*L-1
    u = u.replace("·", "*").replace("⋅", "*")
    u = re.sub(r"\*L\^-?1$", "/L", u, flags=re.IGNORECASE)
    u = re.sub(r"\*mL\^-?1$", "/mL", u, flags=re.IGNORECASE)
    u = re.sub(r"\*m\^-?3$", "/m3", u, flags=re.IGNORECASE)
    u = re.sub(r"\*s\^-?1$", "/s", u, flags=re.IGNORECASE)
    return u


def lookup_unit(unit_raw: str) -> Optional[Tuple[str, str]]:
    trimmed = unit_raw.strip()
    if not trimmed:
        return None
    if trimmed in CASE_SENSITIVE_UNIT_ALIASES:
        return CASE_SENSITIVE_UNIT_ALIASES[trimmed]
    canon = canonicalize_unit_token(trimmed)
    if canon in CASE_SENSITIVE_UNIT_ALIASES:
        return CASE_SENSITIVE_UNIT_ALIASES[canon]
    low = canon.lower()
    if low in TEMP_ALIASES:
        return ("temperature", TEMP_ALIASES[low])
    for dim, mapping in UNIT_DIMENSIONS.items():
        if low in mapping:
            return (dim, low)
    return None


def convert_unit_decimal(
    val: Decimal,
    src_unit: str,
    dst_unit: str,
    custom_conversions: Dict[str, Any],
) -> Tuple[Optional[Decimal], Optional[str], Optional[str], Optional[str]]:
    """Return (converted_value, formula_str, error_code, inverse_formula_str)."""
    if not src_unit or not dst_unit:
        return None, None, "missing_unit_string", None

    # Check exact or normalized custom conversion first
    custom_keys = [
        f"{src_unit}->{dst_unit}",
        f"{canonicalize_unit_token(src_unit)}->{canonicalize_unit_token(dst_unit)}",
        f"{canonicalize_unit_token(src_unit).lower()}->{canonicalize_unit_token(dst_unit).lower()}",
    ]
    for ck in custom_keys:
        if ck in custom_conversions:
            spec = custom_conversions[ck]
            factor = Decimal(str(spec.get("factor", "1")))
            offset = Decimal(str(spec.get("offset", "0")))
            converted = val * factor + offset
            formula = spec.get("formula", f"x * {factor} + {offset}")
            inv_formula = f"(y - {offset}) / {factor}" if factor != 0 else "non_invertible"
            return converted, formula, None, inv_formula

    src_info = lookup_unit(src_unit)
    dst_info = lookup_unit(dst_unit)
    if src_info is None:
        return None, None, f"unknown_source_unit:{src_unit}", None
    if dst_info is None:
        return None, None, f"unknown_target_unit:{dst_unit}", None

    src_dim, src_key = src_info
    dst_dim, dst_key = dst_info
    if src_dim != dst_dim:
        return None, None, f"incompatible_dimensions:{src_dim}_vs_{dst_dim}", None

    if src_key == dst_key:
        return val, "identity (x * 1)", None, "identity (y * 1)"

    if src_dim == "temperature":
        # Convert src -> K -> dst with exact Decimals
        if src_key == "K":
            k_val = val
        elif src_key == "C":
            k_val = val + Decimal("273.15")
        else:  # F
            k_val = (val - Decimal("32")) * Decimal("5") / Decimal("9") + Decimal("273.15")

        if dst_key == "K":
            out = k_val
        elif dst_key == "C":
            out = k_val - Decimal("273.15")
        else:  # F
            out = (k_val - Decimal("273.15")) * Decimal("9") / Decimal("5") + Decimal("32")
        return out, f"affine_temp({src_key}->{dst_key})", None, f"affine_temp({dst_key}->{src_key})"

    src_factor = UNIT_DIMENSIONS[src_dim][src_key]
    dst_factor = UNIT_DIMENSIONS[dst_dim][dst_key]
    ratio = src_factor / dst_factor
    inv_ratio = dst_factor / src_factor
    return (
        val * ratio,
        f"x * ({src_factor} / {dst_factor}) = x * {format_decimal(ratio)}",
        None,
        f"y * {format_decimal(inv_ratio)}",
    )


def parse_numeric_decimal(
    raw_str: str,
    col_cfg: Dict[str, Any],
) -> Dict[str, Any]:
    """Parse a scientific numeric cell without silent coercion."""
    res: Dict[str, Any] = {
        "value_decimal": None,
        "status": "valid",
        "qualifier": "",
        "footnote": "",
        "inline_unit": "",
        "parse_notes": [],
    }
    s = raw_str.strip()
    s_norm = s.replace("−", "-").replace("–", "-")
    if s_norm != s:
        res["parse_notes"].append("unicode_minus_to_ascii")

    # Extract footnotes if enabled
    if col_cfg.get("extract_footnotes", True):
        m_fn = FOOTNOTE_SUFFIX_RE.match(s_norm)
        if m_fn and m_fn.group("core").strip():
            # Ensure core isn't purely punctuation
            core = m_fn.group("core").strip()
            if any(ch.isalnum() or ch in "<>≤≥" for ch in core):
                res["footnote"] = m_fn.group("fn")
                s_norm = core
                res["parse_notes"].append(f"extracted_footnote:{res['footnote']}")

    # Check missing tokens (column-specific overrides + defaults)
    missing_map = dict(DEFAULT_MISSING_MAP)
    for tok, sem in (col_cfg.get("missing_tokens") or {}).items():
        missing_map[tok.strip().lower()] = sem

    low = s_norm.lower()
    if low in missing_map:
        res["status"] = missing_map[low]
        return res

    # Check censored inequalities (<0.05, <=0.01, >100, ≥50)
    if col_cfg.get("extract_qualifiers", True):
        m_cen = CENSORED_VALUE_RE.match(s_norm)
        if m_cen:
            op = m_cen.group("op").replace("≤", "<=").replace("≥", ">=")
            rest = m_cen.group("rest").strip()
            res["qualifier"] = op
            res["parse_notes"].append(f"extracted_qualifier:{op}")
            if rest.lower() in ("lod", "dl", "detection limit"):
                res["status"] = "below_lod"
                return res
            if rest.lower() in ("loq", "quantification limit"):
                res["status"] = "below_loq"
                return res
            s_norm = rest
            res["status"] = "censored_lt" if op.startswith("<") else "censored_gt"

    # Extract inline unit if enabled and present
    if col_cfg.get("extract_inline_unit", True):
        m_u = INLINE_NUM_UNIT_RE.match(s_norm)
        if m_u:
            s_norm = m_u.group("num")
            res["inline_unit"] = m_u.group("unit")
            res["parse_notes"].append(f"extracted_inline_unit:{res['inline_unit']}")

    # Scientific notation 1.2×10^-3 or 1.2 × 10⁻³
    m_sci = SCI_X10_RE.match(s_norm)
    if m_sci:
        exp_clean = m_sci.group("exp").translate(SUPERSCRIPT_MAP)
        s_norm = f"{m_sci.group('mant')}e{exp_clean}"
        res["parse_notes"].append("normalized_unicode_sci_notation")

    # Thousand separators vs decimal comma
    decimal_comma = col_cfg.get("decimal_comma", False)
    if decimal_comma:
        if "." in s_norm and "," in s_norm:
            s_norm = s_norm.replace(".", "").replace(",", ".")
            res["parse_notes"].append("eu_number_format_normalized")
        elif "," in s_norm:
            s_norm = s_norm.replace(",", ".")
            res["parse_notes"].append("decimal_comma_to_dot")
    else:
        if re.match(r"^[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?(?:[eE][+-]?\d+)?$", s_norm):
            s_norm = s_norm.replace(",", "")
            res["parse_notes"].append("stripped_thousand_commas")
        elif re.match(r"^[+-]?\d{1,3}(?: \d{3})+(?:\.\d+)?$", s_norm):
            s_norm = s_norm.replace(" ", "")
            res["parse_notes"].append("stripped_thousand_spaces")

    try:
        dec = Decimal(s_norm)
    except InvalidOperation:
        res["status"] = "unparseable"
        return res

    if dec.is_nan() or dec.is_infinite():
        res["status"] = "unparseable"
        return res

    # Check dictionary-declared numeric sentinels (ONLY when explicitly declared!)
    sentinels = [Decimal(str(x)) for x in (col_cfg.get("sentinel_values") or [])]
    if dec in sentinels and res["qualifier"] == "":
        res["status"] = "invalid_sentinel"
        res["parse_notes"].append(f"matched_declared_sentinel:{s_norm}")
        return res

    if dec == 0 and res["qualifier"] == "":
        res["status"] = "true_zero"

    res["value_decimal"] = dec
    return res


def parse_date_column(
    raw_values: List[str],
    col_cfg: Dict[str, Any],
) -> Tuple[List[Tuple[str, str, List[str]]], Optional[str]]:
    """Parse date strings to ISO-8601 without guessing ambiguous MDY/DMY."""
    hint = col_cfg.get("date_format_hint")  # e.g. "ISO", "DMY", "MDY", or explicit strptime format
    excel_serial = col_cfg.get("allow_excel_serial", False)

    # Disambiguate slash dates across column if no hint
    slash_re = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})$")
    inferred_order = hint if hint in ("DMY", "MDY") else None
    if inferred_order is None:
        saw_first_gt_12 = False
        saw_second_gt_12 = False
        for v in raw_values:
            m = slash_re.match(v.strip())
            if m:
                a, b = int(m.group(1)), int(m.group(2))
                if a > 12:
                    saw_first_gt_12 = True
                if b > 12:
                    saw_second_gt_12 = True
        if saw_first_gt_12 and not saw_second_gt_12:
            inferred_order = "DMY"
        elif saw_second_gt_12 and not saw_first_gt_12:
            inferred_order = "MDY"

    results: List[Tuple[str, str, List[str]]] = []
    col_warning: Optional[str] = None
    for v in raw_values:
        s = v.strip()
        if not s or s.lower() in DEFAULT_MISSING_MAP:
            results.append(("", DEFAULT_MISSING_MAP.get(s.lower(), "missing_entry"), []))
            continue
        # ISO-8601 date or datetime
        iso_date_m = re.match(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(.*)$", s)
        if iso_date_m:
            y, mo, da, tail = int(iso_date_m.group(1)), int(iso_date_m.group(2)), int(iso_date_m.group(3)), iso_date_m.group(4).strip()
            try:
                d_obj = date(y, mo, da)
                if not tail:
                    results.append((d_obj.isoformat(), "valid", ["standardized_iso_date"] if s != d_obj.isoformat() else []))
                    continue
                iso_full = f"{d_obj.isoformat()}{'T' if not tail.startswith('T') else ''}{tail.lstrip(' ')}"
                datetime.fromisoformat(iso_full.replace("Z", "+00:00"))
                results.append((iso_full, "valid", ["standardized_iso_datetime"] if s != iso_full else []))
                continue
            except ValueError:
                results.append((s, "unparseable", ["invalid_calendar_date"]))
                continue

        # DD-Mon-YYYY
        parsed_mon = False
        for fmt in ("%d-%b-%Y", "%d %b %Y", "%b %d, %Y", "%Y%m%d"):
            try:
                dt = datetime.strptime(s, fmt).date()
                results.append((dt.isoformat(), "valid", [f"parsed_date:{fmt}"]))
                parsed_mon = True
                break
            except ValueError:
                continue
        if parsed_mon:
            continue

        # Slash dates DD/MM/YYYY vs MM/DD/YYYY
        m_sl = slash_re.match(s)
        if m_sl:
            a, b, y = int(m_sl.group(1)), int(m_sl.group(2)), int(m_sl.group(3))
            if inferred_order == "DMY":
                try:
                    results.append((date(y, b, a).isoformat(), "valid", ["parsed_slash_date:DMY"]))
                except ValueError:
                    results.append((s, "unparseable", ["invalid_dmy_date"]))
            elif inferred_order == "MDY":
                try:
                    results.append((date(y, a, b).isoformat(), "valid", ["parsed_slash_date:MDY"]))
                except ValueError:
                    results.append((s, "unparseable", ["invalid_mdy_date"]))
            elif a == b:
                try:
                    results.append((date(y, a, b).isoformat(), "valid", ["parsed_slash_date:unambiguous_equal"]))
                except ValueError:
                    results.append((s, "unparseable", ["invalid_date"]))
            else:
                col_warning = "ambiguous_date_format_dmy_vs_mdy"
                results.append((s, "ambiguous_date_format", ["preserved_raw_ambiguous_slash_date"]))
            continue

        # Optional Excel serial date
        if excel_serial and re.match(r"^\d{5}(?:\.\d+)?$", s):
            serial = float(s)
            if 20000 <= serial <= 60000:
                dt = date(1899, 12, 30) + timedelta(days=int(serial))
                results.append((dt.isoformat(), "valid", ["converted_excel_serial_date"]))
                continue

        results.append((s, "unparseable", ["unrecognized_date_format"]))

    return results, col_warning


def normalize_rules(raw_rules: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize common declarative rule aliases into canonical engine schema."""
    rules = json.loads(json.dumps(raw_rules))

    if "column_map" not in rules:
        for alias in ("header_map", "rename_columns", "column_mapping"):
            if isinstance(rules.get(alias), dict):
                rules["column_map"] = rules[alias]
                break

    if "primary_key" not in rules:
        for alias in ("primary_keys", "key_columns", "pk"):
            val = rules.get(alias)
            if isinstance(val, list):
                rules["primary_key"] = [str(x) for x in val]
                break
            elif isinstance(val, str) and val.strip():
                rules["primary_key"] = [val.strip()]
                break
    elif isinstance(rules.get("primary_key"), str):
        rules["primary_key"] = [rules["primary_key"]] if rules["primary_key"].strip() else []

    raw_cols = rules.get("columns")
    if raw_cols is None:
        for alias in ("column_rules", "fields", "schema", "variables", "metrics"):
            if rules.get(alias) is not None:
                raw_cols = rules[alias]
                break

    norm_cols: Dict[str, Dict[str, Any]] = {}
    if isinstance(raw_cols, list):
        for item in raw_cols:
            if isinstance(item, dict):
                cname = item.get("name") or item.get("column") or item.get("canonical_name") or item.get("field")
                if cname:
                    norm_cols[str(cname)] = dict(item)
    elif isinstance(raw_cols, dict):
        for k, v in raw_cols.items():
            if isinstance(v, dict):
                norm_cols[str(k)] = dict(v)

    dtype_aliases = {
        "number": "numeric",
        "double": "numeric",
        "decimal": "numeric",
        "continuous": "numeric",
        "real": "numeric",
        "integer": "int",
        "count": "int",
        "id": "identifier",
        "key": "identifier",
        "str": "string",
        "categorical": "string",
        "category": "string",
        "varchar": "string",
        "datetime": "date",
        "timestamp": "date",
    }

    for cname, cfg in norm_cols.items():
        if "dtype" not in cfg:
            for alias in ("type", "data_type"):
                if cfg.get(alias):
                    cfg["dtype"] = cfg[alias]
                    break
        if "dtype" in cfg and isinstance(cfg["dtype"], str):
            low_dt = cfg["dtype"].strip().lower()
            cfg["dtype"] = dtype_aliases.get(low_dt, low_dt)

        for src_k, dst_k in (
            ("unit_col", "unit_column"),
            ("standard_unit", "target_unit"),
            ("canonical_unit", "target_unit"),
            ("to_unit", "target_unit"),
            ("decimals", "precision_digits"),
            ("round_digits", "precision_digits"),
            ("sentinels", "sentinel_values"),
            ("imputation", "imputation_policy"),
        ):
            if dst_k not in cfg and cfg.get(src_k) is not None:
                cfg[dst_k] = cfg[src_k]

        qc = dict(cfg.get("qc_rules") or {})
        for src_q, dst_q in (
            ("min", "min_valid"),
            ("lower_bound", "min_valid"),
            ("min_valid", "min_valid"),
            ("max", "max_valid"),
            ("upper_bound", "max_valid"),
            ("max_valid", "max_valid"),
            ("non_negative", "non_negative"),
            ("integer_only", "integer_only"),
            ("qc_action", "qc_action"),
        ):
            if dst_q not in qc and cfg.get(src_q) is not None:
                qc[dst_q] = cfg[src_q]
        if qc:
            cfg["qc_rules"] = qc

    rules["columns"] = norm_cols
    return rules


def _col_letters_to_idx(cell_ref: str) -> Optional[int]:
    m = re.match(r"^([A-Za-z]+)", cell_ref or "")
    if not m:
        return None
    idx = 0
    for ch in m.group(1).upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def _read_xlsx_table(input_path: Path, file_sha256: str, sheet_name: Optional[str]) -> Dict[str, Any]:
    rows_matrix: List[List[str]] = []
    chosen_sheet = sheet_name or ""
    loaded_via = "stdlib_xml"

    try:
        import openpyxl  # type: ignore

        wb = openpyxl.load_workbook(input_path, read_only=True, data_only=True)
        target_sh = sheet_name if (sheet_name and sheet_name in wb.sheetnames) else wb.sheetnames[0]
        chosen_sheet = target_sh
        ws = wb[target_sh]
        for row in ws.iter_rows(values_only=True):
            rows_matrix.append(["" if v is None else str(v) for v in row])
        wb.close()
        loaded_via = "openpyxl"
    except Exception:
        with zipfile.ZipFile(input_path, "r") as zf:
            names = zf.namelist()
            shared_strings: List[str] = []
            if "xl/sharedStrings.xml" in names:
                root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                for si in root.iter():
                    if si.tag.endswith("}si") or si.tag == "si":
                        texts = [t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t"]
                        shared_strings.append("".join(texts))
            sheet_map: Dict[str, str] = {}
            if "xl/workbook.xml" in names:
                wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
                s_idx = 1
                for el in wb_root.iter():
                    if el.tag.endswith("}sheet") or el.tag == "sheet":
                        sheet_map[el.attrib.get("name", f"Sheet{s_idx}")] = f"xl/worksheets/sheet{s_idx}.xml"
                        s_idx += 1
            sheet_files = sorted(n for n in names if re.match(r"xl/worksheets/sheet\d+\.xml$", n))
            if not sheet_files:
                return {
                    "file_sha256": file_sha256,
                    "encoding_used": "xlsx-empty",
                    "headers_raw": [],
                    "rows": [],
                    "blank_rows": [],
                    "ragged_rows": [],
                    "empty_input": True,
                }
            target_xml = sheet_map.get(sheet_name or "", sheet_files[0])
            if target_xml not in names:
                target_xml = sheet_files[0]
            chosen_sheet = sheet_name or next((k for k, v in sheet_map.items() if v == target_xml), target_xml)
            root = ET.fromstring(zf.read(target_xml))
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
                    rows_matrix.append([vals_by_idx.get(i, "") for i in range(max_col + 1)])
                else:
                    rows_matrix.append([])

    while rows_matrix and all(str(c).strip() == "" for c in rows_matrix[-1]):
        rows_matrix.pop()
    if not rows_matrix or not any(any(str(c).strip() != "" for c in r) for r in rows_matrix):
        return {
            "file_sha256": file_sha256,
            "encoding_used": f"xlsx:{loaded_via}:{chosen_sheet}",
            "headers_raw": [],
            "rows": [],
            "blank_rows": [],
            "ragged_rows": [],
            "empty_input": True,
        }

    # Find first non-empty row as header
    header_idx = next(i for i, r in enumerate(rows_matrix) if any(str(c).strip() != "" for c in r))
    headers_raw = [str(c) for c in rows_matrix[header_idx]]
    while headers_raw and headers_raw[-1].strip() == "":
        headers_raw.pop()
    expected_len = len(headers_raw)

    rows_out: List[Dict[str, Any]] = []
    blank_rows: List[int] = []
    ragged_rows: List[Dict[str, Any]] = []
    for idx, r_vals in enumerate(rows_matrix[header_idx + 1 :], start=header_idx + 2):
        padded = [str(r_vals[i]) if i < len(r_vals) else "" for i in range(max(expected_len, len(r_vals)))]
        if all(c.strip() == "" for c in padded):
            blank_rows.append(idx)
            continue
        extra_non_empty = [c for c in padded[expected_len:] if c.strip() != ""]
        if extra_non_empty:
            ragged_rows.append({
                "source_row_1based": idx,
                "expected_cols": expected_len,
                "actual_cols": len(r_vals),
                "raw_cells": padded,
            })
            continue
        rows_out.append({
            "source_row_1based": idx,
            "values": {headers_raw[i]: padded[i] for i in range(expected_len)},
        })

    return {
        "file_sha256": file_sha256,
        "encoding_used": f"xlsx:{loaded_via}:{chosen_sheet}",
        "headers_raw": headers_raw,
        "rows": rows_out,
        "blank_rows": blank_rows,
        "ragged_rows": ragged_rows,
        "empty_input": len(rows_out) == 0,
    }


def _read_sqlite_table(input_path: Path, file_sha256: str, rules: Dict[str, Any]) -> Dict[str, Any]:
    try:
        uri = input_path.resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
    except Exception:
        conn = sqlite3.connect(str(input_path))

    try:
        cur = conn.cursor()
        explicit_query = rules.get("sqlite_query")
        target_table = rules.get("sqlite_table")
        if explicit_query:
            if not re.match(r"^\s*(?:SELECT|WITH)\b", str(explicit_query), flags=re.IGNORECASE):
                raise ValueError("sqlite_query must be a read-only SELECT/WITH statement.")
            cur.execute(str(explicit_query))
            headers_raw = [d[0] for d in (cur.description or [])]
            fetched = cur.fetchall()
            source_label = "sqlite:custom_query"
        else:
            tables = [
                r[0]
                for r in cur.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
                ).fetchall()
            ]
            if not tables:
                return {
                    "file_sha256": file_sha256,
                    "encoding_used": "sqlite:empty_db",
                    "headers_raw": [],
                    "rows": [],
                    "blank_rows": [],
                    "ragged_rows": [],
                    "empty_input": True,
                }
            if not target_table or target_table not in tables:
                best_t = tables[0]
                best_score = -1
                for tname in tables:
                    qn = '"' + tname.replace('"', '""') + '"'
                    cnt = cur.execute(f"SELECT COUNT(*) FROM {qn}").fetchone()[0]
                    ncols = len(cur.execute(f"PRAGMA table_info({qn})").fetchall())
                    is_meta = any(k in tname.lower() for k in ("meta", "dict", "unit", "schema", "readme", "lookup", "rule"))
                    sc = (0 if is_meta else 100000) + int(cnt) * max(ncols, 1)
                    if sc > best_score:
                        best_score = sc
                        best_t = tname
                target_table = best_t
            q_tbl = '"' + str(target_table).replace('"', '""') + '"'
            cur.execute(f"SELECT * FROM {q_tbl}")
            headers_raw = [d[0] for d in (cur.description or [])]
            fetched = cur.fetchall()
            source_label = f"sqlite:{target_table}"

        rows_out: List[Dict[str, Any]] = []
        blank_rows: List[int] = []
        for idx, rec in enumerate(fetched, start=1):
            str_vals = ["" if v is None else str(v) for v in rec]
            if all(c.strip() == "" for c in str_vals):
                blank_rows.append(idx)
                continue
            rows_out.append({
                "source_row_1based": idx,
                "values": {headers_raw[i]: str_vals[i] for i in range(len(headers_raw))},
            })
        return {
            "file_sha256": file_sha256,
            "encoding_used": source_label,
            "headers_raw": headers_raw,
            "rows": rows_out,
            "blank_rows": blank_rows,
            "ragged_rows": [],
            "empty_input": len(rows_out) == 0,
        }
    finally:
        conn.close()


def read_raw_table(input_path: Path, rules: Dict[str, Any]) -> Dict[str, Any]:
    """Read raw CSV/TSV/DATA/JSON/JSONL/XLSX/SQLite with encoding forensics and ragged row capture."""
    enc_cfg = rules.get("encoding_repair", {})
    raw_bytes = input_path.read_bytes()
    file_sha256 = hashlib.sha256(raw_bytes).hexdigest()

    if len(raw_bytes) == 0:
        return {
            "file_sha256": file_sha256,
            "encoding_used": "empty",
            "headers_raw": [],
            "rows": [],
            "blank_rows": [],
            "ragged_rows": [],
            "empty_input": True,
        }

    ext = input_path.suffix.lower()
    if ext in (".db", ".sqlite", ".sqlite3") or raw_bytes.startswith(b"SQLite format 3\x00"):
        return _read_sqlite_table(input_path, file_sha256, rules)
    if ext in (".xlsx",):
        return _read_xlsx_table(input_path, file_sha256, rules.get("xlsx_sheet"))

    forced_enc = enc_cfg.get("source_encoding")
    encoding_used = forced_enc
    text = ""
    if forced_enc:
        text = raw_bytes.decode(forced_enc)
    else:
        for cand in ("utf-8-sig", "utf-8", "utf-16", "gb18030", "cp1252", "latin-1"):
            try:
                if cand == "utf-16" and not (raw_bytes.startswith(b"\xff\xfe") or raw_bytes.startswith(b"\xfe\xff")):
                    continue
                text = raw_bytes.decode(cand)
                encoding_used = cand
                break
            except UnicodeDecodeError:
                continue
        else:
            text = raw_bytes.decode("utf-8", errors="replace")
            encoding_used = "utf-8-replace"

    ext = input_path.suffix.lower()
    if ext in (".json", ".jsonl", ".ndjson"):
        records: List[Dict[str, Any]] = []
        if ext == ".json":
            loaded = json.loads(text)
            if isinstance(loaded, list):
                records = [r for r in loaded if isinstance(r, dict)]
            elif isinstance(loaded, dict):
                key = rules.get("json_records_key")
                records = loaded.get(key, []) if key else [loaded]
        else:
            for ln in text.splitlines():
                if ln.strip():
                    records.append(json.loads(ln))
        headers_raw = list(dict.fromkeys(k for r in records for k in r.keys()))
        rows_out = [
            {
                "source_row_1based": idx,
                "values": {h: "" if r.get(h) is None else str(r.get(h)) for h in headers_raw},
            }
            for idx, r in enumerate(records, start=1)
        ]
        return {
            "file_sha256": file_sha256,
            "encoding_used": encoding_used,
            "headers_raw": headers_raw,
            "rows": rows_out,
            "blank_rows": [],
            "ragged_rows": [],
            "empty_input": len(rows_out) == 0,
        }

    # Delimited text
    text_no_nul = text.replace("\x00", "")
    all_lines = text_no_nul.splitlines()
    skip_top = int(enc_cfg.get("skip_preamble_lines", 0))
    skip_bottom = int(enc_cfg.get("skip_footer_lines", 0))
    effective_lines = all_lines[skip_top : (len(all_lines) - skip_bottom if skip_bottom else len(all_lines))]

    if not any(ln.strip() for ln in effective_lines):
        return {
            "file_sha256": file_sha256,
            "encoding_used": encoding_used,
            "headers_raw": [],
            "rows": [],
            "blank_rows": [],
            "ragged_rows": [],
            "empty_input": True,
        }

    delim = enc_cfg.get("delimiter")
    if not delim:
        if ext in (".tsv", ".tab"):
            delim = "\t"
        else:
            # Simple robust detection on header line
            first_non_empty = next(ln for ln in effective_lines if ln.strip())
            counts = {d: first_non_empty.count(d) for d in (",", "\t", ";", "|")}
            delim = max(counts, key=counts.get) if max(counts.values()) > 0 else ","

    reader = csv.reader(io.StringIO("\n".join(effective_lines)), delimiter=delim)
    parsed_rows = list(reader)
    if not parsed_rows:
        return {
            "file_sha256": file_sha256,
            "encoding_used": encoding_used,
            "headers_raw": [],
            "rows": [],
            "blank_rows": [],
            "ragged_rows": [],
            "empty_input": True,
        }

    headers_raw = parsed_rows[0]
    expected_len = len(headers_raw)
    rows_out: List[Dict[str, Any]] = []
    blank_rows: List[int] = []
    ragged_rows: List[Dict[str, Any]] = []

    for idx, row_vals in enumerate(parsed_rows[1:], start=skip_top + 2):
        if all(c.strip() == "" for c in row_vals):
            blank_rows.append(idx)
            continue
        if len(row_vals) != expected_len:
            ragged_rows.append({
                "source_row_1based": idx,
                "expected_cols": expected_len,
                "actual_cols": len(row_vals),
                "raw_cells": row_vals,
            })
            continue
        rows_out.append({
            "source_row_1based": idx,
            "values": {headers_raw[i]: row_vals[i] for i in range(expected_len)},
        })

    return {
        "file_sha256": file_sha256,
        "encoding_used": encoding_used,
        "delimiter": delim,
        "headers_raw": headers_raw,
        "rows": rows_out,
        "blank_rows": blank_rows,
        "ragged_rows": ragged_rows,
        "empty_input": len(rows_out) == 0,
    }


def make_canonical_key(row: Dict[str, str], pk_cols: List[str], dedup_cfg: Dict[str, Any]) -> str:
    parts = []
    norm_case = dedup_cfg.get("normalize_case", True)
    collapse_ws = dedup_cfg.get("collapse_whitespace", True)
    norm_sep = dedup_cfg.get("normalize_separators", False)
    for col in pk_cols:
        v = unicodedata.normalize("NFC", row.get(col, "").strip())
        if collapse_ws:
            v = re.sub(r"\s+", " ", v)
        if norm_sep:
            v = re.sub(r"[-_/\s]+", "_", v)
        if norm_case:
            v = v.casefold()
        parts.append(v)
    return "||".join(parts)


def _infer_sql_type(dtype: str) -> str:
    if dtype == "int":
        return "INTEGER"
    if dtype in ("numeric", "float"):
        return "NUMERIC"
    if dtype == "date":
        return "DATE"
    return "TEXT"


def _render_diagnostic_quality_chart(
    out_path: Path,
    table_name: str,
    accounting: Dict[str, Any],
    column_reports: Dict[str, Any],
    change_summary: Dict[str, int],
) -> bool:
    """Render a 300-DPI diagnostic data quality audit figure if matplotlib is available."""
    try:
        import matplotlib  # type: ignore

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt  # type: ignore
    except Exception:
        return False

    try:
        fig, axes = plt.subplots(1, 3, figsize=(13.5, 4.4), dpi=300)
        fig.suptitle(f"Data Cleaning & Audit Diagnostic Summary — {table_name} (No Imputation)", fontsize=11, fontweight="bold")

        # Panel A: Row Accounting Balance
        ax0 = axes[0]
        labels_a = ["Raw Rows", "Blank", "Exact Dups", "Near Dups", "Quarantined", "Cleaned"]
        vals_a = [
            int(accounting["raw_total_rows_after_header"]),
            int(accounting["blank_rows_removed"]),
            int(accounting["exact_duplicates_dropped"]),
            int(accounting["near_duplicates_dropped"]),
            int(accounting["quarantined_rows"]),
            int(accounting["cleaned_output_rows"]),
        ]
        colors_a = ["#56B4E9", "#999999", "#E69F00", "#F0E442", "#D55E00", "#009E73"]
        bars = ax0.bar(range(len(labels_a)), vals_a, color=colors_a, edgecolor="#333333", linewidth=0.6)
        ax0.set_xticks(range(len(labels_a)))
        ax0.set_xticklabels(labels_a, rotation=28, ha="right", fontsize=8)
        ax0.set_ylabel("Row Count", fontsize=9)
        ax0.set_title(f"A. Row Accounting (Residual={accounting['balance_residual']})", fontsize=9.5, fontweight="bold")
        for b, v in zip(bars, vals_a):
            ax0.text(b.get_x() + b.get_width() / 2.0, v + max(max(vals_a, default=1) * 0.015, 0.05), str(v), ha="center", va="bottom", fontsize=7.5)
        ax0.spines["top"].set_visible(False)
        ax0.spines["right"].set_visible(False)

        # Panel B: Per-Column Completeness vs Missing/Censored
        ax1 = axes[1]
        col_names = list(column_reports.keys())[:16]
        if col_names:
            non_empty = [int(column_reports[c]["non_empty_count"]) for c in col_names]
            missing = [int(column_reports[c]["missing_count"]) for c in col_names]
            y_pos = list(range(len(col_names)))
            ax1.barh(y_pos, non_empty, color="#0072B2", label="Valid / Non-Empty", height=0.65)
            ax1.barh(y_pos, missing, left=non_empty, color="#D55E00", label="Missing / ND / Censored", height=0.65)
            ax1.set_yticks(y_pos)
            ax1.set_yticklabels([c[:18] for c in col_names], fontsize=7.5)
            ax1.invert_yaxis()
            ax1.set_xlabel("Cleaned Rows", fontsize=9)
            ax1.legend(loc="lower right", fontsize=7.5, frameon=True)
        else:
            ax1.text(0.5, 0.5, "Empty Schema (0 Columns)", ha="center", va="center", fontsize=9)
        ax1.set_title("B. Per-Column Semantic Completeness", fontsize=9.5, fontweight="bold")
        ax1.spines["top"].set_visible(False)
        ax1.spines["right"].set_visible(False)

        # Panel C: Cell Changes by Fault Category
        ax2 = axes[2]
        if change_summary:
            cats = sorted(change_summary.keys(), key=lambda k: change_summary[k], reverse=True)[:10]
            c_vals = [change_summary[k] for k in cats]
            y_c = list(range(len(cats)))
            ax2.barh(y_c, c_vals, color="#CC79A7", edgecolor="#333333", linewidth=0.5, height=0.6)
            ax2.set_yticks(y_c)
            ax2.set_yticklabels([k.replace("_", " ")[:22] for k in cats], fontsize=7.5)
            ax2.invert_yaxis()
            ax2.set_xlabel("Logged Cell Operations", fontsize=9)
        else:
            ax2.text(0.5, 0.5, "0 Cell Modifications Needed", ha="center", va="center", fontsize=9)
        ax2.set_title("C. Audited Cell Repairs by Category", fontsize=9.5, fontweight="bold")
        ax2.spines["top"].set_visible(False)
        ax2.spines["right"].set_visible(False)

        fig.tight_layout(rect=[0, 0, 1, 0.93])
        fig.savefig(out_path, dpi=300)
        plt.close(fig)
        return out_path.exists()
    except Exception:
        return False


def _write_reproduce_script(
    repro_path: Path,
    engine_script: Path,
    verify_script: Path,
    input_path: Path,
    rules_used_path: Path,
    out_dir: Path,
    work_dir: Path,
    table_name: str,
    case_json_path: Optional[Path],
) -> None:
    case_arg = f", '--case-json', {str(case_json_path)!r}, '--require-result-json'" if case_json_path else ""
    engine_case_arg = f", '--case-json', {str(case_json_path)!r}" if case_json_path else ""
    script_text = f"""#!/usr/bin/env python3
\"\"\"Standalone Reproducible Scientific Data Cleaning & Verification Runner.\"\"\"
import subprocess
import sys

def main() -> int:
    clean_cmd = [
        sys.executable,
        {str(engine_script)!r},
        '--input', {str(input_path)!r},
        '--rules', {str(rules_used_path)!r},
        '--out-dir', {str(out_dir)!r},
        '--work-dir', {str(work_dir)!r},
        '--table-name', {table_name!r}{engine_case_arg},
    ]
    subprocess.run(clean_cmd, check=True)

    verify_cmd = [
        sys.executable,
        {str(verify_script)!r},
        '--output-dir', {str(out_dir)!r},
        '--work-dir', {str(work_dir)!r}{case_arg},
        '--strict',
    ]
    subprocess.run(verify_cmd, check=True)
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
"""
    repro_path.write_text(script_text, encoding="utf-8")


def build_contract_result_json(
    case_json_path: Optional[Path],
    out_dir: Path,
    manifest: Dict[str, Any],
    quality_report: Dict[str, Any],
    exceptions: List[Dict[str, Any]],
) -> Path:
    """Build a schema-complete, output_contract-aligned /app/output/result.json."""
    case_obj: Dict[str, Any] = {}
    if case_json_path and case_json_path.exists():
        try:
            case_obj = json.loads(case_json_path.read_text(encoding="utf-8-sig"))
        except Exception:
            case_obj = {}

    case_id = case_obj.get("case_id") or case_obj.get("id") or manifest.get("table_name") or "cleaning_case"
    acct = manifest["row_accounting"]
    status = "completed"
    if acct["cleaned_output_rows"] == 0 and acct["raw_total_rows_after_header"] == 0:
        status = "partial"

    uncertainties: List[str] = []
    for ex in exceptions[:30]:
        etype = ex.get("exception_type", "exception")
        detail = ex.get("detail") or f"row={ex.get('source_row_1based')} col={ex.get('column')}"
        msg = f"{etype}: {detail}"
        if msg not in uncertainties:
            uncertainties.append(msg)

    outputs = manifest["outputs"]
    result_obj: Dict[str, Any] = {
        "case_id": case_id,
        "status": status,
        "table_nature": quality_report.get("table_nature", "published_aggregate"),
        "imputation_performed": False,
        "cleaned_table": outputs["cleaned_csv"],
        "cleaned_csv": outputs["cleaned_csv"],
        "cleaned_data_path": outputs["cleaned_csv"],
        "quality_report": outputs["quality_report_md"],
        "quality_report_md": outputs["quality_report_md"],
        "quality_report_json": outputs["quality_report_json"],
        "quality_summary": {
            "row_accounting": acct,
            "total_cell_changes": quality_report["total_cell_changes"],
            "duplicate_groups_count": quality_report["duplicate_groups_count"],
            "unit_conversions_count": quality_report["unit_conversions_count"],
            "unit_conversions_blocked_count": quality_report["unit_conversions_blocked_count"],
            "exceptions_count": quality_report["exceptions_count"],
        },
        "row_accounting": acct,
        "sources": [
            {
                "path": manifest["input_file"],
                "sha256": manifest["input_sha256"],
                "encoding_used": quality_report["encoding_used"],
            }
        ],
        "rules_applied": {
            "path": manifest["rules_file"],
            "sha256": manifest["rules_sha256"],
        },
        "change_records": {
            "total_logged_changes": quality_report["total_cell_changes"],
            "by_category": quality_report["change_summary_by_category"],
            "change_log_jsonl": outputs["change_log_jsonl"],
            "change_log_csv": outputs["change_log_csv"],
        },
        "unit_conversion_map": outputs["unit_conversion_map_csv"],
        "duplicate_audit": outputs["duplicate_audit_csv"],
        "quarantine_rows": outputs["quarantine_csv"],
        "exceptions": {
            "count": quality_report["exceptions_count"],
            "by_type": quality_report["exceptions_by_type"],
            "exceptions_json": outputs["exceptions_json"],
        },
        "reproduce_script": outputs.get("reproduce_script_py"),
        "diagnostic_chart": outputs.get("diagnostic_chart_png"),
        "artifacts": outputs,
        "uncertainty": uncertainties,
    }

    # Ensure every key requested by case.json -> output_contract is present
    oc = case_obj.get("output_contract")
    req_keys: List[str] = []
    if isinstance(oc, list):
        req_keys = [k for k in oc if isinstance(k, str)]
    elif isinstance(oc, dict):
        req = oc.get("required") or oc.get("required_fields")
        if isinstance(req, list):
            req_keys = [k for k in req if isinstance(k, str)]
        elif isinstance(oc.get("fields"), dict):
            req_keys = list(oc["fields"].keys())
        elif isinstance(oc.get("fields"), list):
            for it in oc["fields"]:
                if isinstance(it, str):
                    req_keys.append(it)
                elif isinstance(it, dict) and it.get("name"):
                    req_keys.append(str(it["name"]))
        else:
            meta_keys = {"schema_version", "description", "notes", "format", "type", "required_files", "files"}
            req_keys = [k for k in oc.keys() if k not in meta_keys]

    for rk in req_keys:
        if rk in result_obj:
            continue
        low_rk = rk.lower()
        if "clean" in low_rk or "table" in low_rk or "csv" in low_rk or "dataset" in low_rk:
            result_obj[rk] = outputs["cleaned_csv"]
        elif "report" in low_rk and "json" in low_rk:
            result_obj[rk] = outputs["quality_report_json"]
        elif "report" in low_rk or "markdown" in low_rk:
            result_obj[rk] = outputs["quality_report_md"]
        elif "summary" in low_rk or "metric" in low_rk or "account" in low_rk:
            result_obj[rk] = result_obj["quality_summary"]
        elif "rule" in low_rk:
            result_obj[rk] = outputs["rules_used_json"]
        elif "change" in low_rk or "log" in low_rk or "audit" in low_rk:
            result_obj[rk] = outputs["change_log_jsonl"]
        elif "dup" in low_rk:
            result_obj[rk] = outputs["duplicate_audit_csv"]
        elif "unit" in low_rk:
            result_obj[rk] = outputs["unit_conversion_map_csv"]
        elif "quarantine" in low_rk:
            result_obj[rk] = outputs["quarantine_csv"]
        elif "except" in low_rk or "issue" in low_rk or "anomaly" in low_rk:
            result_obj[rk] = outputs["exceptions_json"]
        elif "script" in low_rk or "code" in low_rk or "repro" in low_rk:
            result_obj[rk] = outputs.get("reproduce_script_py", "")
        elif "chart" in low_rk or "fig" in low_rk or "plot" in low_rk:
            result_obj[rk] = outputs.get("diagnostic_chart_png") or ""
        else:
            result_obj[rk] = result_obj["quality_summary"]

    res_path = out_dir / "result.json"
    res_path.write_text(json.dumps(result_obj, ensure_ascii=False, indent=2), encoding="utf-8")
    return res_path


def run_cleaning(
    input_path: Path,
    rules_path: Path,
    out_dir: Path,
    work_dir: Path,
    table_name: str,
    case_json_path: Optional[Path] = None,
    sqlite_table: Optional[str] = None,
    sheet_name: Optional[str] = None,
) -> Dict[str, Any]:
    raw_rules = json.loads(rules_path.read_text(encoding="utf-8-sig"))
    rules = normalize_rules(raw_rules)
    if sqlite_table:
        rules["sqlite_table"] = sqlite_table
    if sheet_name:
        rules["xlsx_sheet"] = sheet_name
    out_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)

    # Hard Revision 2 Imputation Guard
    for col_name, col_cfg in (rules.get("columns") or {}).items():
        imp = col_cfg.get("imputation_policy", "forbid")
        if imp != "forbid" and not rules.get("workorder_authorized_imputation", False):
            raise ValueError(
                f"Imputation forbidden by default on column '{col_name}' (imputation_policy='{imp}'). "
                "Set workorder_authorized_imputation=true only when explicitly required by the cleaning workorder."
            )

    enc_cfg = rules.get("encoding_repair", {})
    raw_info = read_raw_table(input_path, rules)
    column_map: Dict[str, str] = rules.get("column_map", {})
    columns_cfg: Dict[str, Dict[str, Any]] = rules.get("columns", {})
    custom_units: Dict[str, Any] = rules.get("custom_unit_conversions", {})
    dedup_cfg: Dict[str, Any] = rules.get("deduplication", {})
    pk_cols: List[str] = rules.get("primary_key", [])
    cross_invariants: List[Dict[str, Any]] = rules.get("cross_column_invariants", [])
    explicit_repairs: List[Dict[str, Any]] = rules.get("explicit_cell_repairs", [])
    emit_status_cols: bool = bool(rules.get("emit_status_columns", True))
    emit_qc_flags_col: bool = bool(rules.get("emit_qc_flags_column", True))

    change_log: List[Dict[str, Any]] = []
    unit_conv_records: List[Dict[str, Any]] = []
    exceptions: List[Dict[str, Any]] = []
    quarantine_rows: List[Dict[str, Any]] = []
    duplicate_audit: List[Dict[str, Any]] = []

    # Step 1: Canonicalize headers
    raw_to_canon: Dict[str, str] = {}
    canonical_headers: List[str] = []
    header_renames: List[Dict[str, str]] = []
    for raw_h in raw_info["headers_raw"]:
        repaired_h, h_actions = repair_text_lossless(raw_h, enc_cfg)
        canon_h = column_map.get(raw_h, column_map.get(repaired_h, repaired_h))
        raw_to_canon[raw_h] = canon_h
        if canon_h not in canonical_headers:
            canonical_headers.append(canon_h)
        if canon_h != raw_h:
            header_renames.append({
                "raw_header": raw_h,
                "repaired_header": repaired_h,
                "canonical_header": canon_h,
                "actions": h_actions,
            })

    # Log empty input or ragged rows
    if raw_info["empty_input"]:
        exceptions.append({
            "exception_type": "empty_input_table",
            "severity": "warning",
            "detail": f"Input file '{input_path.name}' contains 0 parsable data rows.",
            "source_file": str(input_path),
        })

    for rr in raw_info["ragged_rows"]:
        quarantine_rows.append({
            "source_row_1based": rr["source_row_1based"],
            "quarantine_reason": "ragged_row_parse_error",
            "detail": f"expected {rr['expected_cols']} cols, got {rr['actual_cols']}",
            "raw_payload": json.dumps(rr["raw_cells"], ensure_ascii=False),
        })
        exceptions.append({
            "exception_type": "ragged_row_parse_error",
            "severity": "error",
            "source_row_1based": rr["source_row_1based"],
            "detail": f"Row {rr['source_row_1based']} has {rr['actual_cols']} columns (expected {rr['expected_cols']}); quarantined without silent truncation.",
        })

    # Index explicit verified cell repairs by (source_row_1based, canonical_col)
    repair_lookup: Dict[Tuple[int, str], Dict[str, Any]] = {}
    for rep in explicit_repairs:
        repair_lookup[(int(rep["source_row_1based"]), str(rep["column"]))] = rep

    # Pre-clean text for all rows and prepare per-row structures
    processed_rows: List[Dict[str, Any]] = []
    for r_entry in raw_info["rows"]:
        src_row_num = r_entry["source_row_1based"]
        raw_map_canon: Dict[str, str] = {}
        repaired_map: Dict[str, str] = {}
        for raw_h, raw_val in r_entry["values"].items():
            canon_h = raw_to_canon[raw_h]
            raw_map_canon[canon_h] = raw_val
            rep_val, text_actions = repair_text_lossless(raw_val, enc_cfg)
            repaired_map[canon_h] = rep_val
            if rep_val != raw_val:
                change_log.append({
                    "source_row_1based": src_row_num,
                    "column": canon_h,
                    "raw_value": raw_val,
                    "new_value": rep_val,
                    "fault_category": "encoding_or_text_fault",
                    "rule_id": "R_TEXT_REPAIR",
                    "action": ",".join(text_actions),
                    "reversible": True,
                    "authorized_non_imputation": True,
                })

            # Apply explicit PDF/workorder-verified cell repair if declared
            if (src_row_num, canon_h) in repair_lookup:
                spec = repair_lookup[(src_row_num, canon_h)]
                expected_raw = spec.get("expected_raw")
                if expected_raw is None or expected_raw in (raw_val, rep_val):
                    new_v = str(spec["repaired_value"])
                    repaired_map[canon_h] = new_v
                    change_log.append({
                        "source_row_1based": src_row_num,
                        "column": canon_h,
                        "raw_value": rep_val,
                        "new_value": new_v,
                        "fault_category": "verified_source_repair",
                        "rule_id": spec.get("rule_id", "R_VERIFIED_REPAIR"),
                        "action": f"explicit_repair:{spec.get('source_evidence', 'workorder')}",
                        "reversible": True,
                        "authorized_non_imputation": True,
                    })

        processed_rows.append({
            "source_row_1based": src_row_num,
            "raw_values": raw_map_canon,
            "text_repaired": repaired_map,
            "cleaned": dict(repaired_map),
            "statuses": {},
            "qualifiers": {},
            "footnotes": {},
            "qc_flags": [],
            "quarantined": False,
            "quarantine_reason": "",
        })

    # Step 2: Column-wise typed cleaning (date, numeric, unit conversion, categorical/text, QC)
    date_col_results: Dict[str, List[Tuple[str, str, List[str]]]] = {}
    for col_name, col_cfg in columns_cfg.items():
        if col_name not in canonical_headers:
            continue
        if col_cfg.get("dtype") == "date":
            raw_col_vals = [r["text_repaired"].get(col_name, "") for r in processed_rows]
            parsed_dates, warn = parse_date_column(raw_col_vals, col_cfg)
            date_col_results[col_name] = parsed_dates
            if warn:
                exceptions.append({
                    "exception_type": warn,
                    "severity": "warning",
                    "column": col_name,
                    "detail": f"Column '{col_name}' has ambiguous slash dates (MDY vs DMY); preserved raw strings.",
                })

    unit_cols_updated: set[Tuple[int, str]] = set()
    for row_idx, r in enumerate(processed_rows):
        src_row_num = r["source_row_1based"]
        for col_name in canonical_headers:
            col_cfg = columns_cfg.get(col_name, {})
            dtype = col_cfg.get("dtype", "string")
            cur_val = r["text_repaired"].get(col_name, "")

            if dtype == "date" and col_name in date_col_results:
                new_d, st, notes = date_col_results[col_name][row_idx]
                r["cleaned"][col_name] = new_d
                r["statuses"][col_name] = st
                if new_d != cur_val:
                    change_log.append({
                        "source_row_1based": src_row_num,
                        "column": col_name,
                        "raw_value": cur_val,
                        "new_value": new_d,
                        "fault_category": "date_format_standardization",
                        "rule_id": col_cfg.get("rule_id", f"R_DATE_{col_name}"),
                        "action": ",".join(notes) or "date_standardized",
                        "reversible": True,
                        "authorized_non_imputation": True,
                    })
                if st in ("unparseable", "ambiguous_date_format"):
                    r["qc_flags"].append(f"{col_name}:{st}")
                    exceptions.append({
                        "exception_type": st,
                        "severity": "warning",
                        "source_row_1based": src_row_num,
                        "column": col_name,
                        "raw_value": cur_val,
                        "detail": f"Date in row {src_row_num} col '{col_name}' could not be unambiguously standardized.",
                    })

            elif dtype in ("float", "int", "numeric"):
                parsed = parse_numeric_decimal(cur_val, col_cfg)
                st = parsed["status"]
                r["statuses"][col_name] = st
                if parsed["qualifier"]:
                    r["qualifiers"][col_name] = parsed["qualifier"]
                if parsed["footnote"]:
                    r["footnotes"][col_name] = parsed["footnote"]

                dec_val: Optional[Decimal] = parsed["value_decimal"]
                if dec_val is None:
                    # Missing / ND / below_lod / invalid_sentinel / unparseable -> empty cleaned numeric cell
                    if st == "unparseable":
                        r["qc_flags"].append(f"{col_name}:unparseable")
                        exceptions.append({
                            "exception_type": "unparseable_numeric",
                            "severity": "error",
                            "source_row_1based": src_row_num,
                            "column": col_name,
                            "raw_value": cur_val,
                            "detail": f"Unparseable numeric token '{cur_val}' preserved as empty numeric cell + unparseable status.",
                        })
                    r["cleaned"][col_name] = ""
                    if cur_val != "":
                        change_log.append({
                            "source_row_1based": src_row_num,
                            "column": col_name,
                            "raw_value": cur_val,
                            "new_value": "",
                            "fault_category": "missingness_normalization" if st != "unparseable" else "unparseable_value",
                            "rule_id": col_cfg.get("rule_id", f"R_MISS_{col_name}"),
                            "action": f"classified_as:{st}",
                            "reversible": True,
                            "authorized_non_imputation": True,
                        })
                    continue

                # Unit conversion if target_unit specified
                target_unit = col_cfg.get("target_unit")
                unit_col = col_cfg.get("unit_column")
                src_unit = ""
                if parsed["inline_unit"]:
                    src_unit = parsed["inline_unit"]
                elif unit_col and unit_col in r["text_repaired"]:
                    src_unit = r["text_repaired"][unit_col]
                elif col_cfg.get("default_source_unit"):
                    src_unit = col_cfg["default_source_unit"]

                unit_blocked = False
                if target_unit and src_unit:
                    conv_val, formula, u_err, inv_formula = convert_unit_decimal(
                        dec_val, src_unit, target_unit, custom_units
                    )
                    if u_err is not None:
                        unit_blocked = True
                        r["statuses"][col_name] = "unit_blocked"
                        r["qc_flags"].append(f"{col_name}:{u_err}")
                        exceptions.append({
                            "exception_type": "unit_conversion_blocked",
                            "severity": "error",
                            "source_row_1based": src_row_num,
                            "column": col_name,
                            "raw_value": cur_val,
                            "source_unit": src_unit,
                            "target_unit": target_unit,
                            "detail": f"Cannot convert '{src_unit}' -> '{target_unit}' ({u_err}); raw numeric value preserved without guessing.",
                        })
                        unit_conv_records.append({
                            "source_row_1based": src_row_num,
                            "column": col_name,
                            "original_value": format_decimal(dec_val),
                            "original_unit": src_unit,
                            "target_unit": target_unit,
                            "standardized_value": format_decimal(dec_val),
                            "formula": "",
                            "inverse_formula": "",
                            "status": f"blocked:{u_err}",
                            "reversible": False,
                        })
                    else:
                        orig_dec = dec_val
                        dec_val = conv_val  # type: ignore[assignment]
                        if canonicalize_unit_token(src_unit).lower() != canonicalize_unit_token(target_unit).lower() or orig_dec != dec_val or src_unit != target_unit:
                            unit_conv_records.append({
                                "source_row_1based": src_row_num,
                                "column": col_name,
                                "original_value": format_decimal(orig_dec),
                                "original_unit": src_unit,
                                "target_unit": target_unit,
                                "standardized_value": format_decimal(dec_val, col_cfg.get("precision_digits")),
                                "formula": formula or "",
                                "inverse_formula": inv_formula or "",
                                "status": "converted",
                                "reversible": True,
                            })
                            # Update paired unit column if requested
                            if unit_col and col_cfg.get("update_unit_column", True):
                                old_u = r["cleaned"].get(unit_col, src_unit)
                                if old_u != target_unit:
                                    r["cleaned"][unit_col] = target_unit
                                    unit_cols_updated.add((src_row_num, unit_col))
                                    change_log.append({
                                        "source_row_1based": src_row_num,
                                        "column": unit_col,
                                        "raw_value": old_u,
                                        "new_value": target_unit,
                                        "fault_category": "unit_standardization",
                                        "rule_id": col_cfg.get("unit_rule_id", f"R_UNIT_{col_name}"),
                                        "action": f"standardized_unit:{src_unit}->{target_unit}",
                                        "reversible": True,
                                        "authorized_non_imputation": True,
                                    })

                # Censored values (<0.05): keep numeric cell empty unless keep_censored_bound_in_value is True
                if st in ("censored_lt", "censored_gt") and not col_cfg.get("keep_censored_bound_in_value", False):
                    bound_str = format_decimal(dec_val, col_cfg.get("precision_digits"))
                    r["qualifiers"][col_name] = f"{parsed['qualifier']}{bound_str}"
                    r["cleaned"][col_name] = ""
                    change_log.append({
                        "source_row_1based": src_row_num,
                        "column": col_name,
                        "raw_value": cur_val,
                        "new_value": "",
                        "fault_category": "censored_value_separation",
                        "rule_id": col_cfg.get("rule_id", f"R_CENSOR_{col_name}"),
                        "action": f"moved_censored_bound_to_qualifier:{r['qualifiers'][col_name]}",
                        "reversible": True,
                        "authorized_non_imputation": True,
                    })
                    continue

                if unit_blocked:
                    preserved = format_decimal(dec_val)
                    r["cleaned"][col_name] = preserved
                    if preserved != cur_val:
                        change_log.append({
                            "source_row_1based": src_row_num,
                            "column": col_name,
                            "raw_value": cur_val,
                            "new_value": preserved,
                            "fault_category": "numeric_format_only_unit_blocked",
                            "rule_id": col_cfg.get("rule_id", f"R_NUM_{col_name}"),
                            "action": "preserved_raw_unit_value",
                            "reversible": True,
                            "authorized_non_imputation": True,
                        })
                    continue

                # Per-metric QC checks
                qc = col_cfg.get("qc_rules") or {}
                qc_action = qc.get("qc_action", "flag_only")
                qc_violations: List[str] = []
                if qc.get("non_negative") and dec_val < 0:
                    qc_violations.append("violates_non_negative")
                if qc.get("integer_only") and dec_val != dec_val.to_integral_value():
                    qc_violations.append("violates_integer_only")
                if qc.get("min_valid") is not None and dec_val < Decimal(str(qc["min_valid"])):
                    qc_violations.append(f"below_min_valid({qc['min_valid']})")
                if qc.get("max_valid") is not None and dec_val > Decimal(str(qc["max_valid"])):
                    qc_violations.append(f"above_max_valid({qc['max_valid']})")
                if qc.get("strict_min") is not None and dec_val <= Decimal(str(qc["strict_min"])):
                    qc_violations.append(f"not_gt_strict_min({qc['strict_min']})")
                if qc.get("strict_max") is not None and dec_val >= Decimal(str(qc["strict_max"])):
                    qc_violations.append(f"not_lt_strict_max({qc['strict_max']})")

                formatted_num = format_decimal(dec_val, col_cfg.get("precision_digits"))
                if qc_violations:
                    for v_msg in qc_violations:
                        r["qc_flags"].append(f"{col_name}:{v_msg}")
                    exceptions.append({
                        "exception_type": "qc_bound_violation",
                        "severity": "warning" if qc_action == "flag_only" else "error",
                        "source_row_1based": src_row_num,
                        "column": col_name,
                        "observed_value": formatted_num,
                        "violations": qc_violations,
                        "action_taken": qc_action,
                        "rule_id": qc.get("rule_id", f"R_QC_{col_name}"),
                    })
                    if qc_action == "null_and_flag":
                        r["statuses"][col_name] = "qc_nullified"
                        formatted_num = ""
                    elif qc_action == "quarantine_row":
                        r["quarantined"] = True
                        r["quarantine_reason"] = f"qc_violation:{col_name}:{','.join(qc_violations)}"
                    elif qc_action == "cap":
                        if qc.get("min_valid") is not None and dec_val < Decimal(str(qc["min_valid"])):
                            formatted_num = format_decimal(Decimal(str(qc["min_valid"])), col_cfg.get("precision_digits"))
                        elif qc.get("max_valid") is not None and dec_val > Decimal(str(qc["max_valid"])):
                            formatted_num = format_decimal(Decimal(str(qc["max_valid"])), col_cfg.get("precision_digits"))
                    else:
                        if r["statuses"][col_name] == "valid":
                            r["statuses"][col_name] = "qc_flagged"

                r["cleaned"][col_name] = formatted_num
                if formatted_num != cur_val:
                    change_log.append({
                        "source_row_1based": src_row_num,
                        "column": col_name,
                        "raw_value": cur_val,
                        "new_value": formatted_num,
                        "fault_category": "numeric_or_unit_standardization",
                        "rule_id": col_cfg.get("rule_id", f"R_NUM_{col_name}"),
                        "action": ",".join(parsed["parse_notes"]) or ("qc_" + qc_action if qc_violations else "numeric_standardized"),
                        "reversible": True,
                        "authorized_non_imputation": True,
                    })

            else:
                # String / free-text / categorical / identifier column
                if (src_row_num, col_name) in unit_cols_updated:
                    r["statuses"][col_name] = "valid"
                    continue
                if dtype == "text":
                    missing_map = {"": "missing_entry"}
                else:
                    missing_map = dict(DEFAULT_STRING_MISSING_MAP)
                for tok, sem in (col_cfg.get("missing_tokens") or {}).items():
                    missing_map[tok.strip().lower()] = sem
                if cur_val.lower() in missing_map and dtype != "identifier":
                    r["statuses"][col_name] = missing_map[cur_val.lower()]
                    r["cleaned"][col_name] = ""
                    if cur_val != "":
                        change_log.append({
                            "source_row_1based": src_row_num,
                            "column": col_name,
                            "raw_value": cur_val,
                            "new_value": "",
                            "fault_category": "missingness_normalization",
                            "rule_id": col_cfg.get("rule_id", f"R_MISS_{col_name}"),
                            "action": f"classified_as:{r['statuses'][col_name]}",
                            "reversible": True,
                            "authorized_non_imputation": True,
                        })
                else:
                    val_out = cur_val
                    # Optional value alias map (e.g. canonical unit strings or controlled vocab)
                    val_aliases: Dict[str, str] = col_cfg.get("value_map") or {}
                    if val_out in val_aliases:
                        val_out = val_aliases[val_out]
                    elif val_out.lower() in {k.lower(): v for k, v in val_aliases.items()}:
                        low_map = {k.lower(): v for k, v in val_aliases.items()}
                        val_out = low_map[val_out.lower()]
                    if col_cfg.get("case_normalize") == "upper":
                        val_out = val_out.upper()
                    elif col_cfg.get("case_normalize") == "lower":
                        val_out = val_out.lower()
                    if val_out != cur_val:
                        r["cleaned"][col_name] = val_out
                        change_log.append({
                            "source_row_1based": src_row_num,
                            "column": col_name,
                            "raw_value": cur_val,
                            "new_value": val_out,
                            "fault_category": "controlled_vocab_normalization",
                            "rule_id": col_cfg.get("rule_id", f"R_VOCAB_{col_name}"),
                            "action": "mapped_controlled_vocab",
                            "reversible": True,
                            "authorized_non_imputation": True,
                        })
                    r["statuses"][col_name] = "valid" if val_out != "" else "missing_entry"
                    allowed = col_cfg.get("allowed_values")
                    if allowed and val_out and val_out not in allowed:
                        r["qc_flags"].append(f"{col_name}:not_in_allowed_values")
                        exceptions.append({
                            "exception_type": "invalid_category_value",
                            "severity": "warning",
                            "source_row_1based": src_row_num,
                            "column": col_name,
                            "observed_value": val_out,
                            "allowed_values": allowed,
                        })

    # Step 3: Aggregate-table cross-column invariant checks
    for r in processed_rows:
        src_row_num = r["source_row_1based"]
        for inv in cross_invariants:
            inv_id = inv.get("id", "R_INV")
            inv_type = inv.get("type")
            if inv_type == "order_le":
                left_c, right_c = inv["left"], inv["right"]
                lv, rv = r["cleaned"].get(left_c, ""), r["cleaned"].get(right_c, "")
                if lv != "" and rv != "":
                    try:
                        if Decimal(lv) > Decimal(rv):
                            r["qc_flags"].append(f"invariant:{inv_id}:{left_c}>{right_c}")
                            exceptions.append({
                                "exception_type": "cross_column_invariant_violation",
                                "severity": "warning",
                                "source_row_1based": src_row_num,
                                "rule_id": inv_id,
                                "detail": f"{left_c} ({lv}) > {right_c} ({rv})",
                                "action_taken": "flag_only",
                            })
                    except InvalidOperation:
                        pass
            elif inv_type == "sum_to_target":
                cols_sum = inv["columns"]
                target = Decimal(str(inv.get("target", "100")))
                tol = Decimal(str(inv.get("tolerance", "1.0")))
                vals_present = [r["cleaned"].get(c, "") for c in cols_sum]
                if all(v != "" for v in vals_present):
                    try:
                        total = sum(Decimal(v) for v in vals_present)
                        if abs(total - target) > tol:
                            r["qc_flags"].append(f"invariant:{inv_id}:sum={format_decimal(total)}")
                            exceptions.append({
                                "exception_type": "cross_column_sum_violation",
                                "severity": "warning",
                                "source_row_1based": src_row_num,
                                "rule_id": inv_id,
                                "detail": f"Sum of {cols_sum} = {format_decimal(total)}, expected {target} +/- {tol}",
                                "action_taken": "flag_only",
                            })
                    except InvalidOperation:
                        pass
            elif inv_type == "se_sd_n_check":
                se_c, sd_c, n_c = inv["se"], inv["sd"], inv["n"]
                tol_rel = float(inv.get("relative_tolerance", 0.05))
                sv, dv, nv = r["cleaned"].get(se_c, ""), r["cleaned"].get(sd_c, ""), r["cleaned"].get(n_c, "")
                if sv != "" and dv != "" and nv != "":
                    try:
                        se_f, sd_f, n_f = float(sv), float(dv), float(nv)
                        if n_f > 0:
                            expected_se = sd_f / math.sqrt(n_f)
                            denom = max(abs(expected_se), 1e-12)
                            if abs(se_f - expected_se) / denom > tol_rel:
                                r["qc_flags"].append(f"invariant:{inv_id}:se_mismatch")
                                exceptions.append({
                                    "exception_type": "se_sd_n_consistency_warning",
                                    "severity": "info",
                                    "source_row_1based": src_row_num,
                                    "rule_id": inv_id,
                                    "detail": f"Reported SE={se_f} vs SD/sqrt(N)={expected_se:.6g} (diagnostic only; published value retained).",
                                })
                    except ValueError:
                        pass

    # Separate QC-quarantined rows before deduplication
    active_rows: List[Dict[str, Any]] = []
    for r in processed_rows:
        if r["quarantined"]:
            quarantine_rows.append({
                "source_row_1based": r["source_row_1based"],
                "quarantine_reason": r["quarantine_reason"],
                "detail": "; ".join(r["qc_flags"]),
                "raw_payload": json.dumps(r["raw_values"], ensure_ascii=False),
            })
        else:
            active_rows.append(r)

    # Step 4: Composite primary-key exact, near, superset, and conflict deduplication
    kept_rows: List[Dict[str, Any]] = []
    exact_dups_dropped = 0
    near_dups_dropped = 0
    conflict_policy = dedup_cfg.get("conflict_policy", "keep_all_flagged")
    tie_breakers: List[Dict[str, str]] = dedup_cfg.get("tie_breakers", [])

    if pk_cols:
        groups: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        key_order: List[str] = []
        for r in active_rows:
            ck = make_canonical_key(r["cleaned"], pk_cols, dedup_cfg)
            if ck not in groups:
                key_order.append(ck)
            groups[ck].append(r)

        compare_cols = [c for c in canonical_headers if c not in pk_cols]
        for ck in key_order:
            grp = groups[ck]
            if len(grp) == 1:
                kept_rows.append(grp[0])
                continue

            # Analyze pairwise equivalence and conflicts within group
            non_empty_sets = [
                {c: r["cleaned"].get(c, "") for c in compare_cols if r["cleaned"].get(c, "") != ""}
                for r in grp
            ]
            # Check for any conflicting non-empty values across the group
            conflicts: Dict[str, List[str]] = {}
            for c in compare_cols:
                distinct_vals = sorted({r["cleaned"].get(c, "") for r in grp if r["cleaned"].get(c, "") != ""})
                if len(distinct_vals) > 1:
                    conflicts[c] = distinct_vals

            if not conflicts:
                # Either exact duplicate, normalized duplicate, or superset duplicate
                raw_sigs = {tuple(r["raw_values"].get(c, "") for c in canonical_headers) for r in grp}
                cleaned_sigs = {tuple(r["cleaned"].get(c, "") for c in compare_cols) for r in grp}
                if len(raw_sigs) == 1:
                    dup_type = "exact_duplicate"
                    winner = grp[0]
                    rationale = "Identical across all raw fields; retained earliest occurrence."
                elif len(cleaned_sigs) == 1:
                    dup_type = "normalized_duplicate"
                    winner = grp[0]
                    rationale = "Identical after lossless encoding/format/unit standardization; retained earliest occurrence."
                else:
                    dup_type = "superset_duplicate"
                    # Pick row with most non-empty fields (stable tie-break: earliest)
                    winner = max(grp, key=lambda r: sum(1 for c in compare_cols if r["cleaned"].get(c, "") != ""))
                    rationale = "No conflicting values; retained most complete record (strict/compatible superset)."

                kept_rows.append(winner)
                dropped = [r for r in grp if r is not winner]
                if dup_type == "exact_duplicate":
                    exact_dups_dropped += len(dropped)
                else:
                    near_dups_dropped += len(dropped)
                duplicate_audit.append({
                    "canonical_key": ck,
                    "duplicate_type": dup_type,
                    "group_size": len(grp),
                    "kept_source_rows": [winner["source_row_1based"]],
                    "dropped_source_rows": [r["source_row_1based"] for r in dropped],
                    "quarantined_source_rows": [],
                    "conflicting_fields": {},
                    "resolution_policy": dup_type,
                    "rationale": rationale,
                })
            else:
                # Conflicting duplicate!
                resolved_winner: Optional[Dict[str, Any]] = None
                tie_rationale = ""
                if conflict_policy == "resolve_by_tie_breaker" and tie_breakers:
                    candidates = list(grp)
                    for tb in tie_breakers:
                        tb_col = tb["column"]
                        tb_order = tb.get("order", "desc")
                        vals = [(r["cleaned"].get(tb_col, ""), r) for r in candidates]
                        non_blank = [x for x in vals if x[0] != ""]
                        if not non_blank:
                            continue
                        best_val = max(x[0] for x in non_blank) if tb_order == "desc" else min(x[0] for x in non_blank)
                        candidates = [x[1] for x in non_blank if x[0] == best_val]
                        if len(candidates) == 1:
                            resolved_winner = candidates[0]
                            tie_rationale = f"Resolved by workorder tie_breaker {tb_col} ({tb_order}={best_val})."
                            break

                if resolved_winner is not None:
                    resolved_winner["qc_flags"].append("primary_key_conflict_resolved_by_rule")
                    kept_rows.append(resolved_winner)
                    dropped = [r for r in grp if r is not resolved_winner]
                    near_dups_dropped += len(dropped)
                    duplicate_audit.append({
                        "canonical_key": ck,
                        "duplicate_type": "conflicting_duplicate",
                        "group_size": len(grp),
                        "kept_source_rows": [resolved_winner["source_row_1based"]],
                        "dropped_source_rows": [r["source_row_1based"] for r in dropped],
                        "quarantined_source_rows": [],
                        "conflicting_fields": conflicts,
                        "resolution_policy": "resolve_by_tie_breaker",
                        "rationale": tie_rationale,
                    })
                    exceptions.append({
                        "exception_type": "primary_key_conflict_resolved",
                        "severity": "warning",
                        "canonical_key": ck,
                        "kept_source_row": resolved_winner["source_row_1based"],
                        "dropped_source_rows": [r["source_row_1based"] for r in dropped],
                        "conflicting_fields": conflicts,
                        "rationale": tie_rationale,
                    })
                elif conflict_policy == "quarantine_conflict":
                    for r in grp:
                        quarantine_rows.append({
                            "source_row_1based": r["source_row_1based"],
                            "quarantine_reason": "primary_key_conflict_unresolved",
                            "detail": json.dumps(conflicts, ensure_ascii=False),
                            "raw_payload": json.dumps(r["raw_values"], ensure_ascii=False),
                        })
                    duplicate_audit.append({
                        "canonical_key": ck,
                        "duplicate_type": "conflicting_duplicate",
                        "group_size": len(grp),
                        "kept_source_rows": [],
                        "dropped_source_rows": [],
                        "quarantined_source_rows": [r["source_row_1based"] for r in grp],
                        "conflicting_fields": conflicts,
                        "resolution_policy": "quarantine_conflict",
                        "rationale": "Unresolved primary-key value conflict; quarantined all rows in group for manual review.",
                    })
                    exceptions.append({
                        "exception_type": "primary_key_conflict_unresolved",
                        "severity": "error",
                        "canonical_key": ck,
                        "source_rows": [r["source_row_1based"] for r in grp],
                        "conflicting_fields": conflicts,
                        "action_taken": "quarantine_conflict",
                    })
                else:
                    # Default safe policy: keep_all_flagged
                    for r in grp:
                        r["qc_flags"].append("primary_key_conflict_manual_review")
                        kept_rows.append(r)
                    duplicate_audit.append({
                        "canonical_key": ck,
                        "duplicate_type": "conflicting_duplicate",
                        "group_size": len(grp),
                        "kept_source_rows": [r["source_row_1based"] for r in grp],
                        "dropped_source_rows": [],
                        "quarantined_source_rows": [],
                        "conflicting_fields": conflicts,
                        "resolution_policy": "keep_all_flagged",
                        "rationale": "Unresolved primary-key value conflict; retained all conflicting rows with flag (zero silent drops).",
                    })
                    exceptions.append({
                        "exception_type": "primary_key_conflict_unresolved",
                        "severity": "error",
                        "canonical_key": ck,
                        "source_rows": [r["source_row_1based"] for r in grp],
                        "conflicting_fields": conflicts,
                        "action_taken": "keep_all_flagged",
                    })
    else:
        # No PK specified: only drop 100% exact duplicates if explicitly enabled
        if dedup_cfg.get("drop_exact_when_no_pk", False):
            seen: Dict[Tuple[str, ...], Dict[str, Any]] = {}
            for r in active_rows:
                sig = tuple(r["cleaned"].get(c, "") for c in canonical_headers)
                if sig in seen:
                    exact_dups_dropped += 1
                    duplicate_audit.append({
                        "canonical_key": "<full_row_exact>",
                        "duplicate_type": "exact_duplicate",
                        "group_size": 2,
                        "kept_source_rows": [seen[sig]["source_row_1based"]],
                        "dropped_source_rows": [r["source_row_1based"]],
                        "quarantined_source_rows": [],
                        "conflicting_fields": {},
                        "resolution_policy": "drop_exact_when_no_pk",
                        "rationale": "Identical full row.",
                    })
                else:
                    seen[sig] = r
                    kept_rows.append(r)
        else:
            kept_rows = active_rows

    # Step 5: Assemble final output columns
    final_headers = list(canonical_headers)
    if emit_status_cols:
        for col_name in canonical_headers:
            col_cfg = columns_cfg.get(col_name, {})
            has_non_valid = any(r["statuses"].get(col_name, "valid") not in ("valid", "true_zero") for r in kept_rows)
            has_qual = any(r["qualifiers"].get(col_name, "") != "" for r in kept_rows)
            has_fn = any(r["footnotes"].get(col_name, "") != "" for r in kept_rows)
            if col_cfg.get("always_emit_status") or has_non_valid:
                final_headers.append(f"{col_name}__status")
            if col_cfg.get("always_emit_qualifier") or has_qual:
                final_headers.append(f"{col_name}__qualifier")
            if col_cfg.get("always_emit_footnote") or has_fn:
                final_headers.append(f"{col_name}__footnote")
    if emit_qc_flags_col:
        final_headers.append("qc_flags")

    # Write cleaned CSV
    cleaned_csv_path = out_dir / f"{table_name}.csv"
    with cleaned_csv_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=final_headers)
        writer.writeheader()
        for r in kept_rows:
            out_row = {c: r["cleaned"].get(c, "") for c in canonical_headers}
            for h in final_headers:
                if h.endswith("__status"):
                    base = h[: -len("__status")]
                    out_row[h] = r["statuses"].get(base, "valid")
                elif h.endswith("__qualifier"):
                    base = h[: -len("__qualifier")]
                    out_row[h] = r["qualifiers"].get(base, "")
                elif h.endswith("__footnote"):
                    base = h[: -len("__footnote")]
                    out_row[h] = r["footnotes"].get(base, "")
                elif h == "qc_flags":
                    out_row[h] = "; ".join(r["qc_flags"])
            writer.writerow(out_row)

    # Write quarantine CSV (always created cleanly even if empty for uniform auditing)
    quarantine_csv_path = out_dir / "quarantine_rows.csv"
    with quarantine_csv_path.open("w", encoding="utf-8", newline="") as f:
        q_fields = ["source_row_1based", "quarantine_reason", "detail", "raw_payload"]
        writer = csv.DictWriter(f, fieldnames=q_fields)
        writer.writeheader()
        for qr in quarantine_rows:
            writer.writerow(qr)

    # Write change_log.jsonl & change_log.csv
    change_log_jsonl_path = out_dir / "change_log.jsonl"
    with change_log_jsonl_path.open("w", encoding="utf-8") as f:
        for ch in change_log:
            f.write(json.dumps(ch, ensure_ascii=False) + "\n")

    change_log_csv_path = out_dir / "change_log.csv"
    cl_fields = [
        "source_row_1based", "column", "raw_value", "new_value",
        "fault_category", "rule_id", "action", "reversible", "authorized_non_imputation",
    ]
    with change_log_csv_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=cl_fields)
        writer.writeheader()
        for ch in change_log:
            writer.writerow(ch)

    # Write unit_conversion_map.csv
    unit_map_path = out_dir / "unit_conversion_map.csv"
    uc_fields = [
        "source_row_1based", "column", "original_value", "original_unit",
        "target_unit", "standardized_value", "formula", "inverse_formula", "status", "reversible",
    ]
    with unit_map_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=uc_fields)
        writer.writeheader()
        for uc in unit_conv_records:
            writer.writerow(uc)

    # Write duplicate_audit.csv & duplicate_groups.json
    dup_csv_path = out_dir / "duplicate_audit.csv"
    with dup_csv_path.open("w", encoding="utf-8", newline="") as f:
        d_fields = [
            "canonical_key", "duplicate_type", "group_size", "kept_source_rows",
            "dropped_source_rows", "quarantined_source_rows", "conflicting_fields",
            "resolution_policy", "rationale",
        ]
        writer = csv.DictWriter(f, fieldnames=d_fields)
        writer.writeheader()
        for da in duplicate_audit:
            writer.writerow({
                **da,
                "kept_source_rows": json.dumps(da["kept_source_rows"]),
                "dropped_source_rows": json.dumps(da["dropped_source_rows"]),
                "quarantined_source_rows": json.dumps(da["quarantined_source_rows"]),
                "conflicting_fields": json.dumps(da["conflicting_fields"], ensure_ascii=False),
            })

    (out_dir / "exceptions.json").write_text(
        json.dumps(exceptions, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # Save row lineage in work_dir for independent verification
    lineage = [
        {
            "cleaned_row_index_0based": idx,
            "source_row_1based": r["source_row_1based"],
            "canonical_key": make_canonical_key(r["cleaned"], pk_cols, dedup_cfg) if pk_cols else "",
            "raw_values": r["raw_values"],
            "statuses": r["statuses"],
        }
        for idx, r in enumerate(kept_rows)
    ]
    (work_dir / "row_lineage.json").write_text(
        json.dumps(lineage, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # Compute exact programmatic quality_report directly from kept_rows & accounting
    raw_total_non_header = len(raw_info["rows"]) + len(raw_info["ragged_rows"]) + len(raw_info["blank_rows"])
    accounting = {
        "raw_total_rows_after_header": raw_total_non_header,
        "blank_rows_removed": len(raw_info["blank_rows"]),
        "parsable_input_rows": len(raw_info["rows"]),
        "exact_duplicates_dropped": exact_dups_dropped,
        "near_duplicates_dropped": near_dups_dropped,
        "quarantined_rows": len(quarantine_rows),
        "cleaned_output_rows": len(kept_rows),
        "balance_residual": (
            raw_total_non_header
            - len(raw_info["blank_rows"])
            - exact_dups_dropped
            - near_dups_dropped
            - len(quarantine_rows)
            - len(kept_rows)
        ),
    }

    column_reports: Dict[str, Any] = {}
    for col_name in canonical_headers:
        col_cfg = columns_cfg.get(col_name, {})
        vals = [r["cleaned"].get(col_name, "") for r in kept_rows]
        n_rows = len(vals)
        n_missing = sum(1 for v in vals if v == "")
        status_counts = Counter(r["statuses"].get(col_name, "valid") for r in kept_rows)
        col_changes = [c for c in change_log if c["column"] == col_name]
        col_qc_flags = sum(1 for r in kept_rows for fl in r["qc_flags"] if fl.startswith(f"{col_name}:"))

        # Downstream statistical & charting readiness metadata (no population inference!)
        caveats: List[str] = []
        if n_rows > 0 and n_missing == n_rows:
            caveats.append("All-null column: exclude from quantitative plots and statistical comparisons.")
        if status_counts.get("below_lod", 0) or status_counts.get("below_loq", 0) or status_counts.get("censored_lt", 0) or status_counts.get("censored_gt", 0):
            caveats.append("Contains left/right-censored (<LOD/<LOQ/inequality) entries: require censoring-aware methods; do not substitute 0.")
        if status_counts.get("not_detected", 0):
            caveats.append("Contains explicit not-detected (ND) entries distinct from true zero (0).")
        if status_counts.get("unit_blocked", 0):
            caveats.append("Contains dimensionally incompatible unit rows blocked from conversion: filter or supply conversion factor before plotting.")
        if col_qc_flags > 0:
            caveats.append(f"Contains {col_qc_flags} QC flag(s): inspect qc_flags and exceptions.json before downstream aggregation or plotting.")

        column_reports[col_name] = {
            "dtype": col_cfg.get("dtype", "string"),
            "recommended_sql_type": _infer_sql_type(col_cfg.get("dtype", "string")),
            "measurement_level": col_cfg.get("measurement_level", "unspecified"),
            "target_unit": col_cfg.get("target_unit"),
            "non_empty_count": n_rows - n_missing,
            "missing_count": n_missing,
            "missing_rate": round(n_missing / n_rows, 6) if n_rows > 0 else 0.0,
            "all_null": n_rows > 0 and n_missing == n_rows,
            "status_breakdown": dict(status_counts),
            "qc_flag_count": col_qc_flags,
            "cell_changes_logged": len(col_changes),
            "downstream_readiness": {
                "nullable": n_missing > 0,
                "is_primary_key": col_name in pk_cols,
                "recommended_sql_column_def": f'"{col_name}" {_infer_sql_type(col_cfg.get("dtype", "string"))}{" NOT NULL" if (n_missing == 0 and n_rows > 0) or col_name in pk_cols else ""}',
                "recommended_chart_role": col_cfg.get(
                    "recommended_chart_role",
                    "axis_or_facet_identifier" if col_name in pk_cols else ("numeric_metric_with_error_bar_or_dot" if col_cfg.get("dtype") in ("float", "int", "numeric") else "grouping_or_label"),
                ),
                "caveats": caveats,
            },
        }

    # Build database readiness DDL recommendation
    ddl_cols = [cr["downstream_readiness"]["recommended_sql_column_def"] for cr in column_reports.values()]
    has_unresolved_pk_conflict = any(e.get("exception_type") == "primary_key_conflict_unresolved" for e in exceptions)
    if pk_cols and not has_unresolved_pk_conflict:
        pk_quoted = ", ".join(f'"{c}"' for c in pk_cols if c in column_reports)
        if pk_quoted:
            ddl_cols.append(f"PRIMARY KEY ({pk_quoted})")
    recommended_ddl = f'CREATE TABLE "{table_name}" (\n  ' + ",\n  ".join(ddl_cols) + "\n);" if ddl_cols else ""

    quality_report = {
        "engine_version": ENGINE_VERSION,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "table_name": table_name,
        "table_nature": rules.get("table_nature", "published_aggregate"),
        "imputation_performed": False,
        "input_file": str(input_path),
        "input_sha256": raw_info["file_sha256"],
        "encoding_used": raw_info["encoding_used"],
        "header_renames": header_renames,
        "primary_key": pk_cols,
        "row_accounting": accounting,
        "change_summary_by_category": dict(Counter(c["fault_category"] for c in change_log)),
        "total_cell_changes": len(change_log),
        "duplicate_groups_count": len(duplicate_audit),
        "duplicate_groups_by_type": dict(Counter(d["duplicate_type"] for d in duplicate_audit)),
        "unit_conversions_count": sum(1 for u in unit_conv_records if u["status"] == "converted"),
        "unit_conversions_blocked_count": sum(1 for u in unit_conv_records if u["status"].startswith("blocked")),
        "exceptions_count": len(exceptions),
        "exceptions_by_type": dict(Counter(e["exception_type"] for e in exceptions)),
        "database_readiness": {
            "primary_key": pk_cols,
            "primary_key_unique_clean": not has_unresolved_pk_conflict,
            "recommended_sql_ddl": recommended_ddl,
        },
        "columns": column_reports,
    }

    qr_json_path = out_dir / "quality_report.json"
    qr_json_path.write_text(json.dumps(quality_report, ensure_ascii=False, indent=2), encoding="utf-8")

    # Programmatically render quality_report.md directly from quality_report dict
    md_lines = [
        f"# Data Quality & Cleaning Audit Report — `{table_name}`",
        "",
        f"- **Generated (UTC)**: `{quality_report['generated_at_utc']}`",
        f"- **Engine Version**: `{ENGINE_VERSION}`",
        f"- **Table Nature**: `{quality_report['table_nature']}` (Imputation Performed: `{quality_report['imputation_performed']}`)",
        f"- **Input File**: `{input_path.name}` (SHA-256: `{raw_info['file_sha256'][:16]}...`, Encoding: `{raw_info['encoding_used']}`)",
        f"- **Primary Key**: `{', '.join(pk_cols) if pk_cols else 'None declared'}`",
        "",
        "## 1. Row Accounting (Exact Balance)",
        "",
        "| Metric | Count |",
        "|---|---:|",
        f"| Raw rows after header | {accounting['raw_total_rows_after_header']} |",
        f"| Blank rows removed | {accounting['blank_rows_removed']} |",
        f"| Exact duplicates dropped | {accounting['exact_duplicates_dropped']} |",
        f"| Near/superset/resolved duplicates dropped | {accounting['near_duplicates_dropped']} |",
        f"| Quarantined rows | {accounting['quarantined_rows']} |",
        f"| **Cleaned output rows** | **{accounting['cleaned_output_rows']}** |",
        f"| Accounting residual (must be 0) | {accounting['balance_residual']} |",
        "",
        "## 2. Per-Column Issue Inventory & Downstream Readiness",
        "",
        "| Column | Type | Unit | Non-Empty | Missing | Missing Rate | QC Flags | Cell Changes | Status Breakdown |",
        "|---|---|---|---:|---:|---:|---:|---:|---|",
    ]
    for cname, cr in column_reports.items():
        sb = ", ".join(f"{k}:{v}" for k, v in sorted(cr["status_breakdown"].items()))
        md_lines.append(
            f"| `{cname}` | `{cr['dtype']}` | `{cr['target_unit'] or '-'}` | {cr['non_empty_count']} | "
            f"{cr['missing_count']} | {cr['missing_rate']:.6f} | {cr['qc_flag_count']} | "
            f"{cr['cell_changes_logged']} | {sb} |"
        )
    md_lines.extend([
        "",
        "## 3. Summary of Cleaning Actions & Exceptions",
        "",
        f"- **Total logged cell changes**: {quality_report['total_cell_changes']} (`change_log.jsonl`)",
        f"- **Unit conversions completed / blocked**: {quality_report['unit_conversions_count']} / {quality_report['unit_conversions_blocked_count']} (`unit_conversion_map.csv`)",
        f"- **Duplicate groups audited**: {quality_report['duplicate_groups_count']} (`duplicate_audit.csv`)",
        f"- **Exceptions logged**: {quality_report['exceptions_count']} (`exceptions.json`)",
        "",
    ])
    if quality_report["exceptions_by_type"]:
        md_lines.append("### Exceptions by Type")
        md_lines.append("")
        for etype, ecnt in sorted(quality_report["exceptions_by_type"].items()):
            md_lines.append(f"- `{etype}`: {ecnt}")
        md_lines.append("")

    md_lines.append("## 4. Downstream Statistical & Charting Caveats")
    md_lines.append("")
    if quality_report["table_nature"] == "published_aggregate":
        md_lines.append(
            "- **Table-Level Guardrail (`published_aggregate`)**: This table contains published aggregate summaries, "
            "not raw individual observations. Do not pool rows as i.i.d. raw samples, infer population variance, "
            "or impute missing/censored values."
        )
    for cname, cr in column_reports.items():
        if cr["downstream_readiness"]["caveats"]:
            md_lines.append(f"- **`{cname}`** (`{cr['downstream_readiness']['recommended_chart_role']}`): " + " ".join(cr["downstream_readiness"]["caveats"]))

    if recommended_ddl:
        md_lines.extend([
            "",
            "## 5. Database Ingestion Schema & Constraint Readiness",
            "",
            "```sql",
            recommended_ddl,
            "```",
        ])
        if has_unresolved_pk_conflict:
            md_lines.append(
                "- **Primary-Key Conflict Notice**: Unresolved primary-key conflicts remain flagged (`primary_key_conflict_manual_review`); resolve or partition conflicting rows before enforcing a strict database `PRIMARY KEY` constraint."
            )

    (out_dir / "quality_report.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    # Persist normalized rules for reproducibility and verifier consistency
    rules_used_path = out_dir / "rules_used.json"
    rules_used_text = json.dumps(rules, ensure_ascii=False, indent=2)
    rules_used_path.write_text(rules_used_text, encoding="utf-8")
    (work_dir / "rules_normalized.json").write_text(rules_used_text, encoding="utf-8")

    # Render optional 300-DPI diagnostic quality audit summary chart
    chart_path = out_dir / "quality_audit_summary.png"
    chart_created = False
    if rules.get("emit_diagnostic_chart", True):
        chart_created = _render_diagnostic_quality_chart(
            chart_path,
            table_name,
            accounting,
            column_reports,
            quality_report["change_summary_by_category"],
        )

    # Emit standalone reproducible pipeline runner
    repro_path = out_dir / "reproduce_cleaning.py"
    _write_reproduce_script(
        repro_path=repro_path,
        engine_script=Path(__file__).resolve(),
        verify_script=Path(__file__).resolve().parent / "verify_consistency.py",
        input_path=input_path.resolve(),
        rules_used_path=rules_used_path.resolve(),
        out_dir=out_dir.resolve(),
        work_dir=work_dir.resolve(),
        table_name=table_name,
        case_json_path=case_json_path.resolve() if (case_json_path and case_json_path.exists()) else None,
    )

    outputs_dict: Dict[str, Any] = {
        "cleaned_csv": str(cleaned_csv_path),
        "cleaned_csv_sha256": sha256_file(cleaned_csv_path),
        "rules_used_json": str(rules_used_path),
        "quarantine_csv": str(quarantine_csv_path),
        "change_log_jsonl": str(change_log_jsonl_path),
        "change_log_csv": str(change_log_csv_path),
        "unit_conversion_map_csv": str(unit_map_path),
        "duplicate_audit_csv": str(dup_csv_path),
        "exceptions_json": str(out_dir / "exceptions.json"),
        "quality_report_json": str(qr_json_path),
        "quality_report_md": str(out_dir / "quality_report.md"),
        "reproduce_script_py": str(repro_path),
        "row_lineage_json": str(work_dir / "row_lineage.json"),
    }
    if chart_created:
        outputs_dict["diagnostic_chart_png"] = str(chart_path)

    # Write run_manifest.json
    manifest = {
        "engine_version": ENGINE_VERSION,
        "python_version": sys.version.split()[0],
        "executed_at_utc": datetime.now(timezone.utc).isoformat(),
        "table_name": table_name,
        "input_file": str(input_path),
        "input_sha256": raw_info["file_sha256"],
        "rules_file": str(rules_used_path),
        "source_rules_file": str(rules_path),
        "rules_sha256": sha256_file(rules_used_path),
        "canonical_headers": canonical_headers,
        "final_headers": final_headers,
        "primary_key": pk_cols,
        "row_accounting": accounting,
        "outputs": outputs_dict,
    }
    if (case_json_path and case_json_path.exists()) or rules.get("emit_result_json", False):
        res_path = build_contract_result_json(case_json_path, out_dir, manifest, quality_report, exceptions)
        manifest["outputs"]["result_json"] = str(res_path)

    (out_dir / "run_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description="Rule-driven deterministic scientific data cleaning engine.")
    parser.add_argument("--input", type=Path, required=True, help="Path to raw tabular file (CSV/TSV/DATA/JSON/JSONL/XLSX/SQLite).")
    parser.add_argument("--rules", type=Path, required=True, help="Path to declarative rules.json (or auto_rules.json).")
    parser.add_argument("--out-dir", type=Path, default=Path("/app/output"), help="Output directory.")
    parser.add_argument("--work-dir", type=Path, default=Path("/app/work"), help="Work directory.")
    parser.add_argument("--table-name", type=str, default="cleaned_data", help="Base filename for cleaned CSV.")
    parser.add_argument("--case-json", type=Path, default=None, help="Optional /input/case.json to auto-generate contract-compliant result.json.")
    parser.add_argument("--sqlite-table", type=str, default=None, help="Optional SQLite table name when --input is a .db/.sqlite file.")
    parser.add_argument("--sheet-name", type=str, default=None, help="Optional worksheet name when --input is an .xlsx file.")
    args = parser.parse_args()

    manifest = run_cleaning(
        args.input,
        args.rules,
        args.out_dir,
        args.work_dir,
        args.table_name,
        case_json_path=args.case_json,
        sqlite_table=args.sqlite_table,
        sheet_name=args.sheet_name,
    )
    print(json.dumps({
        "status": "cleaned",
        "table_name": args.table_name,
        "row_accounting": manifest["row_accounting"],
        "cleaned_csv": manifest["outputs"]["cleaned_csv"],
        "quality_report_json": manifest["outputs"]["quality_report_json"],
        "result_json": manifest["outputs"].get("result_json"),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
