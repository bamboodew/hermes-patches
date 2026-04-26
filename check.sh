#!/usr/bin/env bash
# Verify all hermes-agent patches are in place.
# Exits 0 if every sentinel is found in every target file, 1 otherwise.
set -u

HERMES_ROOT="${HERMES_AGENT_ROOT:-$HOME/.hermes/hermes-agent}"

if [ ! -d "$HERMES_ROOT" ]; then
  echo "ERROR: hermes-agent root not found at $HERMES_ROOT" >&2
  exit 1
fi

BASES=()
[ -f "$HERMES_ROOT/hermes_cli/config.py" ] && BASES+=("$HERMES_ROOT")
for sp in "$HERMES_ROOT"/venv/lib/python*/site-packages; do
  [ -f "$sp/hermes_cli/config.py" ] && BASES+=("$sp")
done
if [ ${#BASES[@]} -eq 0 ]; then
  echo "ERROR: no patch-target dirs under $HERMES_ROOT" >&2
  exit 1
fi

# Each line: file<TAB>sentinel<TAB>label
# (TAB-separated so sentinels can contain any char except tab/newline)
CHECKS=$'hermes_cli/config.py\t"context_length", "rate_limit_delay", "headers",\tR1a _KNOWN_KEYS + headers\nhermes_cli/config.py\tCustom HTTP headers for third-party gateways (patch 2026-04-26)\tR1b headers save block\nagent/anthropic_adapter.py\tMerge per-provider custom headers from user config (patch 2026-04-26)\tR1c adapter header merge\nhermes_cli/config.py\tdef get_custom_model_context_length(\tR2a ctx-helper defined\nrun_agent.py\tPatch 2026-04-26: re-resolve per-model config ctx on switch\tR2b switch-time re-resolve\nhermes_cli/model_switch.py\tPatch 2026-04-26: honor config.yaml explicit context_length for /model UI\tR2c display honors config'

pass=0
fail=0
for base in "${BASES[@]}"; do
  echo "== $base =="
  while IFS=$'\t' read -r file sentinel label; do
    [ -z "$file" ] && continue
    path="$base/$file"
    if [ ! -f "$path" ]; then
      printf "  %-11s %s (%s)\n" "[MISS-FILE]" "$label" "$file"
      fail=$((fail+1))
      continue
    fi
    if grep -qF -- "$sentinel" "$path"; then
      printf "  %-11s %s\n" "[OK]" "$label"
      pass=$((pass+1))
    else
      printf "  %-11s %s (%s)\n" "[MISS]" "$label" "$file"
      fail=$((fail+1))
    fi
  done <<< "$CHECKS"
done

echo
echo "RESULT: $pass passed, $fail missing"
if [ "$fail" = "0" ]; then
  echo "ALL_PATCHES_PRESENT"
  exit 0
else
  echo "SOME_PATCHES_MISSING"
  exit 1
fi
