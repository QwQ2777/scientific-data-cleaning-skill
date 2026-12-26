---
name: scientific-data-cleaning
description: >-
  Use this skill for scientific data cleaning, preprocessing, auditing, and
  quality reporting—especially for published aggregate table transcriptions
  with storage/encoding faults, data dictionaries, per-metric unit/QC rules,
  and explicit cleaning workorders. Enforces dictionary-first rule authoring,
  strict missingness semantics without blind imputation, primary-key exact and
  near-duplicate resolution, lossless Decimal unit/format conversion, source
  PDF cross-verification, and machine-verified report-to-table consistency.
---

# Scientific Data Cleaning & Auditable Preprocessing Skill

Produce **verifiable, reproducible, audit-grade** cleaned scientific tables,
rule manifests, change logs, exception inventories, and machine-verified data
quality reports.

> **Core design principle**: Never rely on ad-hoc scripts that silently coerce
> strings to `NaN`, overwrite raw files, guess units, impute published summary
> values, or hand-type report numbers that drift from the cleaned tables. Every
> transformation must be **rule-backed, cell-logged, reversible (or explicitly
> justified), and verified by code against the final saved files**.

---

## 1. Scope & Non-Negotiable Guardrails

### In Scope
1. **Byte, encoding, and storage-fault repair**: BOMs, GBK/GB18030/CP1252/UTF-16
   transcoding, UTF-8 mojibake (`Î¼`, `Â±`, `âˆ’`), NUL/control/zero-width chars,
   full-width digits/punctuation, ragged rows, preamble/footer noise, and
   attached footnote markers (`*`, `†`, `‡`, superscripts).
2. **Missingness & outlier/QC handling**: Strict semantic separation of
   `true_zero`, `not_detected`, `below_lod`, `below_loq`, `censored_lt/gt`,
   `missing_entry`, `not_applicable`, and dictionary-declared `invalid_sentinel`;
   physical bounds and aggregate-table cross-column invariant checks.
3. **Primary-key exact & near-duplicate resolution**: Composite-key alignment
   across tables, normalization-based near-duplicate detection (case, spacing,
   unit aliases), superset vs. conflict discrimination, and explicit keep/drop
   rationale.
4. **Reversible format & unit standardization**: Exact `Decimal` unit
   conversion with recorded formulas, ISO-8601 date/timezone normalization with
   ambiguity guards, scientific notation parsing, and precision preservation.
5. **Machine-verified data quality reporting & reproducible pipeline**:
   Declarative `rules.json`, cell-level `change_log.jsonl`, `exceptions.json`,
   `run_manifest.json`, downstream statistical/charting readiness notes, and
   automated report-to-table consistency verification.

### Out of Scope (Do Not Perform Unless Explicitly Ordered)
- Statistical modeling, regression, or hypothesis testing.
- Publication-grade figure beautification or manuscript writing.
- Database administration, migration, or access-control governance.
- Experimental design or synthetic data generation.

### Hard Scientific Integrity Rules
1. **Never modify `/input/`**: Treat all input files as immutable; copy raw
   snapshots with SHA-256 checksums into `/app/work/raw_snapshot/` first.
2. **Read actual files before writing code**: Inspect `/input/case.json`,
   `task.md`, `environment/resources.yaml`, data dictionaries, per-metric
   unit/QC rules, explicit cleaning workorders, and any source PDFs. Never
   assume content from file or domain labels, and never assume a runtime
   `quality-gold.md` file exists.
3. **Published aggregate table rule (NO blind imputation, NO population inference)**:
   Published aggregate tables are study/group summaries, **not** raw individual
   experimental observations. **NEVER** impute missing, censored, or invalid
   source values (no mean/median/mode/KNN/forward-fill), and **NEVER** infer
   population statistics across aggregate rows unless the cleaning workorder
   explicitly mandates a specific calculation.
4. **Never confuse `0` with missing/ND**: Preserve `0` as numeric zero; map
   `ND`, `<LOD`, `<LOQ`, `<0.05`, `-999` (only if declared as sentinel in the
   dictionary) to explicit missingness/qualifier fields.
