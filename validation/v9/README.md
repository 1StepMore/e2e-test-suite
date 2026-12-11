# v9 卷 —— 五仓组合验收卷

> **判据换过了。** v8.x 卷问的是「装得上、跑得通」；v9 问的是
> **「声明过的能力还对不对、打开产物读得到吗」**。
> 所以每一格不是看 CI 绿灯，而是看**产物本体**。

## 一句话

`35 格`（AutoInfo 13 + 套件 16 + AutoMedia 6）= 每格跑一条命令，落**四件套**，
判读脚本对结果包输出统计与红格清单，**缺一件即判红**。

## 四件套（每格必须齐）

| 件 | 文件 | 说明 |
|:--|:--|:--|
| 命令 | `cmd.txt` | 原样可粘 |
| rc | `rc.txt` | 退出码 |
| 产物 | `artifacts.txt` | 命中的产物路径（非空 —— 空即红） |
| 人话 | `conclusion.txt` | **一句「我读到的是什么」**；空 或 仍是 `PENDING` ⇒ 红 |

外加 `assert.json`（断言判定 + 关键行）。**执行器不代写 conclusion** —— 那是人的活，
写了才算这一格验过。

## Linux 跑法

```bash
cd e2e-test-suite
.venv/bin/python validation/v9/run_paper.py --out /path/to/results
# 逐格打开 artifacts.txt 里的产物，写 conclusion.txt
.venv/bin/python validation/v9/judge.py --results /path/to/results   # exit 0 = 全绿
```

只想跑几格：

```bash
.venv/bin/python validation/v9/run_paper.py --out /path/to/results --only ai-column-md-tech --only am-wechat
```

## Windows 跑法（一条可粘）

路径换成你的克隆位置；卷与格完全一致，**同卷同格**：

```powershell
git clone https://github.com/1StepMore/e2e-test-suite.git; cd e2e-test-suite
py -3 -m venv .venv; .\.venv\Scripts\pip install -q -e ".[dev]"
.\.venv\Scripts\python validation\v9\run_paper.py --out D:\v9-results
.\.venv\Scripts\python validation\v9\judge.py --results D:\v9-results
```

把整个 `D:\v9-results` 发回来即可判读。

## 判读标准（judge.py 的口径）

- **绿**：四件齐 + `rc==0` + 断言通过 + 产物非空 + conclusion 非空
- **⛔**：manifest 里声明了 `blocked`，且 `status.json` 带 `quadrant` + `declared_at` + `skip_reason`
  ⇒ 声明内状态，**不算红**（AutoMedia 六个发布格就是这一类：凭据缺）
- **红**：缺结果目录 / 缺件 / 产物 0 件 / rc≠0 / 断言失败 / conclusion 空
- 退出码：**0 全绿，1 有红**

## 格从哪来

| 仓 | 格 | 来源 |
|:--|--:|:--|
| AutoInfo | 13 | `docs/dev/specs/end-user-matrix.yaml` 的 `capability: implemented`（351 格里抽 13） |
| 套件（OPP+OL+ORF） | 16 | `scripts/format_matrix_verifier.py` 的 `FULL_MATRIX`（201 格里按输入格式分组 14 组 + 2 条全链） |
| AutoMedia | 6 | `docs/user/platform-capability-matrix.md` 的 12 个自动发布格（抽 6，全部凭据缺 ⛔） |

基线数字与四分见 `00-Records/dev-assets/portfolio/agent化整改/11-P1基线矩阵v2-20261211.md`。
