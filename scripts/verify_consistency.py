#!/usr/bin/env python3
"""Independent Report-to-Table Consistency Auditor & Output Contract Verifier.

Independently reloads saved cleaning artifacts from disk and verifies 8 hard
invariants (zero reliance on in-memory engine state):
  I1. Row accounting balance (raw - blank - dups - quarantined == cleaned)
  I2. Per-column missing count & missing rate exact parity
  I3. Cell-level change_log completeness, chain continuity & output accuracy
  I4. Zero unauthorized imputation (Revision 2 integrity check)
  I5. Primary-key uniqueness or explicit conflict flagging
  I6. Unit conversion mathematical reversibility round-trip
  I7. result.json schema vs case.json output_contract & artifact existence
  I8. quality_report.md numeric parity with verified quality_report.json
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from cleaning_engine import (  # noqa: E402
    DEFAULT_MISSING_MAP,
    DEFAULT_STRING_MISSING_MAP,
    convert_unit_decimal,
    make_canonical_key,
)


def read_csv_rows(path: Path) -> Tuple[List[str], List[Dict[str, str]]]:
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        headers = list(reader.fieldnames or [])
        rows = list(reader)
    return headers, rows


def read_jsonl(path: Path) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    if not path.exists():
        return items
    for ln in path.read_text(encoding="utf-8").splitlines():
        if ln.strip():
            items.append(json.loads(ln))
    return items


def check_contract_keys(result_obj: Dict[str, Any], output_contract: Any) -> List[str]:
    missing: List[str] = []
    if isinstance(output_contract, list):
        for k in output_contract:
            if isinstance(k, str) and k not in result_obj:
                missing.append(k)
    elif isinstance(output_contract, dict):
        req = output_contract.get("required") or output_contract.get("required_fields")
        if isinstance(req, list):
            for k in req:
                if isinstance(k, str) and k not in result_obj:
                    missing.append(k)
        elif isinstance(output_contract.get("fields"), dict):
            for k in output_contract["fields"].keys():
                if k not in result_obj:
                    missing.append(k)
        elif isinstance(output_contract.get("fields"), list):
            for item in output_contract["fields"]:
                if isinstance(item, str) and item not in result_obj:
                    missing.append(item)
                elif isinstance(item, dict) and item.get("name") and item["name"] not in result_obj:
                    missing.append(item["name"])
        else:
            # Treat top-level keys of output_contract (excluding metadata keys) as required fields
            meta_keys = {"schema_version", "description", "notes", "format", "type", "required_files", "files"}
            for k in output_contract.keys():
                if k not in meta_keys and k not in result_obj:
                    missing.append(k)
    return missing


def verify_all(
    output_dir: Path,
    work_dir: Path,
    case_json_path: Optional[Path],
    require_result_json: bool,
    regenerate_report: bool,
) -> Dict[str, Any]:
    checks: Dict[str, Dict[str, Any]] = {}
    manifest_path = output_dir / "run_manifest.json"
    qr_json_path = output_dir / "quality_report.json"
    qr_md_path = output_dir / "quality_report.md"

    if not manifest_path.exists() or not qr_json_path.exists():
        return {
            "verified_at_utc": datetime.now(timezone.utc).isoformat(),
            "overall_status": "FAIL",
            "fatal_error": f"Missing required audit files in {output_dir} (run_manifest.json / quality_report.json).",
            "checks": checks,
        }

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    qr = json.loads(qr_json_path.read_text(encoding="utf-8"))
    rules_path = Path(manifest["rules_file"])
    rules = json.loads(rules_path.read_text(encoding="utf-8-sig")) if rules_path.exists() else {}

    cleaned_csv_path = Path(manifest["outputs"]["cleaned_csv"])
    if not cleaned_csv_path.exists():
        cleaned_csv_path = output_dir / cleaned_csv_path.name
    quarantine_csv_path = output_dir / "quarantine_rows.csv"
    dup_csv_path = output_dir / "duplicate_audit.csv"
    change_log_path = output_dir / "change_log.jsonl"
    unit_map_path = output_dir / "unit_conversion_map.csv"
    exceptions_path = output_dir / "exceptions.json"
    lineage_path = work_dir / "row_lineage.json"

    cleaned_headers, cleaned_rows = read_csv_rows(cleaned_csv_path)
    _, quarantine_rows = read_csv_rows(quarantine_csv_path) if quarantine_csv_path.exists() else ([], [])
    _, dup_rows = read_csv_rows(dup_csv_path) if dup_csv_path.exists() else ([], [])
    change_log = read_jsonl(change_log_path)
    exceptions = json.loads(exceptions_path.read_text(encoding="utf-8")) if exceptions_path.exists() else []
    lineage = json.loads(lineage_path.read_text(encoding="utf-8")) if lineage_path.exists() else []

    # I1: Row accounting balance
    acct = qr["row_accounting"]
    actual_cleaned = len(cleaned_rows)
    actual_quarantined = len(quarantine_rows)
    actual_dropped_dups = sum(len(json.loads(d["dropped_source_rows"])) for d in dup_rows if d.get("dropped_source_rows"))
    reported_dropped_dups = int(acct["exact_duplicates_dropped"]) + int(acct["near_duplicates_dropped"])
    computed_residual = (
        int(acct["raw_total_rows_after_header"])
        - int(acct["blank_rows_removed"])
        - actual_dropped_dups
        - actual_quarantined
        - actual_cleaned
    )
    i1_issues: List[str] = []
    if actual_cleaned != int(acct["cleaned_output_rows"]):
        i1_issues.append(f"cleaned_rows mismatch: csv={actual_cleaned}, report={acct['cleaned_output_rows']}")
    if actual_quarantined != int(acct["quarantined_rows"]):
        i1_issues.append(f"quarantined_rows mismatch: csv={actual_quarantined}, report={acct['quarantined_rows']}")
    if actual_dropped_dups != reported_dropped_dups:
        i1_issues.append(f"dropped_dups mismatch: audit_csv={actual_dropped_dups}, report={reported_dropped_dups}")
    if computed_residual != 0:
        i1_issues.append(f"accounting balance residual != 0 ({computed_residual})")
    checks["I1_row_accounting_balance"] = {
        "status": "PASS" if not i1_issues else "FAIL",
        "actual_cleaned_rows": actual_cleaned,
        "actual_quarantined_rows": actual_quarantined,
        "actual_dropped_duplicates": actual_dropped_dups,
        "computed_residual": computed_residual,
        "issues": i1_issues,
    }

    # I2: Per-column missingness exact parity
    canonical_headers: List[str] = manifest.get("canonical_headers", [])
    i2_issues: List[str] = []
    for col in canonical_headers:
        actual_missing = sum(1 for r in cleaned_rows if r.get(col, "") == "")
        actual_non_empty = actual_cleaned - actual_missing
        actual_rate = round(actual_missing / actual_cleaned, 6) if actual_cleaned > 0 else 0.0
        rep_col = qr.get("columns", {}).get(col)
        if not rep_col:
            i2_issues.append(f"column '{col}' missing from quality_report.json")
            continue
        if actual_missing != int(rep_col["missing_count"]):
            i2_issues.append(f"col '{col}' missing_count mismatch: csv={actual_missing}, report={rep_col['missing_count']}")
        if actual_non_empty != int(rep_col["non_empty_count"]):
            i2_issues.append(f"col '{col}' non_empty_count mismatch: csv={actual_non_empty}, report={rep_col['non_empty_count']}")
        if abs(actual_rate - float(rep_col["missing_rate"])) > 1e-6:
            i2_issues.append(f"col '{col}' missing_rate mismatch: csv={actual_rate}, report={rep_col['missing_rate']}")
    checks["I2_column_missing_exact_match"] = {
        "status": "PASS" if not i2_issues else "FAIL",
        "columns_checked": len(canonical_headers),
        "issues": i2_issues,
    }

    # I3 & I4: Change-log completeness, chain continuity, output accuracy, and zero unauthorized imputation
    changes_by_cell: Dict[Tuple[int, str], List[Dict[str, Any]]] = defaultdict(list)
    for ch in change_log:
        changes_by_cell[(int(ch["source_row_1based"]), str(ch["column"]))].append(ch)

    i3_issues: List[str] = []
    i4_issues: List[str] = []
    imputation_allowed = bool(rules.get("workorder_authorized_imputation", False))

    if len(lineage) != actual_cleaned:
        i3_issues.append(f"row_lineage length ({len(lineage)}) != cleaned CSV rows ({actual_cleaned})")
    else:
        for idx, lin in enumerate(lineage):
            src_row = int(lin["source_row_1based"])
            raw_vals: Dict[str, str] = lin["raw_values"]
            out_row = cleaned_rows[idx]
            for col in canonical_headers:
                rv = raw_vals.get(col, "")
                cv = out_row.get(col, "")
                entries = changes_by_cell.get((src_row, col), [])
                if rv != cv:
                    if not entries:
                        i3_issues.append(f"UNLOGGED CELL CHANGE at row {src_row} col '{col}': '{rv}' -> '{cv}'")
                    else:
                        if entries[0]["raw_value"] != rv:
                            i3_issues.append(
                                f"change_log chain start mismatch at row {src_row} col '{col}': "
                                f"log='{entries[0]['raw_value']}' vs raw='{rv}'"
                            )
                        if entries[-1]["new_value"] != cv:
                            i3_issues.append(
                                f"change_log chain end mismatch at row {src_row} col '{col}': "
                                f"log='{entries[-1]['new_value']}' vs cleaned='{cv}'"
                            )
                        for k in range(len(entries) - 1):
                            if entries[k]["new_value"] != entries[k + 1]["raw_value"]:
                                i3_issues.append(
                                    f"change_log broken chain at row {src_row} col '{col}' step {k}->{k+1}"
                                )
                elif entries:
                    if entries[-1]["new_value"] != cv:
                        i3_issues.append(
                            f"change_log disagrees with unchanged cell at row {src_row} col '{col}': "
                            f"log='{entries[-1]['new_value']}' vs cleaned='{cv}'"
                        )

                # I4: Unauthorized imputation check (dtype-aware)
                col_dtype = (rules.get("columns") or {}).get(col, {}).get("dtype", "string")
                if col_dtype in ("numeric", "float", "int"):
                    raw_is_missing = rv.strip() == "" or rv.strip().lower() in DEFAULT_MISSING_MAP
                elif col_dtype in ("text", "identifier"):
                    raw_is_missing = rv.strip() == ""
                else:
                    raw_is_missing = rv.strip() == "" or (rv.strip().lower() in DEFAULT_STRING_MISSING_MAP and rv != cv)
                if raw_is_missing and cv != "" and not imputation_allowed:
                    has_verified_repair = any(
                        e.get("fault_category") == "verified_source_repair" and e.get("authorized_non_imputation")
                        for e in entries
                    )
                    if not has_verified_repair:
                        i4_issues.append(
                            f"UNAUTHORIZED IMPUTATION at row {src_row} col '{col}': raw='{rv}' became '{cv}'"
                        )

    checks["I3_change_log_completeness_and_accuracy"] = {
        "status": "PASS" if not i3_issues else "FAIL",
        "logged_changes_total": len(change_log),
        "issues": i3_issues[:30],
        "total_issue_count": len(i3_issues),
    }
    checks["I4_zero_unauthorized_imputation"] = {
        "status": "PASS" if not i4_issues else "FAIL",
        "workorder_authorized_imputation": imputation_allowed,
        "issues": i4_issues[:30],
    }

    # I5: Primary-key uniqueness or explicit conflict flagging
    pk_cols: List[str] = manifest.get("primary_key", [])
    dedup_cfg = rules.get("deduplication", {})
    i5_issues: List[str] = []
    if pk_cols:
        key_rows: Dict[str, List[Dict[str, str]]] = defaultdict(list)
        for r in cleaned_rows:
            ck = make_canonical_key(r, pk_cols, dedup_cfg)
            key_rows[ck].append(r)
        exception_conflict_keys = {
            e.get("canonical_key")
            for e in exceptions
            if e.get("exception_type") == "primary_key_conflict_unresolved"
        }
        for ck, rows_with_k in key_rows.items():
            if len(rows_with_k) > 1:
                all_flagged = all("primary_key_conflict_manual_review" in r.get("qc_flags", "") for r in rows_with_k)
                if not all_flagged or ck not in exception_conflict_keys:
                    i5_issues.append(
                        f"Unflagged duplicate primary key '{ck}' appears {len(rows_with_k)} times in cleaned CSV."
                    )
    checks["I5_primary_key_uniqueness_or_flagged"] = {
        "status": "PASS" if not i5_issues else "FAIL",
        "primary_key": pk_cols,
        "issues": i5_issues,
    }

    # I6: Unit conversion reversibility round-trip
    i6_issues: List[str] = []
    conv_checked = 0
    if unit_map_path.exists():
        _, uc_rows = read_csv_rows(unit_map_path)
        custom_units = rules.get("custom_unit_conversions", {})
        cols_cfg = rules.get("columns", {})
        for uc in uc_rows:
            if uc.get("status") != "converted" or str(uc.get("reversible", "")).lower() != "true":
                continue
            conv_checked += 1
            col_c = cols_cfg.get(uc["column"], {})
            prec = col_c.get("precision_digits")
            try:
                orig = Decimal(uc["original_value"])
                std = Decimal(uc["standardized_value"])
            except InvalidOperation:
                i6_issues.append(f"Non-decimal values in unit_conversion_map row {uc['source_row_1based']}")
                continue
            # Build inverse custom map if needed
            inv_custom: Dict[str, Any] = {}
            for k, spec in custom_units.items():
                if "->" in k:
                    a, b = k.split("->", 1)
                    fac = Decimal(str(spec.get("factor", "1")))
                    off = Decimal(str(spec.get("offset", "0")))
                    if fac != 0:
                        inv_custom[f"{b}->{a}"] = {"factor": str(Decimal("1") / fac), "offset": str(-off / fac)}
            rt_val, _, err, _ = convert_unit_decimal(std, uc["target_unit"], uc["original_unit"], inv_custom)
            if err is not None or rt_val is None:
                i6_issues.append(f"Round-trip failed for row {uc['source_row_1based']} ({uc['target_unit']}->{uc['original_unit']}): {err}")
                continue
            # Allow rounding tolerance when precision_digits was configured
            if prec is not None:
                # Scale rounding half-ULP back to original unit
                half_ulp_std = Decimal("0.5") * (Decimal("1").scaleb(-int(prec)))
                one_unit_rt, _, _, _ = convert_unit_decimal(Decimal("1"), uc["target_unit"], uc["original_unit"], inv_custom)
                zero_rt, _, _, _ = convert_unit_decimal(Decimal("0"), uc["target_unit"], uc["original_unit"], inv_custom)
                scale = abs((one_unit_rt or Decimal("1")) - (zero_rt or Decimal("0")))
                tol = max(half_ulp_std * scale * Decimal("1.05"), Decimal("1e-9"))
            else:
                tol = max(abs(orig) * Decimal("1e-9"), Decimal("1e-9"))
            if abs(rt_val - orig) > tol:
                i6_issues.append(
                    f"Unit round-trip drift row {uc['source_row_1based']} col '{uc['column']}': "
                    f"orig={orig}, roundtrip={rt_val}, tol={tol}"
                )
    checks["I6_unit_conversion_reversibility"] = {
        "status": "PASS" if not i6_issues else "FAIL",
        "conversions_verified": conv_checked,
        "issues": i6_issues,
    }

    # I7: result.json output_contract & artifact existence
    i7_issues: List[str] = []
    result_json_path = output_dir / "result.json"
    if result_json_path.exists():
        try:
            res_obj = json.loads(result_json_path.read_text(encoding="utf-8"))
            if not res_obj.get("case_id"):
                i7_issues.append("result.json missing non-empty 'case_id'")
            for req_meta in ("status", "sources", "uncertainty", "change_records"):
                if req_meta not in res_obj:
                    i7_issues.append(f"result.json missing provenance field '{req_meta}'")
            if case_json_path and case_json_path.exists():
                case_obj = json.loads(case_json_path.read_text(encoding="utf-8-sig"))
                expected_cid = case_obj.get("case_id") or case_obj.get("id")
                if expected_cid and res_obj.get("case_id") != expected_cid:
                    i7_issues.append(f"case_id mismatch: result.json='{res_obj.get('case_id')}' vs case.json='{expected_cid}'")
                if case_obj.get("output_contract") is not None:
                    missing_c = check_contract_keys(res_obj, case_obj["output_contract"])
                    for mk in missing_c:
                        i7_issues.append(f"result.json missing output_contract field '{mk}'")
        except Exception as exc:
            i7_issues.append(f"result.json parse error: {exc}")
    elif require_result_json:
        i7_issues.append(f"result.json not found at {result_json_path}")

    # Verify all manifest output paths exist
    for k, p_val in manifest.get("outputs", {}).items():
        if k.endswith("_sha256") or p_val is None:
            continue
        if isinstance(p_val, list):
            for item_p in p_val:
                if item_p and not Path(item_p).exists():
                    i7_issues.append(f"Manifest output '{k}' item does not exist on disk: {item_p}")
        else:
            p = Path(str(p_val))
            if not p.exists():
                i7_issues.append(f"Manifest output '{k}' does not exist on disk: {p}")

    checks["I7_output_contract_and_artifacts"] = {
        "status": "PASS" if not i7_issues else "FAIL",
        "result_json_present": result_json_path.exists(),
        "issues": i7_issues,
    }

    # I8: Markdown report numeric sync
    i8_issues: List[str] = []
    if not qr_md_path.exists():
        i8_issues.append("quality_report.md does not exist")
    else:
        md_text = qr_md_path.read_text(encoding="utf-8")
        expected_snippets = [
            f"| **Cleaned output rows** | **{actual_cleaned}** |",
            f"| Accounting residual (must be 0) | 0 |",
            f"**Total logged cell changes**: {len(change_log)}",
            f"**Exceptions logged**: {len(exceptions)}",
        ]
        for sn in expected_snippets:
            if sn not in md_text:
                i8_issues.append(f"quality_report.md missing synchronized figure: {sn}")
    checks["I8_markdown_report_numeric_sync"] = {
        "status": "PASS" if not i8_issues else "FAIL",
        "issues": i8_issues,
    }

    all_passed = all(c["status"] == "PASS" for c in checks.values())
    verification = {
        "verified_at_utc": datetime.now(timezone.utc).isoformat(),
        "overall_status": "PASS" if all_passed else "FAIL",
        "passed_count": sum(1 for c in checks.values() if c["status"] == "PASS"),
        "total_checks": len(checks),
        "checks": checks,
    }
    (output_dir / "verification_report.json").write_text(
        json.dumps(verification, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return verification


def main() -> int:
    parser = argparse.ArgumentParser(description="Independent report-to-table consistency auditor.")
    parser.add_argument("--output-dir", type=Path, default=Path("/app/output"), help="Output directory.")
    parser.add_argument("--work-dir", type=Path, default=Path("/app/work"), help="Work directory.")
    parser.add_argument("--case-json", type=Path, default=None, help="Optional path to /input/case.json.")
    parser.add_argument("--require-result-json", action="store_true", help="Fail if result.json is absent.")
    parser.add_argument("--regenerate-report", action="store_true", help="Reserved flag for report sync workflows.")
    parser.add_argument("--strict", action="store_true", help="Exit non-zero if any check fails.")
    args = parser.parse_args()

    result = verify_all(
        args.output_dir,
        args.work_dir,
        args.case_json,
        require_result_json=args.require_result_json,
        regenerate_report=args.regenerate_report,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.strict and result["overall_status"] != "PASS":
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