5. **Zero silent coercion or modification**: Never call
   `pd.to_numeric(..., errors="coerce")` or regex-strip cells without logging
   every altered cell in `change_log.jsonl` with source row, column, raw value,
   rule ID, action, and new value.
6. **Zero hand-typed report counts**: Generate `quality_report.json` and
   `quality_report.md` directly from the final saved output files and pass
   `scripts/verify_consistency.py --strict` before finalizing.
7. **Honest partial deliverables & provenance**: Explicitly distinguish
   `missing_material`, `ambiguous_unresolvable`, and `execution_failure`. Never
   fabricate missing data, software state, or benchmark scores.

---

## 2. Runtime Paths & Bundled Toolkit

Always resolve `SKILL_DIR` dynamically first so commands work regardless of container mount path:

```bash
SKILL_DIR="$(python3 -c '
import pathlib
for root in [pathlib.Path("/skills"), pathlib.Path("/app"), pathlib.Path.home() / ".claude" / "skills", pathlib.Path(".")]:
    if root.exists():
        for p in root.rglob("cleaning_engine.py"):
            print(p.parent.parent.resolve()); raise SystemExit(0)
')"
echo "Resolved SKILL_DIR=${SKILL_DIR}"
```

All bundled scripts use **Python 3 standard library only** (zero mandatory
third-party packages; optional `yaml`/`openpyxl`/`matplotlib` support when installed):

| Script / Resource | Purpose |
|---|---|
| `scripts/inspect_case.py` | Inventories `/input/`, snapshots raw files + SHA-256, parses `case.json`/`output_contract`, diagnoses encoding/BOM/mojibake/control-char/delimiter/ragged-row/header faults across CSV/TSV/DATA/JSON/JSONL/XLSX/SQLite, and auto-synthesizes `/app/work/auto_rules.json` from dictionary hints + column forensics. |
| `scripts/pdf_table_helper.py` | Extracts page-indexed text/table snippets from source PDFs and renders pages to PNG when verifying corrupted or ambiguous published values. |
| `scripts/cleaning_engine.py` | Executes declarative `rules.json` (with forgiving schema alias normalization) on CSV/TSV/DATA/JSON/JSONL/XLSX/read-only SQLite inputs with `Decimal` arithmetic, semantic missingness, unit conversion, composite-key deduplication, QC invariants, cell-level audit logging, SQL schema readiness, 300-DPI diagnostic audit plot (`quality_audit_summary.png`), `reproduce_cleaning.py`, and `--case-json` contract-compliant `result.json`. |
| `scripts/verify_consistency.py` | Independently audits saved raw snapshots, cleaned tables, quarantine rows, `change_log.jsonl`, `unit_conversion_map.csv`, `exceptions.json`, `quality_report.*`, and `result.json` against 8 hard invariants. |
| `templates/rules_template.json` | Annotated schema template for authoring `/app/work/rules.json`. |
| `templates/data_dictionary_template.json` | Reusable data dictionary structure. |
| `templates/result_contract_template.json` | Reference structure for `/app/output/result.json`. |
| `references/cleaning_taxonomy_and_rules.md` | Detailed decision trees for encoding/mojibake, missingness, unit conversions, deduplication conflicts, QC invariants, and downstream readiness. |
| `examples/synthetic_aggregate_case/` | Minimal **synthetic** end-to-end example (illustrative only; never treat as formal test data). |

Standard execution directories:
- **Inputs (read-only)**: `/input/case.json`, `/input/task.md` (or working-dir
  `task.md`), `/input/*`, and `environment/resources.yaml`.
- **Working directory**: `/app/work/` (snapshots, `inspection_report.json`,
  `rules.json`, intermediate logs).
- **Final deliverables**: `/app/output/` (exact files required by the workorder
  and `output_contract`, plus `/app/output/result.json`).

---

## 3. Budget-Aware 6-Phase Execution Playbook

Execution budget is typically **64 model requests / 900 seconds**. Follow this
phased plan and save an honest checkpoint early (by Phase 3) so time/budget
pressure never leaves `/app/output/` empty.

