# 作品提交说明：科研数据清洗与处理 Skill（`scientific-data-cleaning`）

## 一、好任务：解决什么真实问题，为什么值得做

科研数据在进入下游统计分析、汇总复现或入库之前，普遍面临“看似简单、极易静默出错、难以独立复核”的工程瓶颈。尤其是在**已发表论文汇总表转录（published aggregate table transcriptions）**场景下，原始表格往往同时叠加了多层隐蔽故障：

1. **存储与编码故障**：UTF-8 BOM 黏连首列列名、GB18030/CP1252 非 UTF-8 编码、UTF-8 误解码产生的 Mojibake 乱码（如 `Î¼g/mL`、`Â±`、`âˆ’`）、不可见控制字符/零宽字符/全角数字、附着在数值末尾的脚注符号（`12.5*`、`5.6†`）以及列数错位的破损行（ragged rows）。
2. **缺失语义混同与盲目插补风险**：真实测量零值 `0`、未检出 `ND`、低于检出限 `<LOD`/`<0.05`、录入缺失 `NA`/`NR` 以及字典声明的哨兵值（如 `-999`）语义完全不同；且汇总表并非个体原始观测，对其做均值填补或跨行总体统计推断会直接制造虚假科研结论。
3. **近似重复与主键冲突**：同一样品/队列记录因大小写、空格、日期格式或单位写法（如 `12500 ng/mL` 与 `12.5 mg/L`）不同而成为近似重复；同时不同批次的相似记录属于“伪重复”不可误删，同主键不同数值的冲突记录更不能静默丢弃。
4. **单位与格式无损转换难题**：混用单位（`mg/L`、`μg/mL`、`ng/mL`、`°C`/`K`/`°F`）在浮点运算中易产生精度漂移；跨量纲单位（如缺少分子量时的 `mg/L` ↔ `mmol/L`）与歧义日期（`03/04/2024`）一旦被静默猜测，就会引入不可逆错误。
5. **报告与结果表数字脱节**：基础 Agent 常见失效模式是先用临时脚本（如 `pd.to_numeric(..., errors="coerce")`）静默把非法字符串变成 `NaN`，再靠自然语言手写数据质量报告，导致修改脚本后报告统计数字、变更清单与最终 CSV 表格对不上，且缺乏单元格级溯源与复跑依据。

将“字典先行 → 声明式规则外置 → 确定性精确计算 → 单元格级全链路审计 → 独立程序化一致性自检”封装为可复用 Skill，能把科研数据清洗从“一次性脆性脚本”升级为**可核对、可回溯、可复跑**的标准科研基础设施。

---

## 二、好作品：方案设计、关键流程、输入输出与适用边界

### 1. 整体架构与文件清单（纯 UTF-8 文本，零第三方硬依赖）

本 Skill 入口为 [SKILL.md](./SKILL.md)，配套 5 个纯 Python 3 标准库脚本、3 份可复用模板、1 份领域规则参考文档和 1 组脱敏合成最小示例（全部为 UTF-8 文本，无二进制文件、无软链接、无凭证信息）：

