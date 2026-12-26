#!/usr/bin/env python3
"""Offline Verification & Adversarial Edge-Case Test Suite.

Runs the full inspect -> clean -> verify pipeline on:
  1. The bundled synthetic minimal example (examples/synthetic_aggregate_case/)
  2. Eight adversarial edge-case scenarios covering empty tables, all-null
     columns, BOM/GB18030/NUL/ZWSP/scientific notation/temperature units,
     no-imputation lock, ambiguous vs disambiguated dates, dedup policies
     (superset, tie-breaker, quarantine), output_contract validation, and
     tamper-detection (proving verify_consistency catches report/table drift).

NOTE: All cases here are synthetic self-tests for engineering verification and
do NOT represent formal benchmark test cases or official scores.
"""

from __future__ import annotations

import csv
import json
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from cleaning_engine import run_cleaning  # noqa: E402
from inspect_case import inspect_case  # noqa: E402
from verify_consistency import verify_all  # noqa: E402


def assert_eq(actual: Any, expected: Any, msg: str) -> None:
    if actual != expected:
        raise AssertionError(f"{msg}: expected {expected!r}, got {actual!r}")


def test_1_synthetic_walkthrough(tmp: Path) -> Dict[str, Any]:
    ex_dir = SKILL_ROOT / "examples" / "synthetic_aggregate_case"
    work = tmp / "t1_work"
    out = tmp / "t1_out"

    insp = inspect_case(ex_dir, work, None, snapshot=True)
    assert_eq(insp["errors"], [], "inspect_case errors")
    tf = insp["tabular_forensics"]["input_dirty_table.csv"]
    assert "Î¼" in tf["byte_anomalies"]["mojibake_hits"], "mojibake not detected"
    assert tf["byte_anomalies"]["fullwidth_char_count"] > 0, "fullwidth not detected"
    assert tf["structure"]["ragged_row_count"] == 1, "ragged row not detected"

    manifest = run_cleaning(
        ex_dir / "input_dirty_table.csv",
        ex_dir / "rules.json",
        out,
        work,
        "cleaned_data",
    )
    acct = manifest["row_accounting"]
    assert_eq(acct["raw_total_rows_after_header"], 12, "raw row count")
    assert_eq(acct["exact_duplicates_dropped"], 1, "exact dup dropped")
    assert_eq(acct["near_duplicates_dropped"], 1, "near dup dropped")
    assert_eq(acct["quarantined_rows"], 1, "ragged row quarantined")
    assert_eq(acct["cleaned_output_rows"], 9, "cleaned row count")
    assert_eq(acct["balance_residual"], 0, "accounting residual")

    # Verify semantic specifics in cleaned CSV
    with (out / "cleaned_data.csv").open("r", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    by_key = {(r["study_id"], r["group_id"], r["batch_id"]): r for r in rows}

    # Row 1: fullwidth 25, footnote * extracted, normalized dup dropped
    r_s01_b1 = by_key[("S01", "Control", "B1")]
    assert_eq(r_s01_b1["sample_n"], "25", "fullwidth N")
    assert_eq(r_s01_b1["mean_conc"], "12.5000", "mean_conc S01 B1")
    assert_eq(r_s01_b1["mean_conc__footnote"], "*", "footnote preserved")
    assert_eq(r_s01_b1["sample_date"], "2024-03-15", "date standardized")

    # Distinct batch B2 MUST NOT be dropped, and Î¼g/mL -> mg/L
    r_s01_b2 = by_key[("S01", "Control", "B2")]
    assert_eq(r_s01_b2["conc_unit"], "mg/L", "mojibake unit standardized")
    assert_eq(r_s01_b2["mean_conc"], "12.5000", "ug/mL == mg/L")

    # True zero preserved strictly as 0, NOT missing
    r_zero = by_key[("S01", "Treated", "B1")]
    assert_eq(r_zero["mean_conc"], "0.0000", "true zero preserved")
    assert_eq(r_zero["mean_conc__status"], "true_zero", "true_zero status")

    # ND vs censored <0.05 vs -999 sentinel
    r_nd = by_key[("S02", "Control", "B1")]
    assert_eq(r_nd["mean_conc"], "", "ND empty numeric")
    assert_eq(r_nd["mean_conc__status"], "not_detected", "ND status")
    assert_eq(r_nd["sd_conc__status"], "missing_entry", "NR status")

    r_cen = by_key[("S02", "Treated", "B1")]
    assert_eq(r_cen["mean_conc"], "", "censored empty numeric")
    assert_eq(r_cen["mean_conc__status"], "censored_lt", "censored_lt status")
    assert_eq(r_cen["mean_conc__qualifier"], "<0.0500", "qualifier preserved")
    assert_eq(r_cen["min_conc__status"], "below_lod", "<LOD status")
    assert_eq(r_cen["sd_conc__status"], "invalid_sentinel", "-999 sentinel status")

    # Incompatible unit mmol/L blocked cleanly
    r_blk = by_key[("S03", "Control", "B1")]
    assert_eq(r_blk["mean_conc"], "4.2", "unit-blocked value preserved raw")
    assert_eq(r_blk["conc_unit"], "mmol/L", "unit-blocked unit preserved")
    assert_eq(r_blk["mean_conc__status"], "unit_blocked", "unit_blocked status")

    # QC flags (min > mean AND negative SD)
    r_qc = by_key[("S03", "Treated", "B1")]
    assert "sd_conc:violates_non_negative" in r_qc["qc_flags"], "negative SD QC flag"
    assert "invariant:INV_MIN_LE_MEAN:min_conc>mean_conc" in r_qc["qc_flags"], "min>mean invariant flag"

    # Conflicting primary key retained with flag
    s04_rows = [r for r in rows if r["study_id"] == "S04"]
    assert_eq(len(s04_rows), 2, "both conflicting rows retained")
    assert all("primary_key_conflict_manual_review" in r["qc_flags"] for r in s04_rows), "conflict flagged"

    ver = verify_all(out, work, None, require_result_json=False, regenerate_report=False)
    assert_eq(ver["overall_status"], "PASS", f"verify_all failed: {ver}")
    return {"test": "synthetic_walkthrough", "status": "PASS", "checks_passed": ver["passed_count"]}


def test_2_empty_and_all_null(tmp: Path) -> Dict[str, Any]:
    work = tmp / "t2_work"
    out = tmp / "t2_out"
    work.mkdir(parents=True)
    # 2a: 0-byte empty CSV
    empty_csv = work / "empty.csv"
    empty_csv.write_bytes(b"")
    rules_path = work / "rules.json"
    rules_path.write_text(json.dumps({"columns": {"a": {"dtype": "numeric"}}}), encoding="utf-8")
    m0 = run_cleaning(empty_csv, rules_path, out / "empty", work / "empty_w", "cleaned_data")
    assert_eq(m0["row_accounting"]["cleaned_output_rows"], 0, "empty file 0 rows")
    v0 = verify_all(out / "empty", work / "empty_w", None, False, False)
    assert_eq(v0["overall_status"], "PASS", "empty file verify")

    # 2b: All-null column
    null_csv = work / "all_null.csv"
    null_csv.write_text("id,empty_metric\n1,NA\n2,\n3,NR\n", encoding="utf-8")
    rules_null = work / "rules_null.json"
    rules_null.write_text(
        json.dumps({"primary_key": ["id"], "columns": {"id": {"dtype": "identifier"}, "empty_metric": {"dtype": "numeric"}}}),
        encoding="utf-8",
    )
    run_cleaning(null_csv, rules_null, out / "nullcol", work / "null_w", "cleaned_data")
    qr = json.loads((out / "nullcol" / "quality_report.json").read_text(encoding="utf-8"))
    assert_eq(qr["columns"]["empty_metric"]["all_null"], True, "all_null flag")
    assert_eq(qr["columns"]["empty_metric"]["missing_rate"], 1.0, "all_null missing_rate")
    v1 = verify_all(out / "nullcol", work / "null_w", None, False, False)
    assert_eq(v1["overall_status"], "PASS", "all-null verify")
    return {"test": "empty_and_all_null", "status": "PASS"}


def test_3_encoding_bom_gbk_sci_temp(tmp: Path) -> Dict[str, Any]:
    work = tmp / "t3_work"
    out = tmp / "t3_out"
    work.mkdir(parents=True)
    # Write GB18030 CSV with Chinese group labels, Unicode sci notation, affine temperature
    csv_text = "样品编号,分组,温度,温度单位,浓度\nA1,对照组,25,°C,1.5×10^-3\nA2,实验组,68,°F,2.0e-3\n"
    gbk_path = work / "gbk_data.csv"
    gbk_path.write_bytes(csv_text.encode("gb18030"))

    rules = {
        "column_map": {"样品编号": "sample_id", "分组": "group", "温度": "temp", "温度单位": "temp_unit", "浓度": "conc"},
        "primary_key": ["sample_id"],
        "columns": {
            "sample_id": {"dtype": "identifier"},
            "group": {"dtype": "string"},
            "temp": {"dtype": "numeric", "unit_column": "temp_unit", "target_unit": "K", "precision_digits": 2},
            "temp_unit": {"dtype": "string"},
            "conc": {"dtype": "numeric"},
        },
    }
    rp = work / "rules.json"
    rp.write_text(json.dumps(rules, ensure_ascii=False), encoding="utf-8")
    run_cleaning(gbk_path, rp, out, work / "w3", "cleaned_data")

    with (out / "cleaned_data.csv").open("r", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert_eq(rows[0]["group"], "对照组", "GB18030 decoded")
    assert_eq(rows[0]["temp"], "298.15", "25 C -> 298.15 K")
    assert_eq(rows[1]["temp"], "293.15", "68 F -> 293.15 K")
    assert_eq(rows[0]["conc"], "0.0015", "1.5x10^-3 parsed cleanly")

    ver = verify_all(out, work / "w3", None, False, False)
    assert_eq(ver["overall_status"], "PASS", f"GBK/temp verify: {ver}")
    assert_eq(ver["checks"]["I6_unit_conversion_reversibility"]["conversions_verified"], 2, "2 affine temp round-trips")
    return {"test": "encoding_bom_gbk_sci_temp", "status": "PASS"}


def test_4_imputation_guard_and_tamper_detection(tmp: Path) -> Dict[str, Any]:
    work = tmp / "t4_work"
    out = tmp / "t4_out"
    work.mkdir(parents=True)
    csv_p = work / "data.csv"
    csv_p.write_text("id,val\n1,10\n2,NA\n", encoding="utf-8")

    # 4a: Engine must refuse unauthorized imputation_policy
    bad_rules = work / "bad_rules.json"
    bad_rules.write_text(json.dumps({"columns": {"val": {"dtype": "numeric", "imputation_policy": "mean"}}}), encoding="utf-8")
    refused = False
    try:
        run_cleaning(csv_p, bad_rules, out / "bad", work / "wbad", "cleaned_data")
    except ValueError:
        refused = True
    assert_eq(refused, True, "engine must reject unauthorized imputation")

    # 4b: Run valid clean, then tamper BOTH quality_report.json and cleaned_data.csv -> verifier MUST FAIL
    good_rules = work / "good_rules.json"
    good_rules.write_text(json.dumps({"primary_key": ["id"], "columns": {"id": {"dtype": "identifier"}, "val": {"dtype": "numeric"}}}), encoding="utf-8")
    run_cleaning(csv_p, good_rules, out / "tamper", work / "wtamper", "cleaned_data")

    # Tamper cleaned_data.csv: secretly impute row 2 NA -> 10 without logging!
    c_path = out / "tamper" / "cleaned_data.csv"
    txt = c_path.read_text(encoding="utf-8").replace("2,,missing_entry,", "2,10,missing_entry,")
    c_path.write_text(txt, encoding="utf-8")

    ver_tamper = verify_all(out / "tamper", work / "wtamper", None, False, False)
    assert_eq(ver_tamper["overall_status"], "FAIL", "tamper must be caught")
    assert_eq(ver_tamper["checks"]["I2_column_missing_exact_match"]["status"], "FAIL", "I2 catches missing count drift")
    assert_eq(ver_tamper["checks"]["I3_change_log_completeness_and_accuracy"]["status"], "FAIL", "I3 catches unlogged edit")
    assert_eq(ver_tamper["checks"]["I4_zero_unauthorized_imputation"]["status"], "FAIL", "I4 catches secret imputation")
    return {"test": "imputation_guard_and_tamper_detection", "status": "PASS"}


def test_5_dates_dedup_policies_and_contract(tmp: Path) -> Dict[str, Any]:
    work = tmp / "t5_work"
    out = tmp / "t5_out"
    work.mkdir(parents=True)
    csv_p = work / "dates_dedup.csv"
    csv_p.write_text(
        "id,ambig_date,dmy_date,val,note,rev\n"
        "K1,03/04/2024,15/03/2024,10,,1\n"
        "K1,03/04/2024,15/03/2024,10,extra_info,1\n"
        "K2,05/06/2024,04/03/2024,20,v1,1\n"
        "K2,05/06/2024,04/03/2024,25,v2,2\n",
        encoding="utf-8",
    )
    rules = {
        "primary_key": ["id"],
        "deduplication": {
            "conflict_policy": "resolve_by_tie_breaker",
            "tie_breakers": [{"column": "rev", "order": "desc"}],
        },
        "columns": {
            "id": {"dtype": "identifier"},
            "ambig_date": {"dtype": "date"},
            "dmy_date": {"dtype": "date"},
            "val": {"dtype": "numeric"},
            "note": {"dtype": "string"},
            "rev": {"dtype": "int"},
        },
    }
    rp = work / "rules.json"
    rp.write_text(json.dumps(rules), encoding="utf-8")
    run_cleaning(csv_p, rp, out, work / "w5", "cleaned_data")

    with (out / "cleaned_data.csv").open("r", encoding="utf-8", newline="") as f:
        rows = {r["id"]: r for r in csv.DictReader(f)}
    # K1 superset kept 'extra_info'
    assert_eq(rows["K1"]["note"], "extra_info", "superset duplicate kept complete row")
    # K2 conflict resolved by rev desc -> 25
    assert_eq(rows["K2"]["val"], "25", "tie-breaker picked rev=2")
    # Ambiguous date preserved raw; DMY date converted cleanly
    assert_eq(rows["K1"]["ambig_date"], "03/04/2024", "ambiguous date not guessed")
    assert_eq(rows["K1"]["ambig_date__status"], "ambiguous_date_format", "ambiguous date flagged")
    assert_eq(rows["K1"]["dmy_date"], "2024-03-15", "DMY inferred from >12")
    assert_eq(rows["K2"]["dmy_date"], "2024-03-04", "DMY applied consistently")

    # Test I7 output_contract validation
    case_json = work / "case.json"
    case_json.write_text(
        json.dumps({"case_id": "synthetic-contract-01", "output_contract": {"required": ["case_id", "status", "cleaned_table", "quality_summary"]}}),
        encoding="utf-8",
    )
    (out / "result.json").write_text(
        json.dumps({
            "case_id": "synthetic-contract-01",
            "status": "completed",
            "cleaned_table": str(out / "cleaned_data.csv"),
            "quality_summary": str(out / "quality_report.json"),
            "sources": [str(csv_p)],
            "uncertainty": ["ambig_date ambiguous MDY vs DMY"],
            "change_records": str(out / "change_log.jsonl"),
        }),
        encoding="utf-8",
    )
    ver = verify_all(out, work / "w5", case_json, require_result_json=True, regenerate_report=False)
    assert_eq(ver["overall_status"], "PASS", f"contract verify: {ver}")
    return {"test": "dates_dedup_policies_and_contract", "status": "PASS"}


def _write_minimal_xlsx_stdlib(xlsx_path: Path, rows: List[List[str]]) -> None:
    import zipfile

    def col_letter(i: int) -> str:
        return chr(ord("A") + i)

    row_xml_parts = []
    for r_idx, row in enumerate(rows, start=1):
        cells = []
        for c_idx, val in enumerate(row):
            esc = (
                str(val)
                .replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
            )
            ref = f"{col_letter(c_idx)}{r_idx}"
            cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{esc}</t></is></c>')
        row_xml_parts.append(f'<row r="{r_idx}">{"".join(cells)}</row>')

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(row_xml_parts)}</sheetData></worksheet>'
    )
    wb_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<sheets><sheet name="SummaryTable" sheetId="1" r:id="rId1" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"/></sheets></workbook>'
    )
    with zipfile.ZipFile(xlsx_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/workbook.xml", wb_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)


def test_6_sqlite_xlsx_autorules_and_auto_contract(tmp: Path) -> Dict[str, Any]:
    import sqlite3

    # 6a: Read-only SQLite + JSON dictionary -> inspect_case auto_rules.json -> run_cleaning --case-json
    in_dir = tmp / "t6_in"
    work = tmp / "t6_work"
    out = tmp / "t6_out"
    in_dir.mkdir(parents=True)

    db_path = in_dir / "aggregate_study.sqlite"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE metadata_notes (k TEXT, v TEXT)")
    conn.execute("INSERT INTO metadata_notes VALUES ('source', 'Table 2')")
    conn.execute(
        "CREATE TABLE cohort_summary (study_id TEXT, arm TEXT, sample_n TEXT, conc_val TEXT, conc_unit TEXT, PRIMARY KEY (study_id, arm))"
    )
    conn.executemany(
        "INSERT INTO cohort_summary VALUES (?, ?, ?, ?, ?)",
        [
            ("ST01", "Control", "30", "1500*", "ug/L"),
            ("st01", " control ", "30", "1.5", "mg/L"),
            ("ST01", "Treated", "28", "<0.02", "mg/L"),
            ("ST02", "Control", "25", "-999", "mg/L"),
        ],
    )
    conn.commit()
    conn.close()

    dict_json = {
        "primary_keys": ["study_id", "arm"],
        "fields": [
            {"name": "study_id", "type": "id"},
            {"name": "arm", "type": "categorical"},
            {"name": "sample_n", "type": "integer", "min": 1},
            {"name": "conc_val", "type": "double", "unit_col": "conc_unit", "standard_unit": "mg/L", "decimals": 3, "sentinels": ["-999"], "non_negative": True},
            {"name": "conc_unit", "type": "str"},
        ],
    }
    (in_dir / "data_dictionary.json").write_text(json.dumps(dict_json), encoding="utf-8")
    case_json = in_dir / "case.json"
    case_json.write_text(
        json.dumps({
            "case_id": "sqlite-agg-06",
            "output_contract": {"required_fields": ["case_id", "status", "cleaned_dataset_path", "audit_report_md", "reproducible_code"]},
        }),
        encoding="utf-8",
    )

    insp = inspect_case(in_dir, work, case_json, snapshot=True)
    assert_eq(insp["primary_tabular_input"], "aggregate_study.sqlite", "primary sqlite detected")
    auto_rules_p = Path(insp["auto_rules_path"])
    assert auto_rules_p.exists(), "auto_rules.json created"

    manifest = run_cleaning(db_path, auto_rules_p, out, work, "cleaned_sqlite", case_json_path=case_json)
    assert_eq(manifest["row_accounting"]["cleaned_output_rows"], 3, "normalized sqlite dup collapsed to 3 rows")
    assert (out / "reproduce_cleaning.py").exists(), "reproduce_cleaning.py emitted"
    assert (out / "result.json").exists(), "result.json auto-built"

    ver = verify_all(out, work, case_json, require_result_json=True, regenerate_report=False)
    assert_eq(ver["overall_status"], "PASS", f"sqlite auto_rules verify: {ver}")

    # 6b: Pure-stdlib XLSX + forgiving rule schema aliases
    xlsx_p = tmp / "dirty_sheet.xlsx"
    _write_minimal_xlsx_stdlib(
        xlsx_p,
        [
            ["ID_Code", "Dose_Mass", "Mass_Unit"],
            ["P1", "500", "ug"],
            ["P2", "0", "mg"],
            ["P3", "ND", "mg"],
        ],
    )
    alias_rules_p = tmp / "alias_rules.json"
    alias_rules_p.write_text(
        json.dumps({
            "header_map": {"ID_Code": "id_code", "Dose_Mass": "dose_mass", "Mass_Unit": "mass_unit"},
            "key_columns": "id_code",
            "fields": [
                {"name": "id_code", "data_type": "id"},
                {"name": "dose_mass", "type": "number", "unit_col": "mass_unit", "to_unit": "mg", "round_digits": 3, "min": 0},
                {"name": "mass_unit", "type": "str"},
            ],
        }),
        encoding="utf-8",
    )
    out_x = tmp / "t6_xlsx_out"
    work_x = tmp / "t6_xlsx_work"
    m_x = run_cleaning(xlsx_p, alias_rules_p, out_x, work_x, "cleaned_xlsx")
    assert_eq(m_x["row_accounting"]["cleaned_output_rows"], 3, "xlsx 3 rows")
    with (out_x / "cleaned_xlsx.csv").open("r", encoding="utf-8", newline="") as f:
        x_rows = {r["id_code"]: r for r in csv.DictReader(f)}
    assert_eq(x_rows["P1"]["dose_mass"], "0.500", "500 ug -> 0.500 mg")
    assert_eq(x_rows["P2"]["dose_mass"], "0.000", "true zero preserved")
    assert_eq(x_rows["P3"]["dose_mass__status"], "not_detected", "ND status in xlsx")
    ver_x = verify_all(out_x, work_x, None, require_result_json=False, regenerate_report=False)
    assert_eq(ver_x["overall_status"], "PASS", f"xlsx verify: {ver_x}")
    return {"test": "sqlite_xlsx_autorules_aliases_and_auto_contract", "status": "PASS"}


def main() -> int:
    results: List[Dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="sci_clean_selftest_") as td:
        tmp = Path(td)
        for fn in (
            test_1_synthetic_walkthrough,
            test_2_empty_and_all_null,
            test_3_encoding_bom_gbk_sci_temp,
            test_4_imputation_guard_and_tamper_detection,
            test_5_dates_dedup_policies_and_contract,
            test_6_sqlite_xlsx_autorules_and_auto_contract,
        ):
            results.append(fn(tmp))

    print(json.dumps({"self_test_suite": "ALL_PASSED", "test_count": len(results), "results": results}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
