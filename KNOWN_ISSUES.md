# KNOWN_ISSUES — e2e-test-suite

本文件记**矩阵里为什么有格子不跑**（跳过 / 环境态失败），不记 bug（bug 走 issue）。
每行都带**复发判据**：条件一成立就说明这条已过期，必须回来删。

## 1. 免费模型桥限流（3 格 · ⛔ ENV-LLM-throttle）

2026-12-10 的 CLI 矩阵里，xlsx 输入的 3 格失败，逐环节手跑定性为**本地免费桥被打满**，
不是产品缺陷 —— OL 在失败时 fail-closed 并把半成品删掉，是正确行为。

| # | 格 | 类别 | 证据（文件:行号） | 复发判据 |
|--:|:--|:--|:--|:--|
| 1 | `md:xlsx→docx` | ENV-LLM-throttle | `证据-矩阵-20261210-11/omni-matrix/cli-real4/xlsx/matrix.json`（cell `xlsx→docx`）＋ `scripts/format_matrix_verifier.py:730`（`_check_skip` 之后正常执行路径） | 只有在**同日无 429** 的情况下重跑仍失败，才说明不是环境态 ⇒ 那时必须提 issue，禁止继续挂在这张表里。 |
| 2 | `md:xlsx→odt` | ENV-LLM-throttle | 同上（cell `xlsx→odt`，`1 of 4 unit(s) were returned untranslated after retries - failing (fail-closed)`） | 同上 |
| 3 | `md:xlsx→epub` | ENV-LLM-throttle | 同上（cell `xlsx→epub`） | 同上 |

复算：`python3 scripts/format_matrix_verifier.py --python .venv/bin/python --out /tmp/m` 然后读 `matrix.json` 的 `failed`；
限流态下这 3 格会稳定重现，**换成真实 provider 或错峰重跑就应转 pass**。

## 2. 设计边界 52 格去哪了

52 个跳过格全部是 ORF 转换器的能力边界（XLIFF 跨格式 31 / MD→SRT 8 / MD→JSON 8 / MD→CSV 5），
逐格文字落在**能力所有方**：`Omni_Re_Formatter/KNOWN_ISSUES.md`（52 行，每行带 `src/orf/channels/...:行号`）。
这里不再重复 —— 同一件事只留一份正文，其他处写指针。

## 3. 怎么复核

```bash
# 1) 限流 3 格：重跑矩阵，看 failed 是否只有 xlsx 那 3 格，且日志里有 RateLimitError
python3 scripts/format_matrix_verifier.py --python .venv/bin/python --out /tmp/m
grep -c 'RateLimitError' /tmp/m/*.log 2>/dev/null

# 2) 设计边界 52 格：读 skipped，与 ORF KNOWN_ISSUES.md 行数比对
python3 -c "import json;print(json.load(open('/tmp/m/matrix.json'))['skipped'])"
```