### Phase 0 — Environment & Input Forensics (Target: Requests 1–4)
1. Locate `SKILL_DIR` and verify `/input/`, `/app/work/`, `/app/output/`, and
   `environment/resources.yaml`.
2. Run the forensic inspector:
   ```bash
   python3 "${SKILL_DIR}/scripts/inspect_case.py" \
     --input-dir /input \
     --work-dir /app/work \
     --case-json /input/case.json
   ```
3. Read `/app/work/inspection_report.json`, `/input/case.json` (especially
   `case_id` and `output_contract`), `task.md`, and every dictionary, unit/QC
   rule file, and cleaning workorder file discovered in `/input/`.
4. Record the exact required output filenames, schemas, and `output_contract`
   fields before doing any data transformation.

### Phase 1 — Deep Fault Diagnosis & Source Cross-Check (Target: Requests 5–12)
1. Review all anomalies flagged by `inspect_case.py`:
   - File encoding (`utf-8-sig`, `gb18030`, `cp1252`, `utf-16`), mojibake
     sequences, control/NUL/zero-width chars, full-width symbols, mixed line
     endings, preamble/footer lines, ragged rows.
   - Header mismatches vs. data dictionary aliases.
   - Distinct non-numeric tokens in numeric columns (distinguish `0`, `ND`,
     `<LOD`, `<x`, footnote-tagged numbers like `12.4*`, scientific notation,
     inline units, and dictionary sentinels like `-999`).
   - Distinct unit strings in metric/unit columns (check `μ` U+03BC vs `µ`
     U+00B5 vs `u` vs `Î¼` mojibake).
   - Candidate duplicate groups on true composite primary keys (from dictionary).
2. **If a source PDF or supplementary paper file is present in `/input/`**:
   ```bash
   python3 "${SKILL_DIR}/scripts/pdf_table_helper.py" \
     --input-dir /input \
     --work-dir /app/work/pdf_evidence \
     --search "<table_or_metric_keyword>"
   ```
   Verify corrupted cells, unit headers, and table footnotes against the actual
   PDF text/rendered pages. Never guess corrupted numbers when the source PDF
   resolves them—and never fabricate values if the PDF is illegible or silent.

### Phase 2 — Declarative Rule Authoring from `auto_rules.json` (Target: Requests 13–20)
1. Start from `/app/work/auto_rules.json` generated by `inspect_case.py` (which pre-populates encoding/delimiter repairs, header cleanup, dictionary hints, `sqlite_table`/`xlsx_sheet`, candidate `unit_column` pairings, and `imputation_policy: "forbid"`), and consult `templates/rules_template.json` + `references/cleaning_taxonomy_and_rules.md`.
2. Refine and save `/app/work/rules.json` encoding EVERY rule explicitly from the case's
   data dictionary, per-metric unit/QC rules, and cleaning workorder:
   - `input_files` / `encoding_repair` (encoding, strip BOM, repair mojibake,
     normalize Unicode/full-width, strip control/zero-width, skip preamble/footer).
   - `column_map` (raw header → canonical header) & `required_columns`.
   - `primary_key` (list of canonical columns) & `deduplication` policy
     (`normalize_case`, `collapse_whitespace`, `conflict_policy`, `tie_breakers`).
   - `columns.<col>` definitions: `dtype`, `measurement_level`, `missing_tokens`,
     `sentinel_values` (ONLY dictionary-declared), `extract_footnotes`,
     `extract_qualifiers`, `unit_column` / `inline_unit`, `target_unit`,
     `precision_digits`, `date_format_hint`, `imputation_policy: "forbid"`,
     `qc_rules` (`min_valid`, `max_valid`, `non_negative`, `integer_only`,
     `allowed_values`, `qc_action`).
   - `cross_column_invariants` (e.g., `min <= median <= max`, `sd >= 0`,
     `ci_low <= point <= ci_high`, `sum_to_100`).
   - `explicit_cell_repairs` (ONLY for deterministic, rule- or PDF-verified
     repairs with `source_evidence` citation!).
