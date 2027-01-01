# Setup — Default `engine=agent` (0 key) + optional LLM path

> **Prerequisite:** Python >= 3.13. All Omni Suite components require Python 3.13+.
> Verify with `python3 --version` before proceeding.

> **Goal:** Run with the **default `engine=agent`** form (BYOM, bring your own
> model) — **0 product keys needed**. Only opt into the legacy `--engine llm`
> path (or the `pin-llm` readiness probe cells / real-LLM nightly) if you want
> the product to call a provider directly.
>
> **Time:** ~2 minutes for the default form; ~10 minutes if you also want the
> optional LLM path.
>
> **Engine form (2026-12-31+):** the three product repos (AutoInfo /
> Omni_Localizer / AutoMedia) default to **`engine=agent`** (BYOM, 0 product
> key). The harness does the model calls through the two-file plan/answers
> convention:
> - **AutoInfo** — `<sandbox>/.autoinfo/byom/plan.jsonl` + `<sandbox>/.autoinfo/byom/answers.jsonl`
>   (env `AUTOINFO_BYOM_PLAN` / `AUTOINFO_BYOM_ANSWERS`); `autoinfo process`
>   writes unanswered requests to the plan and exits `4` (`pending`).
> - **OL** — `OL_LLM_PLAN` / `OL_LLM_ANSWERS` (`--plan` / `--answers`);
>   `ol translate-md` / `ol translate-xliff` writes pending requests, prints
>   `pending=N` and exits `4`; re-run the same command after the harness fills
>   `{req_id,text}` answers and it exits `0`.
> - **AutoMedia** — `AUTOMEDIA_BYOM_PLAN` / `AUTOMEDIA_BYOM_ANSWERS`;
>   `automedia run` exits `4` while pending answers remain.
>
> Provider keys are **optional** and only needed by the legacy `--engine llm`
> path (`pip install -e ".[llm]"` + your own provider key) and by the
> **`pin-llm` readiness probe cells**: of the 34 readiness cells, **32 are
> `agent`** (0 key, main reading) and **2 are `pin-llm`** (`ai-L4`, `ol-L3`) —
> the cells whose assertion lands on model-generated content, so they inject
> `*_LLM_ENGINE=llm` and need a provider key as a comparison only. Grouping:
> [`docs/dev/readiness-engine-groups.md`](docs/dev/readiness-engine-groups.md).
>
> **Optional legacy LLM path prereq:** an active API key for at least one
> provider in the canonical OL model pool (the second is a fallback):
> - **AMD Radeon** (`AMD_API_KEY`, DeepSeek-V4.1-Flash) — https://developer.amd.com.cn/radeon/api/v1
> - **Zhipu BigModel** (`ZHIPU_API_KEY`) — https://open.bigmodel.cn/
>
> **No provider key?** You do not need to buy one: any OpenAI-compatible
> endpoint you already have works (company gateway, local Ollama, third-party
> compatible host). Set `LLM_BASE_URL` + `LLM_API_KEY` + `LLM_MODEL` (all
> three) — see "Using any OpenAI-compatible endpoint" in Step 2.
>
> On the legacy `--engine llm` path, without a usable LLM configuration the
> real-LLM tests are skipped (not failed), never a fake green.
>
> The pool is **two providers**. The 13 OL-driven validation scenarios gate on
> `requires_env_any` (an OR group over the two keys), so **one working provider
> key is enough** to configure them; with neither set they report
> `unconfigured`, never a pass. See `scenarios/STANDARDS.md#env-gate-semantics`.
>
> **Venv prereq (one-time):** The suite ships with a single consolidated venv at
> `.venv_ol/` that contains all three components (OPP, OL, ORF) installed in
> editable mode. An older `.venv/` may still be present on disk but is
> **DEPRECATED** — it never had OL installed, so running the verifiers with it
> produces an all-red matrix that is an environment fault, not 128 real defects.
> Migration steps and the two symlink traps: [`docs/venv-migration.md`](docs/venv-migration.md).
> All commands below use `.venv_ol/bin/python`.
>
> If you ever need to rebuild the venv from scratch, run:
> ```bash
> cd "${OMNI_ROOT:-/mnt/d/贯维/Omni_Suite}"
> "${OMNI_ROOT:-/mnt/d/贯维/Omni_Suite}"/.venv_ol/bin/pip install -e Omni_Pre_Processor/ -e Omni_Localizer/ -e Omni_Re_Formatter/
> ```
> Do **not** add new dependencies to `.venv/` — they will not be visible to the test suite.

