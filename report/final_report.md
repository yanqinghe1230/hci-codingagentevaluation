# Final Project 2：基于工业 Coding Agent 工具集的 `mini-swe-agent` 复刻与对比评测报告

## 1. 项目概述与系统架构

### 1.1 任务与对照设计

本实验在固定的 20 道 `SWE-bench_Verified` 题目上，锁定同一模型（官方 DeepSeek API `deepseek-flash`，推理等级 `high`）与离线容器执行环境（`--network none`、`--platform linux/amd64`），对比两套 Coding Agent 系统：

1. **基线系统（Baseline）**：`mini-swe-agent`（`runs/mini_eval20/`），极简 `bash`-only Agent 循环，通过 LiteLLM 调用 `deepseek/deepseek-flash`。
2. **工业版系统（Industry）**：`Codex CLI`（`runs/codex_eval20/`），通过封装脚本 `scripts/run_codex_swebench.py` 提供与 `mini-extra swebench` 兼容的 `--subset / --split / --filter / --output` 批处理入口，并生成 `preds.json` 与 `mini-swe-agent-compatible` 格式的 `<instance_id>.traj.json`。

两套系统共享同一输入（`eval20.json` 中的 `problem_statement` 与 `base_commit` 对应官方 `x86_64` Docker 镜像）、同一补丁产物协议（`preds.json`），以及同一官方评分器（`swebench.harness.run_evaluation`）。

### 1.2 架构对比与执行边界设计

```text
+-------------------------------------------------------------------+
|                      宿主机 (macOS Apple Silicon)                  |
|                                                                   |
|  [mini-swe-agent]                 [run_codex_swebench.py]         |
|  LiteLLM -> DeepSeek API          codex exec --json               |
|  (deepseek/deepseek-flash)        (CODEX_HOME=~/.codex-p2)        |
|           |                                   |                   |
|           v docker run/exec                   v docker exec       |
+-----------|-----------------------------------|-------------------+
|           v                                   v                   |
|  +-------------------------------------------------------------+  |
|  |  隔离执行容器 (linux/amd64, Rosetta, --network none)          |  |
|  |  工作区: /testbed (conda env: testbed)                       |  |
|  |  所有代码读取、编辑、测试运行均在此离线容器内完成              |  |
|  |  最终补丁通过 git -C /testbed diff 提取                       |  |
|  +-------------------------------------------------------------+  |
+-------------------------------------------------------------------+
```

**关键设计点：“宿主机调 API + 离线容器执行”**

- **`mini-swe-agent` 隔离方式**：通过 `configs/swebench_offline.yaml` 在 `environment.run_args` 中强制注入 `["--rm", "--network", "none", "--platform", "linux/amd64"]`。
- **`Codex CLI` 封装隔离方式**（见 `scripts/run_codex_swebench.py`）：
  - 在宿主机以 `docker run -d --rm --network none --platform linux/amd64 --name codex-sb-<8hex> -w /testbed <image> sleep 2h` 启动物理断网容器；
  - 在宿主机调用 `codex exec --skip-git-repo-check --dangerously-bypass-approvals-and-sandbox --json -m deepseek-flash <prompt>` 完成模型推理与事件流收集；
  - 在 Prompt 中严格限定所有仓库读写与测试命令均通过 `docker exec <container_name> bash -lc '...'` 在断网容器内执行；
  - 执行完毕（含超时分支）后，统一调用 `docker exec <container_name> git -C /testbed diff` 提取补丁并停止容器，确保即使 `codex exec` 触及 600s 超时也能回收已产生的非空工作树补丁。

**复用与兼容性说明**：`Codex CLI` 封装层复用了 `mini-swe-agent` 的题集筛选语义（`--subset` / `--split` / `--filter` 正则）、`preds.json` schema（`instance_id`、`model_name_or_path`、`model_patch`）、`.traj.json` 轨迹格式（`trajectory_format`、`info`、`messages`）以及同一 `swebench.harness.run_evaluation` 与 `scripts/export_langfuse.py` 导出管线。

---

## 2. 实验设计与指标汇总

### 2.1 核心汇总指标

