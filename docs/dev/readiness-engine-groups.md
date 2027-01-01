# Readiness 34 格：engine 形态分组表（#589）

产品三仓（AutoInfo / Omni_Localizer / AutoMedia）自 2026-12-31 起**默认引擎为 `engine=agent`**
（BYOM：0 产品 key，由 harness 写 plan/answers）。旧路 `--engine llm` + `[llm]` extra 保留为
「用户自选模型」feature，按 owner 的「形态双读数」判据只作对照：

- **主读数 = `agent` 组**：默认形态（engine=agent，不注入任何 `*_LLM_ENGINE`，0 key）必须全绿；
- **对照 = `pin-llm` 组**：显式把三个 `*_LLM_ENGINE` 设为 `llm`，只记不回归（E4 回退路径）。

`scripts/demo_readiness.py`：

- `run_cmd(..., engine=None)`：`engine == "llm"` 才把 `AUTOINFO_LLM_ENGINE` / `OL_LLM_ENGINE` /
  `AUTOMEDIA_LLM_ENGINE` 设为 `llm`；默认（`None`）不注入，并剥掉宿主 shell 继承的值。
- `Cell.engine` 逐格显式标注 `agent` 或 `pin-llm`；JSON 每格带 `engine` 字段，汇总带
  `engine_counts`（agent / pin_llm 各自绿红计数）。

## 逐格判断标准（不许「默认全 pin」）

1. 这一格若**必须由模型产出内容**（生成正文/译文/成品，断言落在模型生成的产物上）⇒ `pin-llm`；
2. 只验命令面 / 自检 / 错误码 / 静态文档 / 测试文件 / 安装升级哨兵 / 假模型确定性链
   （`OMNI_TEST_FAKE_LLM=1` / `AUTOMEDIA_FAKE_LLM=1`）⇒ `agent`（0 key 可判，主读数）。

## 34 格表格

