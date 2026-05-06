# hermes-patches

Local patches for [NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent) adding:

1. **Custom HTTP headers per provider** — so third-party Anthropic-compatible gateways that require a routing header (e.g. `X-Model-Provider-Id: ppio` on Xiaomi's `mify` gateway) work through `api_mode: anthropic_messages`.
2. **Per-model `context_length` honored on model switch** — so `providers.<name>.models.<model>.context_length` in `config.yaml` is actually read when switching into that model, not only at startup.

Target hermes-agent: v0.11.0 (verified against commit `e5647d78`). Other versions may have shifted anchor lines; if `apply.py` reports `anchor not found`, update the `R*_OLD` strings to match current upstream.

## Daily workflow

```bash
# 1. Official upgrade (Hermes pulls NousResearch/hermes-agent and reinstalls).
hermes update

# 2. Re-apply patches (idempotent — already-patched files are skipped).
cd ~/.hermes/patches
git pull                            # in case the patch recipe itself has updates
python3 apply.py

# 3. Verify everything is in place.
bash check.sh

# 4. Restart hermes so its Python interpreter reloads the patched modules.
```

`apply.py` is idempotent: running it twice is a no-op on the second run. `check.sh` is read-only and safe to run at any time.

## Files

| File | Purpose |
|---|---|
| `apply.py` | Idempotent patch applier. Auto-discovers both the source tree (`~/.hermes/hermes-agent/`) and any site-packages copies under the venv (`…/venv/lib/python*/site-packages`). |
| `check.sh` | Sentinel-based health check. Exits 0 iff all 6 patches are present in every discovered base. |
| `README.md` | This file. |

Override the install root with `HERMES_AGENT_ROOT=/path/to/hermes-agent` before running either tool.

## The six patches

| ID | Target file | What it does |
|---|---|---|
| R1a | `hermes_cli/config.py` | Add `"headers"` to `_KNOWN_KEYS` so provider config no longer discards it with a warning. |
| R1b | `hermes_cli/config.py` | Save the cleaned `headers` dict into the normalized provider entry. |
| R1c | `agent/anthropic_adapter.py` | In `build_anthropic_client`, look up the matching provider by `base_url` and merge its `headers` into `kwargs["default_headers"]`. |
| R2a | `hermes_cli/config.py` | Append new helper `get_custom_model_context_length(base_url, model)`. |
| R2b | `run_agent.py` | In the switch-model branch, re-resolve per-model config ctx via the helper before calling `get_model_context_length`. |
| R2c | `hermes_cli/model_switch.py` | In `resolve_display_context_length`, pass `config_context_length` from the helper so the `/model` UI shows the real configured value. |

Each patch has a unique sentinel (a distinctive comment or snippet) used by both `apply.py` (to skip already-patched files) and `check.sh` (to verify).

## Why two patch layers?

- **R1\*** fix HTTP header injection — without them, the mify gateway returns `400 "Not supported model"` because it can't route `pa/claude-*` model names without the `X-Model-Provider-Id` header.
- **R2\*** fix context-length detection — without them, switching to a model declared with `context_length: 1000000` in `config.yaml` still reports 128K tokens, because Hermes only reads the config once at startup for the initially-active provider.

The two layers are independent; R1 works on its own, and so does R2. They were discovered and patched together for the mify-claude provider but apply equally to any third-party custom provider.

## Required config.yaml changes

For the mify-claude provider to actually work after R1c, `config.yaml` must declare both `headers` and `models[].context_length`, e.g.:

```yaml
custom_providers:
- name: mify-claude
  base_url: http://model.mify.ai.srv/anthropic
  api_key: sk-xxxxxxxx
  api_mode: anthropic_messages
  headers:
    X-Model-Provider-Id: ppio
  models:
    pa/claude-sonnet-4-6:
      context_length: 1000000
    pa/claude-opus-4-7:
      context_length: 1024000
```

## Rollback

The first time patches were applied, a one-time backup was written next to each edited file:

```
~/.hermes/hermes-agent/hermes_cli/config.py.bak-2026-04-26
~/.hermes/hermes-agent/agent/anthropic_adapter.py.bak-2026-04-26
~/.hermes/hermes-agent/venv/lib/python3.12/site-packages/hermes_cli/config.py.bak-2026-04-26
~/.hermes/hermes-agent/venv/lib/python3.12/site-packages/agent/anthropic_adapter.py.bak-2026-04-26
```

To roll back R1\* manually:

```bash
for f in $(find ~/.hermes/hermes-agent -name '*.bak-2026-04-26'); do
  cp -p "$f" "${f%.bak-2026-04-26}"
done
find ~/.hermes/hermes-agent -name __pycache__ -type d -exec rm -rf {} +
# restart hermes
```

**Note:** R2b and R2c on `run_agent.py` and `model_switch.py` did not get separate backups. If you need to revert them independently, use `git diff` against the upstream hermes-agent commit and invert the hunks manually, or simply reinstall hermes (which regenerates those files from the upstream tree).

## Extended lessons & experience

See **`EXPERIENCE.md`** for the full knowledge base:

- `api_mode` 四态全景（chat_completions / anthropic_messages / codex_responses / bedrock_converse）
- **2026-05-06 · Azure gpt-5.5 / o3 / o4-mini Responses API 适配**（纯 config，不需打 patch）
- Picker `(base_url, api_key)` 去重陷阱 + `:80` 端口绕法
- 通用排障脚手架（curl 裸调二分、dump 对比、grep endpoint 统计）
- Windows cmd → WSL bash 跨 shell 陷阱
- Upstream 升级响应流程

README.md 覆盖操作手册 / patch 列表；EXPERIENCE.md 覆盖方法论 / 经验 / 架构理解。

## License

Patches are offered under the same MIT license as hermes-agent.