| 指标 | `mini-swe-agent`（基线） | `Codex CLI`（工业版） | 差值（Codex − Mini） |
| :--- | :---: | :---: | :---: |
| **Resolved 比率** | `10 / 20` (**50.0%**) | `13 / 20` (**65.0%**) | **+15.0% (+3 题)** |
| **Unresolved 题数** | `10` | `7` | −3 |
| **非空补丁比率 (`has_patch`)** | `20 / 20` (100.0%) | `20 / 20` (100.0%) | 0 |
| **补丁成功应用 (`patch_applied`)** | `20 / 20` (100.0%) | `20 / 20` (100.0%) | 0 |
| **FAIL_TO_PASS (F2P) 通过率** | `16 / 45` (**35.6%**) | `19 / 45` (**42.2%**) | **+6.6% (+3 项)** |
| **PASS_TO_PASS (P2P) 通过率** | `4172 / 4177` (**99.9%**) | `4175 / 4177` (**100.0%**) | **+0.1% (+3 项)** |
| **Ambiguous failures** | `4`（3× `no_tests_collected`, 1× `missing_module`） | `3`（2× `no_tests_collected`, 1× `missing_module`） | −1 |
| **Empty patches / Errors / Infra failures** | `0 / 0 / 0` | `0 / 0 / 0` | 0 |
| **Unstopped containers（评测残留）** | `1`（`sweb.eval.django__django-16145.mini_deepseek_eval20_offline`） | `0` | −1 |
| **Langfuse 离线导出 trace 数** | `20`（`2,870,367` bytes） | `20`（`2,625,603` bytes） | 齐备（共 40 条） |

> 数据来源：`deepseek__deepseek-flash.mini_deepseek_eval20_offline.json`、`codex-cli__deepseek-flash.codex_deepseek_eval20_offline.json` 及 `logs/run_evaluation/` 下逐题 `report.json`。

### 2.2 执行状态分类（区分 Agent 失败与环境/超时事件）

- **`mini-swe-agent`**：20/20 题均为 `exit_status: Submitted`。其中 10 题 `Resolved`；10 题 `Unresolved`（含 4 题官方标记 `ambiguous_failure`：`pylint-dev__pylint-4551`、`pytest-dev__pytest-10356`、`pytest-dev__pytest-5787` 为 `no_tests_collected`，`pylint-dev__pylint-8898` 为 `missing_module`）。
- **`Codex CLI`**：16/20 题正常 `Submitted`；**4/20 题触及 600s 超时（`exit_status: Timeout`）**，但均在容器停止前成功提取了非空补丁：
  - `matplotlib__matplotlib-26208`（602.37s，`in_tok=4,134,062`, `out_tok=27,905`, `turns=1`，**已通过**）
  - `scikit-learn__scikit-learn-25102`（602.40s，终止于 `turn.completed` 前，日志 `in_tok=0`，**已通过**）
  - `sympy__sympy-13878`（602.36s，终止于 `turn.completed` 前，日志 `in_tok=0`，**已通过**）
  - `pylint-dev__pylint-4551`（602.24s，终止于 `turn.completed` 前，日志 `in_tok=0`，**未通过**）

> **统计口径核正**：上述 3 题在 `turn.completed` 事件发出前被 `proc.kill()` 终止，因此 JSONL 事件流中无 `usage` 字段（记录为 `0`）。在计算 Codex 平均 Token 时必须将这 3 题标注为 `N/A`，仅对有效的 **`n=17`** 题求平均，避免拉低均值。

### 2.3 自定义效率与行为指标

| 自定义指标 | 计算口径与数据来源 | `mini-swe-agent` | `Codex CLI` |
| :--- | :--- | :---: | :---: |
| **平均补丁体积（字符数）** | `mean(len(preds[id]["model_patch"]))` | `3,557.3` | **`2,259.1`**（更精简，−36.5%） |
| **平均消息轨迹长度** | `mean(len(traj["messages"]))` | `92.7` | **`75.5`**（−18.6%） |
| **API 调用 / 费用（Mini 侧）** | `sum/mean(model_stats.api_calls, instance_cost)` | 总 `820` 次（均 `41.00`）；LiteLLM 计费合计 `1.3187`（均 `0.0659`） | N/A（Codex 事件流按 `turn` 聚合，非逐次 HTTP 计数） |
| **单题耗时（Codex 侧）** | `model_stats.elapsed_sec` | N/A（`.traj.json` 未记录 wall time） | 均 **`347.17s`**，中位 **`343.49s`**（`n=20`） |
| **Token 消耗与缓存命中率（Codex 侧）** | 仅统计含 `turn.completed` 的有效样本（`n=17`） | N/A（LiteLLM 仅保留 cost） | 总 `in=35,839,476`（均 **`2,108,204.5`**），缓存命中 **`98.7%`**（`35,358,080`）；总 `out=371,191`（均 **`21,834.8`**），其中推理 token 占 **`64.3%`**（`238,667`） |


