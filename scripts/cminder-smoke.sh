#!/usr/bin/env bash
# Smoke test for the read-only corpusminder agent key: /api/me plus one search.
# Needs CM_AGENT_URL and CM_AGENT_API_KEY in the environment. Never prints the key.
set -u
for v in CM_AGENT_URL CM_AGENT_API_KEY; do
  if [ -z "${!v:-}" ]; then echo "error: $v is not set" >&2; exit 2; fi
done
call() {  # $1 = path; prints body, returns non-zero on failure
  local out code
  out="$(mktemp)"
  code="$(curl -s -o "$out" -w '%{http_code}' --max-time 30 \
    -H "Authorization: Bearer $CM_AGENT_API_KEY" "$CM_AGENT_URL$1")" || code=000
  case "$code" in
    200) cat "$out"; rm -f "$out" ;;
    401) rm -f "$out"; echo "error: 401 unauthorized (key missing, wrong or revoked)" >&2; return 1 ;;
    000) rm -f "$out"; echo "error: could not reach CM_AGENT_URL" >&2; return 1 ;;
    *)   rm -f "$out"; echo "error: HTTP $code from $1" >&2; return 1 ;;
  esac
}
me="$(call /api/me)" || exit 1
echo "me: $me"
res="$(call "/api/v1/search?q=harvest")" || exit 1
echo "search ok (${#res} bytes)"
