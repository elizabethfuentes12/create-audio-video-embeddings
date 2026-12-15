#!/usr/bin/env bash
# Fails if staged changes (or, with --all, the tracked tree) contain AWS account IDs or credentials.
set -euo pipefail
PATTERN='(^|[^0-9A-Za-z/+.])[0-9]{12}([^0-9A-Za-z/+.]|$)|AKIA[0-9A-Z]{16}|ASIA[0-9A-Z]{16}|BEGIN [A-Z ]*PRIVATE KEY|arn:aws:[a-z0-9-]*:[a-z0-9-]*:[0-9]{12}'
if [ "${1:-}" = "--all" ]; then
  hits=$(git grep -n -I -E "$PATTERN" || true)
else
  hits=$(git diff --cached -U0 | grep -E '^\+[^+]' | grep -E "$PATTERN" || true)
fi
if [ -n "$hits" ]; then
  echo "Possible account ID or credential found (output masked):" >&2
  echo "$hits" | sed -E 's/[0-9]{8}([0-9]{4})/********\1/g' | cut -c1-160 >&2
  exit 1
fi
echo "check-no-secrets: clean"