---

## Step 1 (optional) — Fill your API keys (legacy `--engine llm` path only)

Skip this entirely for the default `engine=agent` form (0 key). Do it only if
you opt into `--engine llm`, the 2 `pin-llm` readiness cells (`ai-L4`,
`ol-L3`), or the real-LLM nightly tests.

The canonical model pool is defined in
`Omni_Localizer/config/default.yaml`: **DeepSeek-V4.1-Flash** (AMD
Radeon, priority 1) → **glm-4.7-flash** (Zhipu, priority 2), shared by
every role. AMD is the primary; Zhipu is the fallback.

Copy the template and fill in your key(s) — at least one is enough to
translate:

```bash
cd "${OMNI_ROOT:-/mnt/d/贯维/Omni_Suite}"
cp .env.example Omni_Localizer/.env
```

Open `Omni_Localizer/.env` and replace the placeholders (keep the variable
names, no quotes, no spaces around `=`):

```env
AMD_API_KEY=<your-amd-api-key>
ZHIPU_API_KEY=your-real-zhipu-key
```

**Note on location:** the nightly E2E fixture and the `.github/workflows`
nightly jobs read `Omni_Localizer/.env`. The OL CLI also auto-discovers a
`.env` in the current directory or any parent directory (and honours
`OL_DOTENV`), so a root `.env` works when you run commands from the suite root.

> **Safety:** both `.env` locations are git-ignored (root `.gitignore` and
> `Omni_Localizer/.gitignore`). You will never accidentally commit them.

Also install the optional legacy extra when using `--engine llm`:

```bash
.venv_ol/bin/pip install -e "Omni_Localizer/[llm]"
```

---

## Step 2 (optional) — Configure the model pool

Skip this for the default `engine=agent` form (0 key). Do it only for
`--engine llm` / the `pin-llm` readiness cells.

`Omni_Localizer/config/default.yaml` is the **tracked canonical template** and
already contains the 2-provider unified pool with `${ENV_VAR}` references; it is
safe to use directly. For a machine-local override, copy it to the gitignored
`config/local.yaml` and edit that instead:

```bash
cd "${OMNI_ROOT:-/mnt/d/贯维/Omni_Suite}"/Omni_Localizer
cp config/default.yaml config/local.yaml
git check-ignore -v config/local.yaml   # should print config/local.yaml
```

The pool shape (all four roles — translation / judging / restoration /
profiling — carry the same two priorities):

```yaml
llm_pool:
  translation:
    - provider: "openai"
      model: "DeepSeek-V4.1-Flash"    # AMD Radeon — priority-1 primary
      priority: 1
      role: "translation"
      api_key: "${AMD_API_KEY}"
      base_url: "https://developer.amd.com.cn/radeon/api/v1"
      timeout: 120.0
    - provider: "openai"
      model: "glm-4.7-flash"          # Zhipu — priority-2 fallback
      priority: 2
      role: "translation"
      api_key: "${ZHIPU_API_KEY}"
      base_url: "https://open.bigmodel.cn/api/paas/v4"
      timeout: 120.0
  # judging: / restoration: / profiling: mirror the same two priorities.
```

**Why this shape:**
- Schema requires **≥ 2 models per role** (`LLMPoolConfig.check_min_models_per_role` in `Omni_Localizer/src/ol_config/schema.py`).
- `api_key` and `base_url` use `${VAR}` syntax — the loader (`Omni_Localizer/src/ol_config/loader.py`) auto-resolves from the environment at config-load time, and the schema validator (`schema.py:_check_env_vars`) warns if the env var is missing.
- `provider: "openai"` selects the OpenAI-compatible client for both endpoints; litellm falls back along priority (`priority 1` → `2`) automatically.

Validate the config with the doctor command:

```bash
cd "${OMNI_ROOT:-/mnt/d/贯维/Omni_Suite}"
.venv_ol/bin/ol doctor -c Omni_Localizer/config/local.yaml
# (or -c Omni_Localizer/config/default.yaml)
# Under the default engine=agent, the env-vars check reports "n/a (agent engine — no key needed)".
```

