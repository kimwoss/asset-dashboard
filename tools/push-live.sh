#!/usr/bin/env bash
# Retry transient publication failures and one ambiguous HTTP 403; reuse the generated commit.
set -euo pipefail
remote=${1:?Usage: push-live.sh remote-name}
push_log=$(mktemp)
trap 'rm -f "$push_log"' EXIT
ambiguous_403_retried=0

for attempt in 1 2 3; do
  if git push -q -f "$remote" HEAD:refs/heads/live-data >"$push_log" 2>&1; then
    cat "$push_log"
    echo "live-data branch published (attempt $attempt)"
    exit 0
  else
    status=$?
  fi
  cat "$push_log"
  # Explicit authentication/permission/policy denials are permanent, even with a 403.
  # A bare Git HTTP 403 has also occurred once between successful runs; retry it
  # only once, without changing credentials or repository permissions.
  delay=
  if [ "$attempt" -lt 3 ] && ! grep -Eqi \
    'Authentication failed|Permission denied|Write access .*not granted|access denied|not authorized|Resource not accessible|protected branch|repository rule|GH006|GH013|Repository not found|Invalid username or token|error: 401' "$push_log"; then
    if [ "$ambiguous_403_retried" -eq 0 ] && grep -Eqi \
      'The requested URL returned error: 403[[:space:]]*$' "$push_log"; then
      ambiguous_403_retried=1
      delay=20
    elif grep -Eqi \
      'Internal Server Error|Bad Gateway|Service Unavailable|Gateway Timeout|HTTP 5[0-9]{2}|error: 5[0-9]{2}|timed out|Connection reset|Could not resolve host|Failed to connect' "$push_log"; then
      delay=$((attempt * 10))
    fi
  fi
  if [ -z "$delay" ]; then
    echo "::error::live-data publication failed after $attempt attempt(s)."
    exit "$status"
  fi
  echo "::warning::Potentially temporary publication failure; retrying in ${delay}s ($attempt/3)."
  sleep "$delay"
done