| 格 id | 面 | 仓 | 这一格量什么 | 形态 | 理由 |
|:--|:--|:--|:--|:--|:--|
| `ai-L1` | L1 | AutoInfo | 装完能自检，缺件给安装令 | agent | `doctor` + `agent_ready.py` 阶梯探针；只判自检与模型阶梯识别，不产出模型内容 |
| `ai-L2` | L2 | AutoInfo | 三类错配各出确定性码 + 模型梯度三态 | agent | `doctor`/`agent_ready` 的缺 key / 死端点错配分支，只判错误码与总判决，不生成内容 |
| `ai-L3` | L3 | AutoInfo | 声明面每条 feature 有非交互命令 | agent | `--help` + spec 计数 + 99 项路由契约（env-gated 项计入声明），验命令面与信封，不生成内容 |
| `ai-L4` | L4 | AutoInfo | 产物可读，fallback 不许冒充 L3 | pin-llm | `check_ai_artifacts.py` 真跑 `report:markdown` / `tutorial:markdown` 并打开模型生成的产物，必须真产出内容 |
| `ai-L5` | L5 | AutoInfo | 错误码有处置 + 重入不覆写 | agent | 文档文件断言 + 测试文件 grep，纯静态 |
| `ai-L6` | L6 | AutoInfo | 升级/回退可实跑，哨兵 0 新红 | agent | 装 wheel + 升级/回退两轮哨兵（doctor / list / status / --help），不依赖模型生成 |
| `am-L1` | L1 | AutoMedia-repo | 装完能自检 | agent | `--version` + `doctor` 只读自检 |
| `am-L2` | L2 | AutoMedia-repo | 凭据/OL_CONFIG/.env 三类出码 | agent | 文档断言 + 隔离环境下配置缺失 / 未知平台 / 用法错误错误码探针与 `--version` 对照 |
| `am-L3` | L3 | AutoMedia-repo | 169 场景有命令（12 平台格除外） | agent | 场景注册表全量加载 + 命令面分类探测 + 文档断言，不生成内容 |
| `am-L4` | L4 | AutoMedia-repo | G0/事实核查已退役（冻结面 #7），不再由代码裁决 | agent | docs grep + 文件缺席断言，纯静态 |
| `am-L5` | L5 | AutoMedia-repo | 失败不留半成品 | agent | `automedia demo` 内置 `AUTOMEDIA_FAKE_LLM=1` + 本地 Pillow + 隔离目录，确定性假模型，无需真模型 |
| `am-L6` | L6 | AutoMedia-repo | 平台矩阵 Recurrence 可执行 | agent | docs grep 静态断言 |
| `ol-L1` | L1 | Omni_Localizer | 装完能自检（5 项）+ 活体探针 | agent | `ol doctor` + `ol ping` 只读健康检查 |
| `ol-L2` | L2 | Omni_Localizer | 401/429/超时三分支有修法 | agent | 文档断言 + 未解析变量 config 的缺 key doctor 分支；只判错误识别，不生成内容 |
| `ol-L3` | L3 | Omni_Localizer | translate-md / translate-xliff 16 格式有命令 | pin-llm | `check_ol_translate.py` 真跑 en→zh 翻译并逐项对照模型生成的译文产物（夹具 config 走本地模型桥） |
| `ol-L4` | L4 | Omni_Localizer | 术语/时间码/markup 不被破坏 | agent | 测试文件 grep，纯静态 |
| `ol-L5` | L5 | Omni_Localizer | fail-closed 不删源 + 并发缓存不产 0 字节 | agent | 测试文件 grep，纯静态 |
| `ol-L6` | L6 | Omni_Localizer | 版本 pin + mcp 2.x 迁移 | agent | 文档 grep，纯静态 |
| `opp-L1` | L1 | Omni_Pre_Processor | 装完能自检（本格当前应为红） | agent | `opp doctor` + `--version` 探针 |
| `opp-L2` | L2 | Omni_Pre_Processor | 凭据/目录错配出码 | agent | 5 条 CLI 错配/对照组断言（识破兄弟 config / 不存在 / 非法 / 输出不可写 / 合法 extract），OPP 抽取不含 LLM 内容生成 |
| `opp-L3` | L3 | Omni_Pre_Processor | extract 全格式有命令 | agent | `--help` + `extract --help` + 真跑 docx→md 结构与标记对照；OPP 抽取是确定性引擎，无需模型内容 |
| `opp-L4` | L4 | Omni_Pre_Processor | 抽取质量按可测指标 | agent | 指标测试文件存在断言，纯静态 |
| `opp-L5` | L5 | Omni_Pre_Processor | 静默失败给确定性错误 | agent | 错误信封/处理器测试文件存在断言，纯静态 |
| `opp-L6` | L6 | Omni_Pre_Processor | wheel 自带 config + pin 升级 0 新红 | agent | 建 wheel 实查包内 config + 仓外 cwd 解析，不依赖模型 |
| `orf-L1` | L1 | Omni_Re_Formatter | 装完能自检（本格当前应为红） | agent | `orf doctor` + `--version` 探针 |
| `orf-L2` | L2 | Omni_Re_Formatter | 错误码分支有修法 | agent | 输入不存在 / 格式拼错 / 合法转换三组 `--json` 断言；回填不含 LLM 内容生成 |
| `orf-L3` | L3 | Omni_Re_Formatter | apply-md / apply-xliff 16 格式有命令 | agent | `--help` + 真跑 md→docx 回填并重开产物对照；ORF 回填是确定性引擎，无需模型内容 |
| `orf-L4` | L4 | Omni_Re_Formatter | 表格/章节结构保住（看 document.xml） | agent | 测试文件存在断言，纯静态 |
| `orf-L5` | L5 | Omni_Re_Formatter | 失败不留半成品 | agent | 测试文件存在断言，纯静态 |
| `orf-L6` | L6 | Omni_Re_Formatter | 版本 + fidelity | agent | src grep `fidelity`，纯静态 |
| `ch-1` | X | 跨仓链 | OPP extract → OL translate-md：两级产物存在，译文非空 | agent | `check_chain.py` 用 `OMNI_TEST_FAKE_LLM=1` 确定性假模型，不依赖真模型产出 |
| `ch-2` | X | 跨仓链 | OL 译后 md → ORF apply-md：终产物 docx 结构保住 | agent | 同上：假模型链 + 回填结构断言，无真模型生成 |
| `ch-3` | X | 跨仓链 | OPP → OL → ORF 全链：三级产物都在且非空；上游失败不许报成功 | agent | 同上：假模型确定性链，判产物存在/非空与失败传播 |
| `ch-4` | X | 跨仓链 | 3 格式批走全链 + XLIFF 表格单元格不丢 + 单格失败不拉死后续 | agent | 同上：假模型确定性链，判批处理与结构完整性 |

## 计数

- **agent 组：32 格**
- **pin-llm 组：2 格**（`ai-L4`、`ol-L3`）
- 合计 **34 格**（32 + 2 = 34）。

单测 `tests/test_demo_readiness_windows.py::test_cells_engine_groups_cover_34` 钉住这个分组与数量。