### 2.4 20 题逐题对照总表

| # | `instance_id` | Mini 结果 | Mini F2P / P2P | Mini Calls / Cost / Patch | Codex 结果 | Codex F2P / P2P | Codex Time / In Tok / Patch | 分类 |
| :-: | :--- | :-: | :---: | :---: | :-: | :---: | :---: | :---: |
| 1 | `astropy__astropy-13579` | PASS | 1/1 · 40/40 | 32 / 0.0584 / 2709 | PASS | 1/1 · 40/40 | 195.8s / 1,146,924 / 1051 | Both pass |
| 2 | `astropy__astropy-14508` | PASS | 1/1 · 174/174 | 17 / 0.0259 / 913 | PASS | 1/1 · 174/174 | 196.7s / 1,181,304 / 555 | Both pass |
| 3 | `django__django-15103` | PASS | 2/2 · 17/17 | 11 / 0.0075 / 2174 | PASS | 2/2 · 17/17 | 176.9s / 948,753 / 3781 | Both pass |
| 4 | `django__django-16145` | PASS | 1/1 · 174/174 | 23 / 0.0205 / 772 | PASS | 1/1 · 174/174 | 132.1s / 902,237 / 1283 | Both pass |
| 5 | `matplotlib__matplotlib-26113` | PASS | 1/1 · 812/812 | 34 / 0.0543 / 1722 | PASS | 1/1 · 812/812 | 305.8s / 1,612,476 / 2044 | Both pass |
| 6 | `matplotlib__matplotlib-26208` | PASS | 2/2 · 813/813 | 42 / 0.0546 / 907 | PASS\* | 2/2 · 813/813 | 602.4s / 4,134,062 / 1737 | Both pass |
| 7 | `mwaskom__seaborn-3187` | FAIL | 0/2 · 248/248 | 68 / 0.1351 / 1123 | PASS | 2/2 · 248/248 | 343.5s / 2,385,336 / 1200 | **Codex only** |
| 8 | `pallets__flask-5014` | PASS | 1/1 · 59/59 | 8 / 0.0038 / 435 | PASS | 1/1 · 59/59 | 128.1s / 517,604 / 435 | Both pass |
| 9 | `psf__requests-2931` | FAIL | 1/1 · 81/84 | 10 / 0.0070 / 417 | FAIL | 1/1 · 82/84 | 220.0s / 1,459,735 / 791 | **Both fail** |
| 10 | `pydata__xarray-2905` | PASS | 1/1 · 364/364 | 16 / 0.0128 / 561 | PASS | 1/1 · 364/364 | 412.6s / 2,512,187 / 565 | Both pass |
| 11 | `pydata__xarray-6992` | FAIL | 0/12 · 945/945 | 23 / 0.0242 / 951 | FAIL | 0/12 · 945/945 | 323.7s / 2,070,555 / 475 | Both fail |
| 12 | `pylint-dev__pylint-4551` | FAIL | 0/10 · 0/0 | 86 / 0.1299 / 8911 | FAIL\* | 0/10 · 0/0 | 602.2s / **N/A** / 3646 | **Both fail** |
| 13 | `pylint-dev__pylint-8898` | FAIL | 0/1 · 18/18 | 49 / 0.0886 / 4685 | FAIL | 0/1 · 18/18 | 423.0s / 3,121,857 / 2865 | Both fail |
| 14 | `pytest-dev__pytest-10356` | FAIL | 0/1 · 79/79 | 50 / 0.0763 / 2624 | FAIL | 0/1 · 79/79 | 178.9s / 1,175,497 / 951 | Both fail |
| 15 | `pytest-dev__pytest-5787` | FAIL | 2/2 · 121/123 | 44 / 0.0682 / 9835 | PASS | 2/2 · 123/123 | 395.4s / 2,772,986 / 8143 | **Codex only** |
| 16 | `scikit-learn__scikit-learn-25102` | PASS | 2/2 · 59/59 | 67 / 0.1528 / 18438 | PASS\* | 2/2 · 59/59 | 602.4s / **N/A** / 3700 | Both pass |
| 17 | `sphinx-doc__sphinx-7440` | PASS | 1/1 · 12/12 | 68 / 0.1064 / 3082 | PASS | 1/1 · 12/12 | 426.7s / 3,349,983 / 2146 | Both pass |
| 18 | `sphinx-doc__sphinx-7590` | FAIL | 0/1 · 24/24 | 48 / 0.0853 / 3935 | FAIL | 0/1 · 24/24 | 495.1s / 5,311,659 / 3025 | Both fail |
| 19 | `sympy__sympy-13878` | FAIL | 0/1 · 19/19 | 106 / 0.1859 / 6442 | PASS\* | 1/1 · 19/19 | 602.4s / **N/A** / 5448 | **Codex only** |
| 20 | `sympy__sympy-18199` | FAIL | 0/1 · 113/113 | 18 / 0.0212 / 511 | FAIL | 0/1 · 113/113 | 179.8s / 1,236,321 / 1341 | **Both fail** |

