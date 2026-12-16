# Scientific Data Cleaning Taxonomy, Decision Trees & Guardrails

This reference supplements `SKILL.md` with exact decision criteria for the five
core scientific cleaning domains and published aggregate table transcriptions.

---

## 1. Byte, Encoding & Storage Fault Playbook

Published table transcriptions frequently acquire storage or copy-paste faults
that silently break naive CSV readers:

| Fault Class | Detection Signature | Lossless Deterministic Repair | Audit Requirement |
|---|---|---|---|
| **UTF-8 / UTF-16 BOM** | Leading `\xef\xbb\xbf`, `\xff\xfe`, `\xfe\xff` | Decode with `utf-8-sig` / `utf-16`; strip `\ufeff` from first header | Log raw encoding & stripped BOM |
| **Non-UTF-8 encoding** | `UnicodeDecodeError` under UTF-8; decodes cleanly as `gb18030` or `cp1252` | Transcode to UTF-8 without modifying `/input/` | Log detected `encoding_used` in `run_manifest.json` |
| **UTF-8-as-Latin1/CP1252 mojibake** | `Î¼` (`μ`), `Âµ` (`µ`), `Â±` (`±`), `Â°` (`°`), `âˆ’` (`−`), `â‰¤` (`≤`), `â‰¥` (`≥`), `Ã—` (`×`) | Replace verified exact mojibake sequences before numeric/unit parsing | Log every cell change (`fault_category: encoding_or_text_fault`, `reversible: true`) |
| **Invisible / control bytes** | `\x00`, ASCII `< 0x20` (except `\t\r\n`), `\u200b-\u200d`, mid-string `\ufeff` | Strip invisible bytes; replace `\u00a0`/`\u202f` NBSP with ASCII space | Log affected cells |
| **Full-width ASCII** | `０-９`, `．`, `－`, `，`, `％`, `／`, `\u3000` | Map `U+FF01..U+FF5E` to ASCII `-0xFEE0`; `\u3000` to space | Log affected cells |
| **Unicode minus & scientific notation** | `−` (`U+2212`), `–` (`U+2013`), `1.2×10⁻³`, `1.2 x 10^-3` | Convert to ASCII `-` and canonical `Decimal` | Log original & parsed string |
| **Attached footnote markers** | `12.4*`, `5.6†`, `0.03‡`, `8.1¹` | Separate marker into `<col>__footnote` before numeric parsing | Preserve footnote symbol; never drop silently |
| **Ragged rows / broken quotes** | Column count != header count | Do NOT truncate or shift columns. Route to `quarantine_rows.csv` unless workorder specifies exact repair | Count quarantined rows in accounting equation |
| **Unrecoverable lossy bytes** | `\ufffd` (`U+FFFD`) present in raw file | Do NOT guess missing character unless verified in source PDF; flag `encoding_unrecoverable` | List in `exceptions.json` and `uncertainty` |

---

## 2. Missingness Taxonomy & No-Imputation Policy

### Semantic Missingness Categories (Never Collapse Into One Bucket)
1. **`true_zero` (`0`, `0.0`, `0.00`)**: Valid measured numeric zero. **Must stay numeric `0`**.
2. **`not_detected` (`ND`, `N.D.`, `n.d.`, `not detected`)**: Analyte below instrument detection; distinct from `0` and from `missing_entry`.
3. **`below_lod` (`<LOD`, `BDL`, `<DL`) / `below_loq` (`<LOQ`, `BLQ`)**: Left-censored at detection/quantification threshold.
4. **`censored_lt` / `censored_gt` (`<0.05`, `<=0.01`, `>100`, `≥50`)**: Inequality-censored observation. Separate operator + bound into `<col>__qualifier` and keep numeric column empty (unless workorder explicitly instructs storing bound).
5. **`missing_entry` (`""`, `NA`, `N/A`, `NR`, `Not Reported`, `—`, `-`, `.`, `?`)**: Unreported / empty cell.
6. **`not_applicable` (`Not Applicable`)**: Structurally inapplicable for that row/cohort.
7. **`invalid_sentinel` (`-999`, `-9999`, `99999`)**: Out-of-band numeric code **ONLY when explicitly declared in the case data dictionary** for that field. Never assume `-99` or `999` is a sentinel without dictionary evidence!
8. **`unparseable`**: Corrupted token that does not match any missingness or numeric grammar. Keep numeric cell empty, set status `unparseable`, and log an error exception.

### Revision 2 Rule for Published Aggregate Tables
- Published aggregate tables represent group/study summaries, **not** raw individual samples.
- **Imputation is forbidden by default** (`imputation_policy: "forbid"`). Do not fill missing means, SDs, counts, or medians with column averages, medians, or regression predictions.
- **Population inference is forbidden by default**: Do not pool aggregate rows to compute overall population means/SDs or run parametric z-score outlier deletion across heterogeneous studies unless the cleaning workorder explicitly mandates it.

---

## 3. Lossless Unit & Date Conversion Decision Tree