3. Double-check that every rule in `rules.json` traces directly to the
   dictionary, workorder, or source PDF—no arbitrary heuristics.

### Phase 3 — Deterministic Cleaning & Early Checkpoint (Target: Requests 21–32)
1. Run the cleaning engine (and any case-specific adapter script if the
   workorder requires multi-table joining, custom column ordering, or specific
   output formats):
   ```bash
   python3 "${SKILL_DIR}/scripts/cleaning_engine.py" \
     --input <raw_file_path> \
     --rules /app/work/rules.json \
     --out-dir /app/output \
     --work-dir /app/work \
     --case-json /input/case.json
   ```
   *(Supports `.csv`, `.tsv`, `.data`, `.json`, `.jsonl`, `.xlsx` (`--sheet-name`), and read-only `.db`/`.sqlite` (`--sqlite-table`). Passing `--case-json /input/case.json` automatically writes `/app/output/result.json` with all `output_contract` fields, `/app/output/rules_used.json`, `/app/output/reproduce_cleaning.py`, and 300-DPI `/app/output/quality_audit_summary.png` when `matplotlib` is present. For multi-file cases, run per table into `/app/work/cleaned_tables/<name>/` and assemble final deliverables into `/app/output/` strictly per the workorder, keeping a combined `change_log.jsonl`, `exceptions.json`, and `run_manifest.json`.)*
2. Immediately write a valid initial `/app/output/result.json` containing:
   - `case_id` (exact value from `/input/case.json`)
   - **Every** field specified in `case.json`'s `output_contract`
   - Honest `status` (`"completed"`, `"partial"`, or `"blocked"`)
   - `sources` (input files + SHA-256 + any PDF pages/tables consulted)
   - `rules_applied` (path + SHA-256 of `rules.json`)
   - `change_records` (summary + path to full `change_log.jsonl`)
   - `exceptions` & `uncertainty` (unresolvable conflicts, incompatible units,
     missing materials, ambiguous items requiring human review).
3. **Checkpoint rule**: Ensure valid, honest outputs exist in `/app/output/`
   before spending remaining turns on refinement.

### Phase 4 — Independent Consistency Verification & Remediation (Target: Requests 33–48)
1. Run the independent consistency auditor and report synchronizer:
   ```bash
   python3 "${SKILL_DIR}/scripts/verify_consistency.py" \
     --output-dir /app/output \
     --work-dir /app/work \
     --case-json /input/case.json \
     --regenerate-report \
     --strict
   ```
2. `verify_consistency.py` independently re-reads the saved files and enforces
   **8 hard invariants**:
   - **I1 Row accounting balance**: `raw_rows - dropped_dups - quarantined - removed_blank == cleaned_rows`.
   - **I2 Column missingness exact parity**: Report missing counts/rates match actual CSV values for every column.
   - **I3 Change-log completeness & accuracy**: Every diff between retained raw rows and cleaned rows is logged, and every logged `new_value` matches the saved cleaned table.
   - **I4 Zero unauthorized imputation**: No originally missing/ND/sentinel cell became numeric without explicit non-imputation repair provenance.
   - **I5 Primary key uniqueness (or explicit conflict logging)**: No unflagged duplicate keys remain.
   - **I6 Unit conversion reversibility**: Every converted value round-trips within precision tolerance.
   - **I7 Output contract & artifact existence**: `result.json` has `case_id`, all `output_contract` keys, and every referenced output path exists.
   - **I8 Markdown-to-JSON report parity**: `quality_report.md` is generated programmatically from the verified `quality_report.json` (zero manual drift).
3. If ANY check fails, inspect the exact diagnostic output, fix the rule or
   adapter script, re-run Phase 3 and Phase 4 until `verify_consistency.py`
   exits `0` with `"overall_status": "PASS"`.
4. If the workorder requests editable Office/diagram/chart outputs (`.xlsx`,
   `.docx`, `.pptx`, `.svg`), render real PDF/PNG previews using tools from
   `environment/resources.yaml` (`office-renderer`, `pdf-render-tool`,
   `matplotlib`) and inspect them before finalizing.