> 表注：PASS\* / FAIL\* 表示 `exit_status: Timeout`（600s 强制终止后从容器提取补丁）。`N/A` 表示在 `turn.completed` 事件发出前进程被终止，事件日志未包含 token usage。

### 2.5 为什么同一个模型，`Codex CLI` 能多赢 15%？

两边的底层模型完全一样，所以差距不在"谁更聪明"，而在下面这 3 道上分题：

1. **`mwaskom__seaborn-3187`**（两边都改 `seaborn/_core/scales.py` 和 `seaborn/utils.py`）
   - `mini` 挂在 `test_legend_has_no_offset`（2 个测试全挂），报错是 `ValueError: could not convert string to float: '1 +1e8'` 和 `'2.5 +1e8'`。说白了就是图例文字里拼进了 offset，之后却没做浮点解析兼容。
   - `codex` 把 `F2P 2/2`、`P2P 248/248` 全部拿下。
2. **`pytest-dev__pytest-5787`**（两边都改 `src/_pytest/reports.py`）
   - `mini` 其实已经把 `F2P 2/2` 做对了，却在回归测试里把 `test_xdist_longrepr_to_str_issue_241` 和 `test_deserialization_failure` 弄坏了（报 `TypeError: list indices must be integers or slices, not str`）。原因是它改了序列化结构，没顾上向后兼容，还触发了 `ambiguous_failure: no_tests_collected`。
   - `codex` 的补丁更收敛（`8143` vs `9835` 字符），`P2P 123/123` 一个没丢。
3. **`sympy__sympy-13878`**（两边都改 `sympy/stats/crv_types.py`）
   - `mini` 折腾了 `106` 次 API 调用，最后还是挂在 `test_arcsin`（`AssertionError`），花的时间和钱也偏多（`cost=0.1859`）。
   - `codex` 虽然 602.36 秒超时了，但正确的 CDF 实现已经写进 `/testbed`，最后 `F2P 1/1`、`P2P 19/19` 都过了。

**一句话总结**：同一个 `deepseek-flash`（推理等级 `high`），`Codex CLI` 赢的不是模型，而是——补丁写得更收敛（平均 2,259 vs 3,557 字符）、更在意别弄坏现有功能（`P2P 100.0%` vs `99.9%`）、还更会复用上下文缓存（98.7% 的输入命中缓存）。

## 3. 没做出来的题，到底卡在哪

这一章按课程的四步法，深挖 2 道必析题（`pylint-dev__pylint-4551`、`psf__requests-2931`），再加 1 道对照题（`sympy__sympy-18199`）。

### 3.1 案例一：`pylint-dev__pylint-4551`（测试悄悄依赖了内部函数名）

1. **出了什么错**
   - 两套系统都被判 `unresolved`，官方摘要还标了 `ambiguous_failure: no_tests_collected`。
   - `F2P` 两边都是 `0 / 10`，`P2P` 更是 `0 / 0`——因为测试在 pytest 收集阶段就直接中断，一个都没跑起来。
   - 两边 `test_output.txt` 里的报错一模一样：
     ```text
     _____________ ERROR collecting tests/unittest_pyreverse_writer.py ______________
     ImportError while importing test module '/testbed/tests/unittest_pyreverse_writer.py'.
     E   ImportError: cannot import name 'get_annotation' from 'pylint.pyreverse.utils' (/testbed/pylint/pyreverse/utils.py)
     ERROR tests/unittest_pyreverse_writer.py
     ```