### Unit Conversions
1. **Normalize micro/symbol variants first**: `μ` (`U+03BC`), `µ` (`U+00B5`), `u`, `mc`/`mcg`, and repaired `Î¼` are equivalent micro prefixes.
2. **Use `Decimal` arithmetic**: Never convert units with raw IEEE-754 float multiplication followed by unrounded string formatting.
3. **Check dimensional compatibility**:
   - Same physical dimension (e.g., `mg/L` ↔ `μg/mL` ↔ `ng/mL` ↔ `mg/dL`, `°C` ↔ `K` ↔ `°F`, `h` ↔ `min` ↔ `s`, `%` ↔ `fraction` ↔ `ppm`) → convert deterministically and log in `unit_conversion_map.csv` with exact forward and inverse formulas.
   - Cross-dimension conversion (e.g., mass concentration `mg/L` ↔ molar concentration `mmol/L`):
     - If the data dictionary / workorder supplies the exact molecular weight (MW), encode the exact factor in `custom_unit_conversions` with citation.
     - If MW is **not** supplied → **BLOCK conversion**, preserve raw value/unit, set `<col>__status = unit_blocked`, and log `unit_conversion_blocked` in `exceptions.json` and `uncertainty`.
4. **Verify round-trip reversibility**: Every converted row must invert back to `original_value` within declared rounding tolerance (`verify_consistency.py` Invariant I6).

### Date / Time Standardization
1. Convert unambiguous formats (`YYYY-MM-DD`, `YYYY/MM/DD`, `DD-Mon-YYYY`, ISO-8601 with timezone) to ISO-8601 (`YYYY-MM-DD` or `YYYY-MM-DDTHH:MM:SS±HH:MM`).
2. For `A/B/YYYY` slash dates:
   - Use explicit `date_format_hint` from dictionary/workorder if given.
   - Else inspect the entire column: if `A > 12` ever occurs (and `B <= 12` always), infer `DMY`; if `B > 12` ever occurs (and `A <= 12` always), infer `MDY`.
   - If ALL values have `A <= 12` and `B <= 12` and no hint is provided → **do NOT guess**; preserve raw string and flag `ambiguous_date_format`.

---

## 4. Primary-Key Deduplication & Conflict Resolution

1. **Identify true composite primary key** from the data dictionary / workorder (e.g., `(study_id, cohort_arm, metric, timepoint)`). Never collapse distinct batches, arms, or timepoints just because their measured values look similar!
2. **Canonicalize keys for matching only** (Unicode NFC, trim, collapse whitespace, casefold per dictionary) while preserving raw values in audit logs.
3. **Classify every multi-row key group**:
   - `exact_duplicate`: Identical raw fields → keep earliest, drop rest, log in `duplicate_audit.csv`.
   - `normalized_duplicate`: Identical after lossless encoding/format/unit cleaning → keep earliest, drop rest, log raw differences.
   - `superset_duplicate`: Zero conflicting non-empty fields; one row has strictly more populated fields → keep most complete row, log exact diff.
   - `conflicting_duplicate`: Same primary key, differing non-empty cleaned values:
     - If the workorder specifies an explicit tie-breaker (e.g., authoritative source table, latest erratum/revision date) and it uniquely selects a winner → resolve, log full conflict in `duplicate_audit.csv` AND `exceptions.json`.
     - Otherwise → **NEVER silently drop conflicting data**. Retain all rows with `primary_key_conflict_manual_review` flag (default `keep_all_flagged`) or quarantine the conflicting group (`quarantine_conflict` if ordered), and surface full diff in `exceptions.json` and `uncertainty`.

---

## 5. Per-Metric QC Bounds & Aggregate Cross-Column Invariants

For published aggregate tables, evaluate deterministic domain & mathematical
invariants before any distributional flag:

1. **Single-column physical/logical bounds**:
   - Counts `n`: integer, `n >= 0` (or `>= 1` for reported group summaries).
   - Dispersions (`SD`, `SE`, `IQR`, `variance`, `CV`): `>= 0`.
   - Proportions / percentages: `[0, 1]` for fractions, `[0, 100]` for percentages (unless relative change %).
   - Physical scales: e.g., `pH ∈ [0, 14]`, Kelvin `T >= 0`, concentrations `>= 0`, `p-value ∈ [0, 1]`, correlation `r ∈ [-1, 1]`.
2. **Cross-column aggregate invariants**:
   - `min <= median <= max`, `min <= mean <= max`
   - `q1 <= median <= q3`
   - `ci_low <= point_estimate <= ci_high`
   - Component percentages sum to `100% ± rounding_tolerance`
   - Diagnostic check: `SE ≈ SD / sqrt(n)` (flag discrepancy as `info`/`warning` — NEVER overwrite published figures without source PDF verification!)
3. **Action policy**: Default to `flag_only` (preserve published figure + explicit QC flag + rationale). Use `null_and_flag`, `quarantine_row`, or `cap` **only** when explicitly instructed by the workorder.

---

## 6. Downstream Statistical, Charting & Database Readiness

Cleaning does not run hypothesis tests or publish styled plots, but **must**
record metadata that downstream analysts and tools depend on:

- **Database schema readiness**: Canonical `snake_case` headers, explicit data types (`identifier`, `string`, `int`, `numeric`, `date`), primary-key uniqueness status, nullable flags, and paired `<col>__status` / `<col>__qualifier` / unit columns.
- **Statistical assumption readiness**:
  - Flag left/right-censored (`<LOD`, `<LOQ`, `<x`) metrics so downstream users choose Tobit/censored/non-parametric methods rather than naive zero substitution.
  - Flag published aggregate tables so downstream users choose meta-analytic / summary-level methods rather than individual-level i.i.d. tests.
  - Flag all-null or unit-blocked fields as excluded/requiring resolution before statistical testing.
- **Chart selection readiness**:
  - Aggregate point + dispersion summaries (`mean ± SD`, `median [IQR]`, `estimate [CI]`) map to dot/interval or forest-style encodings (NOT individual-point histograms/boxplots fabricated from summary rows).
  - Flagged QC outliers and censored points should use distinct visual encodings/annotations if plotted.