### Using any OpenAI-compatible endpoint (no provider key needed)

The shipped pool carries a **generic OpenAI-compatible endpoint entry per
role at the lowest priority** (suite#448), so you can reuse an existing
endpoint — company gateway, local Ollama, any third-party OpenAI-compatible
host — without buying a provider key. Set **all three** variables (a partial
triple is treated as unconfigured, not as a fallback):

```bash
export LLM_BASE_URL=http://127.0.0.1:11434/v1   # your endpoint's OpenAI-compatible base URL
export LLM_API_KEY=<key-or-dummy-for-local-ollama>
export LLM_MODEL=<model-name-your-endpoint-serves>
```

Semantics:
- Provider keys **still win when both are configured**: the generic entries
  are the lowest-priority tier, so `AMD_API_KEY`/`ZHIPU_API_KEY` entries are
  dialed first and the endpoint is the fallback.
- The `omni-suite pipeline` gate accepts a complete triple as a valid
  configuration on its own; a partial triple fails with the missing variable
  names. The pipeline's machine payload records the endpoint provenance
  (`base_url_source`, model) and never records the key value.
- Under `omni-suite pipeline`, OL runs the suite-pinned
  `Omni_Localizer/config/test_universal.yaml` — its generic entries read the
  same triple. Running `ol` standalone uses your `config/local.yaml` (or the
  shipped default); add the same triple entry there or rely on the shipped
  default.
- Verified end-to-end by `tests/test_e2e_pipeline_custom_endpoint.py`, which
  drives the real OPP→OL→ORF chain over a localhost OpenAI-compatible
  endpoint with no provider key and no FAKE_LLM.

---

## Step 3 (optional) — Verify the LLM path works

Skip this for the default `engine=agent` form (0 key). For the default form,
run the translate command with the plan/answers convention (e.g.
`OL_LLM_PLAN=/tmp/plan.jsonl OL_LLM_ANSWERS=/tmp/answers.jsonl ol translate-md ...`):
exit `4` + `pending=N` means the plan is ready for harness answers, re-run
after filling answers to reach exit `0`.

Run these commands from the repo root. Export the keys into your shell (or use
the `.env` auto-discovery described above), and point `--config` at the pool you
validated in Step 2.

### 3a. Quick smoke test (CLI, MD path)

```bash
cd "${OMNI_ROOT:-/mnt/d/贯维/Omni_Suite}"
.venv_ol/bin/python -m ol_cli translate-md \
    Omni_Localizer/tests/fixtures/sample.md \
    -c Omni_Localizer/config/local.yaml \
    -o /tmp/ol-smoke \
    -s en -t zh
```

Expected output (last line):

```
Translated: sample.md -> /tmp/ol-smoke/sample.md (en -> zh)
```

Should finish in **< 30 seconds** (real network round-trip to AMD/Zhipu).

### 3b. Quick smoke test (CLI, XLIFF path)

```bash
cd "${OMNI_ROOT:-/mnt/d/贯维/Omni_Suite}"
.venv_ol/bin/python -m ol_cli translate-xliff \
    Omni_Localizer/tests/fixtures/sample-xliff12.xlf \
    -c Omni_Localizer/config/local.yaml \
    -o /tmp/ol-smoke \
    -s en -t zh
```

Expected output (last line):

```
Translated: sample-xliff12.xlf -> /tmp/ol-smoke/sample-xliff12.xlf (en -> zh)
```

Same ~30s target.

### 3c. If you have the Haier DOCX converted to XLIFF (24-image stress test)

The full Haier DOCX (24 images, 9 paragraphs) is the committed fixture `scenarios/_fixtures/haier_ch2_zh.docx`. To convert it to XLIFF first:

```bash
# (Optional) Convert DOCX → XLIFF via OPP
cd "${OMNI_ROOT:-/mnt/d/贯维/Omni_Suite}"
.venv_ol/bin/python -m opp_cli extract "scenarios/_fixtures/haier_ch2_zh.docx" \
    -o /tmp/ol-haier-xliff
```

Then translate the XLIFF:

```bash
.venv_ol/bin/python -m ol_cli translate-xliff \
    /tmp/ol-haier-xliff/*.xlf \
    -c Omni_Localizer/config/local.yaml \
    -o /tmp/ol-smoke-haier \
    -s en -t zh
```

Expected: translated XLIFF with all 9 paragraphs + 24 image placeholders preserved. This is the smoke test the nightly suite exercises end-to-end (`tests/test_e2e_real_llm.py`).

---

## Common errors & fixes

| Symptom | Cause | Fix |
|---|---|---|
| `Environment variable 'AMD_API_KEY' / 'ZHIPU_API_KEY' not set` | `.env` not loaded (only relevant on `--engine llm`) | Check Step 1 — make sure the line has no leading space, no quote, the `=` is direct. On the default `engine=agent` form no key is needed. |
| `AuthenticationError: Invalid API key` (401/403) | Key typo / wrong project | Re-paste the key from the provider console, copying the full string verbatim. |
| `Model not found` (404) | Wrong model name | The canonical ids are `DeepSeek-V4.1-Flash` and `glm-4.7-flash`; if a provider rotates, update `config/local.yaml`. |
| `RateLimitError` (429) | Hit free-tier cap | Wait 60s and re-run; the Router retries down the priority chain. |
| Test `SKIPPED: no ... key` | `.env` not visible to pytest on the legacy `--engine llm` path | Confirm the file is at `Omni_Localizer/.env`. The `use_real_llm` fixture (`tests/test_e2e_real_llm.py`) reads it from there via `Path(__file__).resolve().parents[1] / "Omni_Localizer" / ".env"`. |
| `Error: --output-dir is required` | CLI requires `-o` flag | Add `-o /tmp/ol-smoke` (or any writable dir) to every `translate-md` / `translate-xliff` command. |
| CLI uses the wrong pool | Forgot `--config` flag | Add `-c Omni_Localizer/config/local.yaml` to every command. |
| exit `4` + `pending=N` | Default `engine=agent` awaiting harness answers | Fill the plan's `{req_id,text}` answers JSONL (`OL_LLM_ANSWERS`), then re-run the same command. |

---

## Confirmation checklist (tick all before saying "done")

Default `engine=agent` form (0 key):
- [ ] No product provider key is required; `engine=agent` runs with 0 key.
- [ ] `.venv_ol/bin/python -c "import ol_cli, ol_config, ol_pool; print('OK')"` prints `OK`.

Optional legacy `--engine llm` / `pin-llm` path only:
- [ ] `Omni_Localizer/.env` has a real value for at least one of `AMD_API_KEY` / `ZHIPU_API_KEY` (no quotes, no spaces). The pool has two providers; one working key translates, the other is a fallback.
- [ ] `pip install -e "Omni_Localizer/[llm]"` completed.
- [ ] `Omni_Localizer/config/local.yaml` exists (a copy of the canonical `default.yaml`) with the 2-provider pool and `${VAR}` env refs.
- [ ] `Omni_Localizer/.gitignore` ignores `config/local.yaml` (verified with `git check-ignore -v config/local.yaml`).
- [ ] `.venv_ol/bin/ol doctor -c Omni_Localizer/config/local.yaml` passes its 5 checks.
- [ ] Step 3a prints `Translated: sample.md -> ...`.
- [ ] Step 3b prints `Translated: sample-xliff12.xlf -> ...`.
- [ ] `git status` in `Omni_Localizer/` does NOT list `local.yaml` and does NOT show `.env` as modified.

---

## What's next (you don't do this; I do)

After setup, the nightly real-LLM runs are:
- **`make e2e`** — 19 tests in `tests/test_e2e_real_llm.py` (skips gracefully without keys on the legacy `--engine llm` path; the default `engine=agent` form needs 0 key).
- **`.github/workflows/validation.yml` nightly** — full validation library against the canonical pool secrets (`AMD_API_KEY` / `ZHIPU_API_KEY`) as the `pin-llm` comparison; keyed scenarios report `unconfigured` when a secret is absent, never a fake green. The 13 OL-driven scenarios gate on `requires_env_any` (an OR group over the two provider keys), so one working key configures them; with neither set they are `unconfigured` and run nothing (`scenarios/STANDARDS.md#env-gate-semantics`).
- **`.github/workflows/e2e-tests.yml` nightly-llm** — real-LLM E2E matrix (legacy `--engine llm` comparison).
