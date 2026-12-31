# Final Project 2：基于工业 Coding Agent 工具集的 `mini-swe-agent` 复刻

本项目在固定 20 道 `SWE-bench/SWE-bench_Verified`（`test` split，`revision: 78f471bf655a3137b2e8a75af1501690ec009ec3`）题目上，锁定同一模型（DeepSeek API `deepseek-flash`，推理等级 `high`）与离线容器执行边界（`--network none`、`--platform linux/amd64`），对比基线 **`mini-swe-agent`** 与工业版 **`Codex CLI` 封装入口**，并完成官方评测、Langfuse 轨迹导出、防作弊审计与失败根因诊断。

---

## 1. 环境准备

- **操作系统与容器运行时**：macOS Apple Silicon (`aarch64`) + Docker Desktop
  - 在 Docker Desktop 设置中开启 **Apple Virtualization framework**、**Rosetta for x86_64/amd64 emulation** 与 **VirtioFS**。
  - 确保 `eval20.json` 对应的 20 个 `swebench/sweb.eval.x86_64.*:latest` 官方镜像已预拉至本地。
- **Python 环境**：Conda 环境 `hci`（Python 3.11），已安装 `mini-swe-agent`、`swebench`、`datasets`、`langfuse` 等依赖。
- **Codex CLI 配置隔离（`CODEX_HOME`）**：
  - 为避免与桌面端 `~/.codex/config.toml` 冲突或隐式覆盖，本项目使用独立目录 `~/.codex-p2`（可通过 `--codex-home` 参数覆盖）。
  - 在 `~/.codex-p2/config.toml` 中配置 DeepSeek API（`wire_api = "responses"`，模型 `deepseek-flash`），并通过环境变量注入 API Key（**勿将密钥提交至仓库**）。

---

## 2. 目录结构与核心交付物

```text
final/
├── README.md                                                     # 本说明文档
├── configs/
│   └── swebench_offline.yaml                                     # mini-swe-agent 物理断网配置 (--network none)
├── scripts/
│   ├── run_codex_swebench.py                                     # Codex CLI 批处理封装入口（兼容 mini-extra 接口）
│   └── export_langfuse.py                                        # Langfuse 离线导出与 --upload 上传脚本
├── runs/
│   ├── mini_preflight/ & codex_preflight/                        # 单题预检记录
│   ├── mini_eval20_unrestricted_audit/                           # 未断网反作弊审计反例证据
│   ├── mini_eval20/                                              # 基线正式离线跑批 (20 preds + 20 traj)
│   └── codex_eval20/                                             # 工业版正式离线跑批 (20 preds + 20 traj + jsonl)
├── logs/run_evaluation/                                          # 官方评测逐题 report.json / test_output.txt / patch.diff
├── langfuse_exports/
│   ├── mini_deepseek_eval20_offline.json                         # 基线 20 条 Langfuse traces
│   └── codex_deepseek_eval20_offline.json                        # 工业版 20 条 Langfuse traces
├── deepseek__deepseek-flash.mini_deepseek_eval20_offline.json    # 基线官方评测总报告 (10/20)
├── codex-cli__deepseek-flash.codex_deepseek_eval20_offline.json  # 工业版官方评测总报告 (13/20)
├── report/
│   ├── final_report.md                                           # 完整中文实验分析报告（含四步根因诊断 & UX 评估）
│   └── anti_cheating.md                                          # 防作弊说明与审计证据
├── eval20.json / selected_ids.txt / selected_filter.txt          # 固定 20 题清单与过滤正则
└── Coding_Agent_Final_Projects_2026-v4.pdf                       # 课程作业说明文档
```

---

## 3. 完整复现命令

以下假设已激活 `conda activate hci` 且位于仓库根目录：

### 3.1 运行基线 `mini-swe-agent`（离线模式）

```bash
mini-extra swebench \
  --subset verified \
  --split test \
  --filter "$(cat selected_filter.txt)" \
  --model deepseek/deepseek-flash \
  --config configs/swebench_offline.yaml \
  --output runs/mini_eval20
```

### 3.2 运行工业版 `Codex CLI`（离线模式）

```bash
python scripts/run_codex_swebench.py \
  --subset verified \
  --split test \
  --filter "$(cat selected_filter.txt)" \
  --model deepseek-flash \
  --codex-home ~/.codex-p2 \
  --timeout 600 \
  --output runs/codex_eval20
```

- 支持断点续跑（默认跳过 `preds.json` 中已存在的 `instance_id`）；如需重跑可加 `--redo-existing`。
- 所有仓库读/改/测均通过 `docker exec` 在 `--network none` 的 `x86_64` 容器内执行，退出或超时后自动通过 `git diff` 提取补丁。

### 3.3 官方评测（`swebench.harness.run_evaluation`）

```bash
# 评测基线
python -m swebench.harness.run_evaluation \
  --dataset_name SWE-bench/SWE-bench_Verified \
  --split test \
  --predictions_path runs/mini_eval20/preds.json \
  --run_id mini_deepseek_eval20_offline \
  --max_workers 1

# 评测工业版
python -m swebench.harness.run_evaluation \
  --dataset_name SWE-bench/SWE-bench_Verified \
  --split test \
  --predictions_path runs/codex_eval20/preds.json \
  --run_id codex_deepseek_eval20_offline \
  --max_workers 1
```

### 3.4 导出 Langfuse 轨迹

```bash
# 离线导出 40 条 trace 至 langfuse_exports/
python scripts/export_langfuse.py --out-dir langfuse_exports

# 如已配置 LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY / LANGFUSE_BASE_URL，可同步上传：
python scripts/export_langfuse.py --out-dir langfuse_exports --upload
```

---

## 4. 实验核心结果摘要

| 系统 | Resolved | F2P | P2P | 非空补丁 | Ambiguous Failures | Langfuse Traces |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `mini-swe-agent` | **10 / 20 (50.0%)** | 16/45 (35.6%) | 4172/4177 (99.9%) | 20/20 | 4 | 20 |
| `Codex CLI` | **13 / 20 (65.0%)** | 19/45 (42.2%) | 4175/4177 (100.0%) | 20/20 | 3 | 20 |

完整分析、四步根因诊断（`pylint-dev__pylint-4551`、`psf__requests-2931` 及补充 `sympy__sympy-18199`）与 Nielsen UX 启发式评估见 [`report/final_report.md`](report/final_report.md)；防作弊审计证据见 [`report/anti_cheating.md`](report/anti_cheating.md)。
