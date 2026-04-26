#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Apply local Hermes-Agent patches (mify-claude + per-model ctx-length).

Idempotent: already-patched files are skipped. Handles both editable install
(source-only) and wheel install (two copies: source + site-packages).

Usage:
    python apply.py                # apply (idempotent)
    python apply.py --check-only   # report status without modifying files

Exit: 0 on success, 1 on failure.
"""
from __future__ import annotations

import os
import sys
import pathlib

HERMES_ROOT = pathlib.Path(
    os.environ.get("HERMES_AGENT_ROOT", os.path.expanduser("~/.hermes/hermes-agent"))
)


def discover_bases(root: pathlib.Path):
    """Return list of base dirs where hermes_cli/ and agent/ live.

    - root itself (editable install or pre-install source tree)
    - every venv/lib/python*/site-packages under root (wheel install)
    """
    bases = []
    if (root / "hermes_cli" / "config.py").is_file():
        bases.append(root)
    venv_lib = root / "venv" / "lib"
    if venv_lib.is_dir():
        for pydir in sorted(venv_lib.glob("python*")):
            sp = pydir / "site-packages"
            if (sp / "hermes_cli" / "config.py").is_file():
                bases.append(sp)
    return bases


# =============================================================================
# R1a: allow "headers" key in provider config (hermes_cli/config.py)
# =============================================================================
R1a_OLD = '''    _KNOWN_KEYS = {
        "name", "api", "url", "base_url", "api_key", "key_env",
        "api_mode", "transport", "model", "default_model", "models",
        "context_length", "rate_limit_delay",
    }'''

R1a_NEW = '''    _KNOWN_KEYS = {
        "name", "api", "url", "base_url", "api_key", "key_env",
        "api_mode", "transport", "model", "default_model", "models",
        "context_length", "rate_limit_delay", "headers",
    }'''

R1a_SENTINEL = '"context_length", "rate_limit_delay", "headers",'


# =============================================================================
# R1b: save headers dict in normalized provider entry (hermes_cli/config.py)
# =============================================================================
R1b_OLD = '''    rate_limit_delay = entry.get("rate_limit_delay")
    if isinstance(rate_limit_delay, (int, float)) and rate_limit_delay >= 0:
        normalized["rate_limit_delay"] = rate_limit_delay

    return normalized'''

R1b_NEW = '''    rate_limit_delay = entry.get("rate_limit_delay")
    if isinstance(rate_limit_delay, (int, float)) and rate_limit_delay >= 0:
        normalized["rate_limit_delay"] = rate_limit_delay

    # Custom HTTP headers for third-party gateways (patch 2026-04-26)
    headers = entry.get("headers")
    if isinstance(headers, dict) and headers:
        clean_headers = {
            str(k): str(v) for k, v in headers.items()
            if isinstance(k, str) and v is not None
        }
        if clean_headers:
            normalized["headers"] = clean_headers

    return normalized'''

R1b_SENTINEL = 'Custom HTTP headers for third-party gateways (patch 2026-04-26)'


# =============================================================================
# R1c: merge provider headers into Anthropic client (agent/anthropic_adapter.py)
# =============================================================================
R1c_OLD = '''    return _anthropic_sdk.Anthropic(**kwargs)


def build_anthropic_bedrock_client'''

R1c_NEW = '''    # Merge per-provider custom headers from user config (patch 2026-04-26)
    try:
        from hermes_cli.config import get_compatible_custom_providers
        _custom_providers = get_compatible_custom_providers()
        _extra_headers = None
        if normalized_base_url:
            _target = normalized_base_url.rstrip("/")
            for _p in _custom_providers:
                _p_base = (_p.get("base_url") or "").rstrip("/")
                if _p_base and _p_base == _target and isinstance(_p.get("headers"), dict):
                    _extra_headers = _p["headers"]
                    break
        if _extra_headers:
            _existing = kwargs.get("default_headers") or {}
            kwargs["default_headers"] = {**_existing, **_extra_headers}
    except Exception:
        pass  # never block client construction on header injection failure

    return _anthropic_sdk.Anthropic(**kwargs)


def build_anthropic_bedrock_client'''

R1c_SENTINEL = 'Merge per-provider custom headers from user config (patch 2026-04-26)'


# =============================================================================
# R2a: helper for per-model context_length (append to hermes_cli/config.py)
# =============================================================================
R2a_APPEND = '''


# Added in patch 2026-04-26 (provider-headers + per-model ctx-length)
def get_custom_model_context_length(
    base_url: str,
    model: str,
    config: Optional[Dict[str, Any]] = None,
) -> Optional[int]:
    """Look up explicit models.<model>.context_length under custom_providers.

    Matches the provider by base_url (rstripped of trailing slash). Returns
    None if no match, model absent, or context_length not a positive int.
    """
    if not base_url or not model:
        return None
    target = base_url.rstrip('/')
    try:
        providers = get_compatible_custom_providers(config)
    except Exception:
        return None
    for p in providers:
        if not isinstance(p, dict):
            continue
        p_base = (p.get('base_url') or '').rstrip('/')
        if not p_base or p_base != target:
            continue
        mdls = p.get('models')
        if not isinstance(mdls, dict):
            return None
        entry = mdls.get(model)
        if not isinstance(entry, dict):
            return None
        ctx = entry.get('context_length')
        if isinstance(ctx, int) and ctx > 0:
            return ctx
        try:
            v = int(ctx)
            if v > 0:
                return v
        except (TypeError, ValueError):
            pass
        return None
    return None
'''

R2a_SENTINEL = 'def get_custom_model_context_length('


# =============================================================================
# R2b: re-resolve per-model config ctx on switch (run_agent.py)
# =============================================================================
R2b_OLD = '''            new_context_length = get_model_context_length(
                self.model,
                base_url=self.base_url,
                api_key=self.api_key,
                provider=self.provider,
                config_context_length=getattr(self, "_config_context_length", None),
            )'''

R2b_NEW = '''            # Patch 2026-04-26: re-resolve per-model config ctx on switch
            _sw_config_ctx = getattr(self, "_config_context_length", None)
            try:
                from hermes_cli.config import get_custom_model_context_length
                _ms_ctx = get_custom_model_context_length(self.base_url or "", self.model)
                if isinstance(_ms_ctx, int) and _ms_ctx > 0:
                    _sw_config_ctx = _ms_ctx
            except Exception:
                pass
            new_context_length = get_model_context_length(
                self.model,
                base_url=self.base_url,
                api_key=self.api_key,
                provider=self.provider,
                config_context_length=_sw_config_ctx,
            )'''

R2b_SENTINEL = 'Patch 2026-04-26: re-resolve per-model config ctx on switch'


# =============================================================================
# R2c: /model UI honors config context_length (hermes_cli/model_switch.py)
# =============================================================================
R2c_OLD = '''        from agent.model_metadata import get_model_context_length
        ctx = get_model_context_length(
            model,
            base_url=base_url or "",
            api_key=api_key or "",
            provider=provider or None,
        )'''

R2c_NEW = '''        from agent.model_metadata import get_model_context_length
        # Patch 2026-04-26: honor config.yaml explicit context_length for /model UI
        _cfg_ctx = None
        try:
            from hermes_cli.config import get_custom_model_context_length
            _cfg_ctx = get_custom_model_context_length(base_url or "", model)
        except Exception:
            _cfg_ctx = None
        ctx = get_model_context_length(
            model,
            base_url=base_url or "",
            api_key=api_key or "",
            provider=provider or None,
            config_context_length=_cfg_ctx,
        )'''

R2c_SENTINEL = 'Patch 2026-04-26: honor config.yaml explicit context_length for /model UI'


# ---- Registry ---------------------------------------------------------------
PATCHES = [
    # (rel_path, kind, old, new, label, sentinel)
    ("hermes_cli/config.py",        "replace", R1a_OLD, R1a_NEW, "R1a _KNOWN_KEYS + headers",          R1a_SENTINEL),
    ("hermes_cli/config.py",        "replace", R1b_OLD, R1b_NEW, "R1b headers save block",             R1b_SENTINEL),
    ("agent/anthropic_adapter.py",  "replace", R1c_OLD, R1c_NEW, "R1c adapter header merge",           R1c_SENTINEL),
    ("hermes_cli/config.py",        "append",  "",      R2a_APPEND, "R2a ctx-helper (append)",         R2a_SENTINEL),
    ("run_agent.py",                "replace", R2b_OLD, R2b_NEW, "R2b switch-time re-resolve",         R2b_SENTINEL),
    ("hermes_cli/model_switch.py",  "replace", R2c_OLD, R2c_NEW, "R2c display honors config",          R2c_SENTINEL),
]


def process_base(bse: pathlib.Path, check_only: bool):
    applied = skipped = failed = 0
    print(f"== {bse} ==")
    for rel, kind, old, new, label, sentinel in PATCHES:
        fpath = bse / rel
        if not fpath.is_file():
            print(f"  [miss-file] {label}: {rel} not present")
            failed += 1
            continue
        t = fpath.read_text(encoding="utf-8")
        if sentinel in t:
            print(f"  [skip]      {label} (already patched)")
            skipped += 1
            continue
        if check_only:
            print(f"  [MISS]      {label}: sentinel absent")
            failed += 1
            continue
        if kind == "replace":
            c = t.count(old)
            if c == 0:
                print(f"  [fail]      {label}: anchor not found in {rel}")
                failed += 1
                continue
            if c > 1:
                print(f"  [fail]      {label}: anchor matched {c} times in {rel}")
                failed += 1
                continue
            fpath.write_text(t.replace(old, new), encoding="utf-8")
            print(f"  [ok]        {label}")
            applied += 1
        elif kind == "append":
            fpath.write_text(t + new, encoding="utf-8")
            print(f"  [ok]        {label} (appended)")
            applied += 1
    return applied, skipped, failed


def clear_pyc(bse: pathlib.Path):
    for sub in ("hermes_cli", "agent"):
        d = bse / sub / "__pycache__"
        if d.is_dir():
            for f in d.glob("*.pyc"):
                try:
                    f.unlink()
                except Exception:
                    pass
    root_cache = bse / "__pycache__"
    if root_cache.is_dir():
        for f in root_cache.glob("*.pyc"):
            try:
                f.unlink()
            except Exception:
                pass


def main() -> int:
    check_only = "--check-only" in sys.argv
    if not HERMES_ROOT.is_dir():
        print(f"ERROR: hermes-agent root not found at {HERMES_ROOT}", file=sys.stderr)
        print("Set HERMES_AGENT_ROOT env var to override.", file=sys.stderr)
        return 1
    bases = discover_bases(HERMES_ROOT)
    if not bases:
        print(f"ERROR: no patch-target dirs under {HERMES_ROOT}", file=sys.stderr)
        return 1

    ta = ts = tf = 0
    for bse in bases:
        a, s, f = process_base(bse, check_only)
        ta += a
        ts += s
        tf += f
        if a > 0 and not check_only:
            clear_pyc(bse)

    print()
    print(f"SUMMARY: applied={ta}, skipped={ts}, failed={tf}")
    if tf:
        print("RESULT: SOME_PATCHES_FAILED")
        return 1
    print("RESULT: ALL_PATCHES_PRESENT")
    return 0


if __name__ == "__main__":
    sys.exit(main())