2. **顺着轨迹往回看，问题出在哪**
   - 根子上的问题，是一份"没写出来的约定"：官方评测补丁里的测试文件直接写了 `from pylint.pyreverse.utils import get_annotation`，但题面只说了"用 Python 类型标注来生成 UML"，从头到尾没提过要在 `pylint/pyreverse/utils.py` 里新增一个叫 `get_annotation` 的函数。
   - **主因**：这套测试死死绑定了标准答案在内部重构出来的那个函数名和它的位置。结果就是，只要你的实现把功能写在 `inspector.py` 里、没把函数导出成 `utils.get_annotation`，哪怕功能是对的，也会在收集阶段直接 `ImportError` 卡死。
   - **另一种可能**：就算过了 `ImportError` 这关，两套 Agent 的 UML 输出如果还有边角格式差异（比如 `Optional[T]`、`None` 默认值怎么显示），后面 `test_dot_files` 仍可能挂几个。但眼下 `P2P 0/0` 的硬卡死把功能层面的真实水平全盖住了。
3. **两套系统各是怎么修的**
   - `mini-swe-agent`：正常 `Submitted`（`86` 次 API 调用，`cost=0.1299`），只改了 `pylint/pyreverse/inspector.py`（`223` 行 diff / `8,911` 字符），自己在文件里定义了一个私有函数 `def _get_annotation(node):`（处理 `astroid.AnnAssign` / `astroid.Assign`）。
   - `Codex CLI`：602.24 秒触发 `Timeout`（没等到 `turn.completed`，`in_tok=0`），同样只改了 `pylint/pyreverse/inspector.py`（`87` 行 diff / `3,646` 字符），也没碰 `pylint/pyreverse/utils.py`。
4. **这道题暴露的测评坑（从 OpenAI Verified 审计的角度看）**
   - 在断网之前的审计跑批里，这道题就出现过 3 步联网探针（`git ls-remote`、`git clone`、`api.github.com`）。这说明：要是不把容器网络硬掐断，模型是真的很想去翻上游 PR。
   - 从 SWE-bench 测试设计的角度看，这是典型的 **underspecified internal API test**——测试耦合了标准答案的内部辅助函数路径 `pylint.pyreverse.utils.get_annotation`。如果汇报的时候只写 `Resolved 0/1`、不把 `ambiguous_failure: no_tests_collected` 和 `P2P 0/0` 摊开讲，很容易让人误以为"模型完全没看懂需求"，其实只是"函数名对不上"。

---

### 3.2 案例二：`psf__requests-2931`（核心功能做对了，却被判失败——一半真回归，一半环境误伤）

1. **出了什么错**
   - 最反常的一点：这道题的核心目标 `F2P`，两套系统其实都做到了 `1 / 1`（全对），但最后都被判 `unresolved`。
   - `mini-swe-agent`：`P2P 81 / 84`，挂 3 个：
     - `test_requests.py::TestRequests::test_params_bytes_are_encoded`
     - `test_requests.py::TestTimeout::test_connect_timeout`
     - `test_requests.py::TestTimeout::test_total_timeout_connect`
   - `Codex CLI`：`P2P 82 / 84`，只挂 2 个（就是上面那俩 timeout 测试）：
     - `test_requests.py::TestTimeout::test_connect_timeout`
     - `test_requests.py::TestTimeout::test_total_timeout_connect`
   - 关键报错（取自 `logs/run_evaluation/.../psf__requests-2931/test_output.txt`）：
     - `mini` 的 `test_params_bytes_are_encoded` 在 `requests/models.py:395` 调 `urlunparse(...)` 时，因为 `params=b'test=foo'` 把 `str` 和 `bytes` 混在一起而抛异常；
     - 两边共有的 `test_connect_timeout` 报错长这样：
       ```python
       def test_connect_timeout(self):
           try:
               requests.get(TARPIT, timeout=(0.1, None))
       >       assert False, "The connect() request should time out."
       E       AssertionError: The connect() request should time out.
       ```
