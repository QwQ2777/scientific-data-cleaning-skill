# Scientific Data Cleaning Skill (`scientific-data-cleaning`)

An auditable, zero-dependency Python + Agent Skill package for cleaning,
standardizing, and machine-verifying scientific tables—especially **published
aggregate table transcriptions** with injected storage/encoding faults, data
dictionaries, per-metric unit/QC rules, and explicit cleaning workorders.

## Directory Layout

```text
.
├── SKILL.md                                     # Agent skill entrypoint & 6-phase execution playbook
├── SUBMISSION.md                                # Challenge submission statement (好任务 / 好作品 / 好效果)
├── README.md                                    # Quick-start & maintenance guide
├── references/
│   └── cleaning_taxonomy_and_rules.md           # Fault taxonomy, decision trees & downstream caveats
├── scripts/
│   ├── inspect_case.py                          # Phase 0/1: Raw snapshot, SHA-256 & byte/schema forensics
│   ├── pdf_table_helper.py                      # Source PDF text extraction & page rendering helper
│   ├── cleaning_engine.py                       # Phase 2/3: Declarative Decimal cleaning & audit engine
│   ├── verify_consistency.py                    # Phase 4: Independent 8-invariant consistency auditor
│   └── run_self_test.py                         # Offline synthetic & 8-edge-case regression suite
├── templates/
│   ├── rules_template.json                      # Reusable declarative cleaning rules schema
│   ├── data_dictionary_template.json            # Reusable scientific data dictionary template
│   └── result_contract_template.json            # Structured output_contract & provenance template
└── examples/
    └── synthetic_aggregate_case/                # Minimal synthetic walkthrough (ILLUSTRATIVE ONLY)
        ├── input_dirty_table.csv
        ├── data_dictionary.json
        ├── rules.json
        ├── example_command.md
        └── expected_output_preview.md
```

## Requirements & Installation

- **Runtime**: Python 3.8+ (tested on Python 3.12).
- **Mandatory external dependencies**: **None** — all core scripts use the
  Python standard library (`csv`, `json`, `decimal`, `hashlib`, `re`,
  `unicodedata`, `zipfile`, `xml.etree.ElementTree`).
- **Optional runtime tools**: `openpyxl` (faster XLSX inspection), `pdftotext`,
  `pdftoppm`, `pdfplumber`, `pypdf`, `fitz` (used automatically when present in
  the container for source PDF verification).
- **Skill installation**: Place this directory under your agent's skill root
  (e.g., `/skills/weekly-skill/`, `~/.gemini/config/skills/scientific-data-cleaning/`,
  or `~/.claude/skills/scientific-data-cleaning/`).

## Quick Verification (Synthetic Example)

```bash
python3 scripts/run_self_test.py
```

## Applicable Scope & Boundaries

- **Best suited for**: Published aggregate table transcriptions, multi-batch
  assay tables, CSV/TSV/JSON/JSONL/XLSX cleaning under explicit data
  dictionaries and QC rules.
- **Out of scope**: Statistical modeling / hypothesis testing, publication
  figure layout styling, database ops / RBAC, experimental design, manuscript
  writing, or unauthorized imputation of missing published values.