### Phase 5 — Final Provenance, Downstream Readiness & Handoff (Target: Requests 49–58)
1. Verify `quality_report.md` / `quality_report.json` includes:
   - Field-level issue inventory (missing counts/rates by semantic class, QC
     flags, duplicate groups, unit/format conversions, encoding repairs).
   - Downstream analysis readiness per field (measurement scale, censoring/LOD
     caveats, aggregate-table non-pooling warning, statistical assumption &
     chart-encoding guidance, database field types & key constraints).
2. Confirm `/input/` is completely unmodified, `/app/output/` contains all
   required deliverables + `result.json` + `verification_report.json`, and no
   temporary garbage or secrets were written into `/app/output/`.

---

## 4. Edge-Case & Failure-Handling Matrix

| Edge Case / Failure Mode | Required Detection & Handling |
|---|---|
| **Empty file / 0 data rows** | Do not crash. Emit valid header-only cleaned CSV (if schema known), `status: "partial"` or `"completed_empty_input"`, log `empty_input_table` in `exceptions.json`, verify accounting `0 == 0`. |
| **All-null column** | Preserve column in schema (unless workorder says drop), mark `missing_rate: 1.0`, `downstream_readiness: "unusable_all_missing"`, never invent values. |
| **Encoding corruption / mojibake / BOM** | Auto-detect BOM & encoding (`utf-8-sig`, `utf-8`, `utf-16`, `gb18030`, `cp1252`, `latin-1`); apply deterministic mojibake repair only when round-trip byte pattern matches valid UTF-8; log raw hex + repaired text. If undecodable bytes remain, emit `encoding_unrecoverable` exception and flag affected rows. |
| **Unknown or dimensionally incompatible unit** | Never guess conversion factors or molecular weights (e.g., `mg/L` ↔ `mmol/L` without MW). Keep raw value/unit intact or preserve separate raw field per workorder, flag `unit_incompatible_manual_review`, list in `uncertainty`. |
| **Ambiguous date format (`03/04/2024`)** | Check dictionary/workorder hint first, then scan column for values with day > 12. If genuinely ambiguous across the entire column, do NOT guess MDY vs DMY—preserve original string and flag `ambiguous_date_format`. |
| **Primary-key conflict (same key, different values)** | Never silently drop one row. Apply explicit workorder tie-breaker if present (and log dropped row + reason). If no tie-breaker resolves the conflict, apply `keep_all_flagged` or `quarantine_conflict` per workorder and log full field-level diff in `duplicate_audit.csv` and `exceptions.json`. |
| **Corrupted / ragged CSV rows** | Never silently truncate or shift columns. Capture raw line number and raw text, attempt deterministic quote/delimiter recovery only if unambiguous, otherwise route to `quarantine_rows.csv` with `ragged_row_parse_error` and log exact row count in accounting equation. |
| **Missing dictionary, workorder, or unreadable file** | Do not fabricate schema rules. Record `missing_material` or `permission_denied` / `file_corrupted` cleanly in `result.json` (`status: "partial"` or `"blocked"`), report exact missing paths, and complete whatever safe read-only diagnostics are possible. |
| **Outlier / QC bound violation in published table** | Distinguish obvious scale/encoding fault (verified via unit column or source PDF) from genuine extreme published observation. Default action is `flag_only` (preserve published figure + attach `qc_flags` + rationale); only nullify/quarantine/cap if explicitly instructed by the workorder. |

---

## 5. Additional Resources in This Skill

- Detailed domain taxonomy & conversion rules: [references/cleaning_taxonomy_and_rules.md](./references/cleaning_taxonomy_and_rules.md)
- Declarative rules template: [templates/rules_template.json](./templates/rules_template.json)
- Data dictionary template: [templates/data_dictionary_template.json](./templates/data_dictionary_template.json)
- Output contract template: [templates/result_contract_template.json](./templates/result_contract_template.json)
- Minimal synthetic walkthrough (example only): [examples/synthetic_aggregate_case/example_command.md](./examples/synthetic_aggregate_case/example_command.md)