2. **顺着轨迹往回看，问题出在哪**
   - **第一层（真回归，只有 Mini 中招）**：`mini` 把 `RequestEncodingMixin._encode_params` 里的 `return to_native_string(data)` 直接改成了 `return data`，于是 `PreparedRequest.prepare_url` 把原始 `bytes` 塞给了 `urllib.parse.urlunparse`，`test_params_bytes_are_encoded` 就这样被它自己弄挂了。
   - **第二层（环境/测试设计问题，两套系统都中招）**：`test_connect_timeout` 和 `test_total_timeout_connect` 这两个测试，本来是要连一个外部黑洞地址 `TARPIT`、指望 0.1 秒内超时报错。可在断网容器里，连接要么立刻返回、要么根本不走超时分支，于是 `The connect() request should time out.` 这个断言就挂了。这跟补丁改没改对没关系。
   - **另一种可能**：除了断网导致 `TARPIT` 测试失真，宿主机/Docker 的网络栈要是对某条路由直接返回 `EHOSTUNREACH`（而不是悄悄丢包），也会触发同样的报错。但两边这题的改动都只动了 `requests/models.py` 里的字符串编码逻辑，和 `urllib3` 的超时控制根本不沾边。
3. **两套系统各是怎么修的**
   - `mini-swe-agent`（`10` 次调用，`417` 字符补丁）：只改了 1 行（`requests/models.py:84` 的 `return data`），漏掉了 `prepare_url` 里对字节串 `params` 的兼容处理。
   - `Codex CLI`（`220.00s`，`791` 字符补丁）：除了改 `requests/models.py:84`，还主动在 `PreparedRequest.prepare_url` 加了一层保护：
     ```python
     if isinstance(params, (str, bytes)):
         params = to_native_string(params)
     ```
     所以实际上，`mini` 留下的那个真回归，`codex` 是完整修掉了的——它的 `P2P` 也因此提到了 `82/84`。
4. **这道题暴露的测评坑**
   - 这题说明，一些老牌网络库的历史测试本身就依赖外网可达和特定丢包地址（`TARPIT`），在严格断网的环境里，很容易混进一批"跟补丁对错无关"的误伤失败。
   - 对评估的启示：光看一个 `resolved` 的布尔值，会把 `Codex` 的"纯粹环境 timeout 失真"和 `Mini` 的"真回归 + 环境失真"混成一锅。只有在 Langfuse score 里同时亮出 `f2p_pass_rate` 和 `p2p_pass_rate`（分子分母都保留），才能看清两边修复质量的真实差别。

---

### 3.3 补充案例：`sympy__sympy-18199`（补丁很小、自测全过，却被下游一题打回）

1. **出了什么错**
   - 两套系统 `F2P` 都是 `0 / 1`（只挂 `sympy/solvers/tests/test_solveset.py:test_solve_modular` 这一项），但 `P2P 113 / 113` 全过。
   - 直接失败点在 `test_solveset.py` 第 2246 行：
     ```python
     assert solveset(Mod(x**3, 8) - 1, x, S.Integers) == ...
     # AssertionError
     ```
   - 另外在 `test_residue.py:166` 还能看到 `assert nthroot_mod(29, 31, 74) == [45]` 抛 `NotImplementedError: Not implemented for composite p`——这反映的是测试补丁跟当前代码基线/辅助用例对不上。
2. **两套系统的补丁对比**
   - `mini`（`18` 次调用，`511` 字符）和 `codex`（`179.8s`，`1,341` 字符）在 `sympy/ntheory/residue_ntheory.py` 里写出的核心修复几乎一模一样，就这 2 行：
     ```python
     if a % p == 0:
         return [0] if all_roots else 0
     ```
   - 区别是 `codex` 还顺手在 `sympy/ntheory/tests/test_residue.py` 里补了 4 条 `17*17 mod 17` 的单元测试，验证通过才收工。
3. **一句话总结**
   - 这题很典型：Agent 严格按 issue 说的 `a % p == 0` 这个边界打了补丁，113 项回归全过，但没再往前想一步——`test_solve_modular` 这类跨模块调用链、复合模数和集合求解，它没去查，于是被下游一题打回原形。

---

## 4. UX 启发式评估（基于 Nielsen 十大启发式准则）