- **`SKILL.md`**：面向评测容器与 Agent 执行预算（64 请求 / 900s）设计的 6 阶段操作手册，内置科研完整性红线（只读输入快照、严禁盲目插补与总体统计推断、严禁依赖不存在的 `quality-gold.md`、支持源 PDF 核查、尽早落盘诚实交付物）。
- **`scripts/inspect_case.py`（Phase 0–1 取证勘察器与 `auto_rules.json` 合成器）**：遍历 `/input/`，生成不可变原始快照并记录 SHA-256，解析 `case.json` 与 `output_contract`，自动诊断 CSV/TSV/DATA/JSON/JSONL/XLSX 及只读 SQLite（`?mode=ro`）的 BOM、编码、Mojibake、NUL/控制/零宽/全角字符、分隔符、前置说明行、破损行、表头异常及可疑缺失/删失/脚注/内联单位模式（XLSX 与 SQLite 均内置纯标准库解析），并融合数据字典自动生成 `/app/work/auto_rules.json`（默认锁死 `imputation_policy: "forbid"`）。
- **`scripts/pdf_table_helper.py`（原论文 PDF 核查助手）**：自动探测容器内可用工具（`pdftotext`/`pdftoppm`/`pdfplumber`/`pypdf`/`fitz`），按页提取保留列对齐的文本片段并支持渲染目标页面 PNG，用于核对原始论文表格中的损坏单元格与脚注，避免凭空猜测。
- **`scripts/cleaning_engine.py`（Phase 2–3 声明式确定性清洗引擎）**：
  - 读取由 Agent 根据数据字典、逐指标单位/QC 规则与清洗工单编写的 `rules.json`。
  - 默认锁死 `imputation_policy: "forbid"`，拒绝未获工单明确授权的插补操作。
  - 使用 `decimal.Decimal` 执行内置 12 类物理量纲与仿射温标（`°C`/`K`/`°F`）精确换算，输出正反向公式映射表 `unit_conversion_map.csv`；遇到跨量纲无换算参数时自动阻断并标记 `unit_blocked`。
  - 区分 `true_zero`、`not_detected`、`below_lod`、`below_loq`、`censored_lt/gt`、`missing_entry`、`not_applicable`、`invalid_sentinel` 与 `unparseable`，通过 `<col>__status` / `<col>__qualifier` / `<col>__footnote` 无损保留语义。
  - 基于真实复合主键区分完全重复（`exact_duplicate`）、规范化近似重复（`normalized_duplicate`）、超集重复（`superset_duplicate`）与主键冲突（`conflicting_duplicate`），默认冲突策略 `keep_all_flagged` 绝不静默删行。
  - 执行单列物理界限与汇总表跨列不变量校验（`min <= mean <= max`、`sd >= 0`、百分比之和、`SE ≈ SD/√n` 诊断），默认 `flag_only` 保留已发表数值并附详细 QC 标记。
  - 同步生成单元格级 `change_log.jsonl` / `change_log.csv`、`duplicate_audit.csv`、`quarantine_rows.csv`、`exceptions.json`、`rules_used.json`、独立复跑脚本 `reproduce_cleaning.py`、300 DPI 质量审计诊断图 `quality_audit_summary.png`（当环境具备 `matplotlib` 时自动输出）、`run_manifest.json`、行谱系 `row_lineage.json`、契约对齐的 `result.json`（`--case-json`）以及含**数据库入库 DDL 约束建议与下游统计/图表选择就绪性提示**的程序化质量报告 `quality_report.{json,md}`。
- **`scripts/verify_consistency.py`（Phase 4 独立一致性审计器）**：脱离内存状态，直接重读磁盘上最终保存的产出文件，强制校验 **8 条硬不变量**：
  - **I1 行账平恒等式**：`raw_rows - blank_rows - dropped_dups - quarantined_rows == cleaned_rows`（残差必须为 `0`）。
  - **I2 逐列缺失数/缺失率完全一致**：核对 CSV 实际空值数与质量报告逐列数字 100% 吻合。
  - **I3 变更日志完备性与链式正确性**：验证保留行中每一个 `raw != cleaned` 单元格都有连续、首尾闭合的变更记录，实现零静默改动。
  - **I4 零未授权插补校验**：按字段类型核查不存在任何将原始缺失/`ND` 静默填补为有效数值的行为。
  - **I5 主键唯一性或显式冲突标记**：确保清洗表中不存在未记录在 `exceptions.json` 且未打标的重复主键。
  - **I6 单位换算数学可逆回环校验**：将每个已换算值从目标单位反向换算回原单位，核验误差在声明精度容差内。
  - **I7 输出契约与产物存在性校验**：核对 `result.json` 包含 `case_id`、`output_contract` 全部必需字段、完整溯源字段，且所有引用路径均真实存在。
  - **I8 Markdown 报告与 JSON 数字同步校验**：杜绝手工改写报告造成的数字漂移。
- **`templates/` 与 `references/`**：提供 `rules_template.json`、`data_dictionary_template.json`、`result_contract_template.json` 及详细规则决策树，方便他人复用和二次扩展。
- **`examples/synthetic_aggregate_case/` 与 `scripts/run_self_test.py`**：提供清晰标明为**脱敏合成示例**的最小端到端样例及离线边缘场景回归套件。

### 2. 调用方式（核心 3 步）

```bash
# 1. 输入取证与原始快照
python3 "${SKILL_DIR}/scripts/inspect_case.py" --input-dir /input --work-dir /app/work --case-json /input/case.json

# 2. 按数据字典/工单编写 /app/work/rules.json 后执行确定性清洗
python3 "${SKILL_DIR}/scripts/cleaning_engine.py" --input /input/<raw_file> --rules /app/work/rules.json --out-dir /app/output --work-dir /app/work

# 3. 独立一致性审计与契约核验（全量 8 项通过后退出码为 0）
python3 "${SKILL_DIR}/scripts/verify_consistency.py" --output-dir /app/output --work-dir /app/work --case-json /input/case.json --require-result-json --strict
```

### 3. 适用条件与不适用边界

