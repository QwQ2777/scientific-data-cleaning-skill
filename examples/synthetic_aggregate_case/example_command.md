# Minimal Invocation Example (SYNTHETIC EXAMPLE ONLY)

> **Important Notice**: Everything in `examples/synthetic_aggregate_case/` is a
> **synthetic minimal example** created solely to demonstrate the Skill's
> interface, CLI commands, and verifiable output format. It is **NOT** a formal
> benchmark case or pre-computed formal answer.

## Synthetic Input Summary

`input_dirty_table.csv` contains 12 raw data rows with intentional faults:
- Padded whitespace on header ` Mean_Conc `
- Full-width digits (`２５`), mojibake unit (`Î¼g/mL`), footnote marker (`12.5*`), Unicode minus (`−0.8`)
- Equivalent units (`12500 ng/mL` = `12.5 mg/L`; `12.5 μg/mL` = `12.5 mg/L`) and an incompatible molar unit (`mmol/L` without molecular weight)
- Semantic missingness (`0.0` true zero vs `ND` vs `<0.05` censored vs `<LOD` vs `-999` sentinel vs `NR`)
- Exact duplicate (`S01/Treated/B1`), normalized near-duplicate (`S01/Control/B1`), distinct batch (false duplicate `S01/Control/B2` — must stay!), conflicting primary key (`S04/ConflictArm/B1`), and a ragged CSV row (`S05/BrokenRow/B1`)

## Step-by-Step Invocation

From the Skill root directory (`SKILL_DIR`):

```bash
# 1. Forensic inspection & raw snapshot
python3 scripts/inspect_case.py \
  --input-dir examples/synthetic_aggregate_case \
  --work-dir /tmp/demo_work

# 2. Rule-driven deterministic cleaning
python3 scripts/cleaning_engine.py \
  --input examples/synthetic_aggregate_case/input_dirty_table.csv \
  --rules examples/synthetic_aggregate_case/rules.json \
  --out-dir /tmp/demo_output \
  --work-dir /tmp/demo_work

# 3. Independent consistency verification (8 hard invariants)
python3 scripts/verify_consistency.py \
  --output-dir /tmp/demo_output \
  --work-dir /tmp/demo_work \
  --strict
```

## Full Automated Self-Test (Synthetic Example + 8 Adversarial Edge Cases)

```bash
python3 scripts/run_self_test.py
```

See [expected_output_preview.md](./expected_output_preview.md) for an
illustrative output snapshot generated from this synthetic sample.