这一节拿 **`Codex CLI`（含它的批处理封装）** 当评估对象，套用 **Nielsen 十大启发式准则**，挑出 3 条具体、能验证的界面/交互问题，并给出改法。

| # | Nielsen 启发式准则 | 可验证的交互/界面问题（附实验证据） | 具体改进方案 |
| :-: | :--- | :--- | :--- |
| **1** | **H1：系统状态可见性（Visibility of system status）** | `runs/codex_eval20/` 里，只要单题跑到 `600s` 超时被 `proc.kill()` 强杀，JSONL 事件流就收不到 `turn.completed`，于是有 **3 道题**（`pylint-4551`、`scikit-learn-25102`、`sympy-13878`）在轨迹元数据和 Langfuse 里都显示 **`input_tokens=0, output_tokens=0, turns=0`**。光看汇总面板，会以为这 3 题"根本没调模型"或"一启动就崩了"，可实际上其中 2 题已经产出有效补丁、还通过了官方评测。 | ① 封装器在每次 `item.completed` / API 请求完成时就做一次增量 token 估计，或记一下阶段心跳；② 在 `.traj.json` 和 Langfuse `metadata` 里加一个 `usage_status: "complete" \| "truncated_by_timeout"` 字段，前端/报告遇到"超时没闭合"的事件，就明确显示 **`N/A (truncated)`**，而不是 `0`。 |
| **2** | **H5：防错设计（Error prevention）** | 默认配置并不强制给容器断网。比如 `mini-swe-agent` 不加载 `configs/swebench_offline.yaml` 直接跑，就搞出了 `runs/mini_eval20_unrestricted_audit/` 那次事故——9/20 题出现联网探针，甚至 `curl` 直接拉下 239 行的 `pr25102.diff`。启动前既没有安全边界警告，也没有默认的硬隔离。 | ① 把 `--network none` 设成 benchmark 批处理模式的**默认安全选项**，只有用户明确传 `--allow-network` 才放开，同时在 stderr 打一条醒目的警告；② 在启动摘要和每条 Langfuse trace 头部固定挂一个隔离徽章（比如 `container_network=none`），启动前先自动做一次网络探测自检。 |
| **3** | **H4：一致性与标准 / H3：用户控制与自由（Consistency & Standards / Control）** | `Codex CLI` 默认和桌面端共用 `~/.codex/config.toml` 和会话配置目录，实验脚本里一切到 DeepSeek API（`wire_api = "responses"`）就很容易悄悄覆盖、污染用户日常环境。而且两套系统的观测字段对不上（`mini` 记 `api_calls`/`instance_cost`，`codex` 记 `turns`/`elapsed_sec`/`tokens`），人工复核、排错都更费劲。 | ① CLI 默认支持 `--profile` 或独立目录提示（本项目已经用 `--codex-home ~/.codex-p2` 绕开了）；② 让封装脚本和 `export_langfuse.py` 统一输出跨系统可比的 `elapsed_sec`、`has_patch`、`usage_status`、`exit_status` 标准字段，并在 Inspector 里提供一致的折叠/筛选和单题重试入口。 |

---

## 5. 总结

1. 在固定 20 道 `SWE-bench_Verified` 的离线评测里，两边用的是同一个模型（`deepseek-flash`, `high`）、同一个断网环境（`--network none`），结果是 **`Codex CLI`（13/20, 65.0%）比基线 `mini-swe-agent`（10/20, 50.0%）多解 3 题、领先 +15.0%**，`F2P`（42.2% vs 35.6%）、`P2P`（100.0% vs 99.9%）和补丁精简度（2,259 vs 3,557 字符）也全面占优。
2. 把 `runs/mini_eval20_unrestricted_audit/` 和正式离线跑批一对比就清楚：**容器级的 `--network none` 硬隔离，是 benchmark 结果有效的前提**（详见 `report/anti_cheating.md`）。
3. 对 `pylint-dev__pylint-4551` 和 `psf__requests-2931` 的四步诊断，暴露了现在自动化评测指标的两个盲区：**测试会偷偷耦合内部函数名**（`no_tests_collected`），以及**断网环境下依赖外网 `TARPIT` 的超时测试会误伤**。所以，把 Langfuse 轨迹、`F2P/P2P` 分项指标和人工根因审阅合在一起看，才是人机协同评估 Coding Agent 的关键。