- **适用场景**：已发表论文汇总表转录清洗、仪器导出宽表/多批次实验记录清洗、带明确数据字典与单位/QC 工单的 CSV/TSV/JSON/JSONL/XLSX 表格处理与审计报告生成。
- **不适用范围**：统计建模与假设检验、出版级图表美化与排版、数据库运维与权限治理、实验方案设计、论文撰写与投稿；以及缺失关键领域先验（如未知分子量跨量纲换算、全列歧义日期）时的自动化猜测——此类情形本 Skill 将显式阻断并输出人工复核清单。

---

## 三、好效果：相对基础 Agent 的预期增益与离线自检实测

> **诚实声明**：正式 3 个测试案例与白板对比由平台评测环境在提交后统一运行；以下验证数据仅来自本提交包自带的**脱敏合成测试集（`scripts/run_self_test.py`）**，用于验证工具链正确性、稳定性与异常处置能力，**不代表平台正式评测分数**。

### 1. 相对基础 Agent 的核心机制对比

| 维度 | 基础 Agent 常见做法 | 加载本 Skill 后的确定性机制 |
|---|---|---|
| 编码与存储故障 | 直接 `read_csv`，遇 BOM/GBK/Mojibake/破损行易报错或列名失配 | `inspect_case.py` 一次勘察全部字节/结构故障，无损修复并记录原始快照 SHA-256 |
| 缺失值与插补 | `errors="coerce"` 静默转 `NaN` 或用列均值填补，混淆 `0`/`ND`/`<LOD` | 严格分类 9 种状态、默认锁死禁止插补、`Decimal` 无损解析脚注与删失不等式 |
| 去重与冲突 | 仅 `drop_duplicates()` 删除整行完全相同记录，或按主键盲目 `keep='first'` | 复合主键规范化对齐，精确区分完全/近似/超集/冲突重复，保留不同批次且冲突零静默丢弃 |
| 单位与精度 | 浮点直接乘除产生精度噪声，遇不明单位易胡乱换算 | `Decimal` 精确换算 + 正反向公式映射表 + 跨量纲阻断 + 数学可逆回环校验 |
| 报告一致性 | 手写 Markdown 摘要，数字常与最终清洗表脱节 | 报告由结果直接生成，并经 `verify_consistency.py` 8 项硬不变量独立复核 |

### 2. 离线合成与对抗性边界测试实测结果（Python 3.12.16）

执行 `python3 scripts/run_self_test.py` 全部 **6 大测试组**一次性通过（`ALL_PASSED`）：

1. **综合合成汇总表端到端验证（`synthetic_walkthrough`）**：12 行含 Mojibake 单位、全角数字、脚注、Unicode 负号、真值 `0`、`ND`、`<0.05`、`-999` 哨兵、跨量纲 `mmol/L`、负 SD、最小>均值、精确/近似/冲突重复、不同批次伪重复及破损行的脏表，清洗后输出 9 行、去重 2 行、隔离 1 行（残差 `0`），记录 30 条单元格级变更与 5 条异常，**8/8 一致性不变量全部 PASS**。
2. **空文件与全空列稳定性（`empty_and_all_null`）**：0 字节空表与全缺失列零崩溃，准确输出 `empty_input_table` 与 `all_null: true`（`missing_rate: 1.0`）。
3. **非 UTF-8 编码与仿射温标可逆性（`encoding_bom_gbk_sci_temp`）**：GB18030 中文表头、Unicode 科学计数法（`1.5×10^-3`）及 `25 °C -> 298.15 K`、`68 °F -> 293.15 K` 转换 100% 精确并通过反向回环校验。
4. **禁插补红线与篡改检测（`imputation_guard_and_tamper_detection`）**：引擎成功拒绝未授权的 `imputation_policy: "mean"`；人为向清洗 CSV 偷偷写入 1 个未登记插补值后，`verify_consistency.py` 同时触发 `I2`、`I3`、`I4` 三重告警并精准拦截（`FAIL`）。
5. **歧义日期保护、去重策略与契约校验（`dates_dedup_policies_and_contract`）**：全列歧义日期 `03/04/2024` 拒绝猜测并标记 `ambiguous_date_format`；含 `15/03/2024` 的列自动推断 DMY 并转 ISO-8601；验证超集去重、规则裁决去重及 `result.json` vs `case.json` `output_contract` 校验全通过。
6. **只读 SQLite / 纯标准库 XLSX、`auto_rules.json` 字典融合、规则别名容错与自动契约交付（`sqlite_xlsx_autorules_aliases_and_auto_contract`）**：覆盖只读 `.sqlite` 数据库与字典联合自动合成 `auto_rules.json`、`--case-json` 自动构建完整 `result.json` + `reproduce_cleaning.py` + SQL DDL 就绪性输出，以及无第三方依赖的 `.xlsx` 解析与字段别名归一化，8/8 不变量全通过。
