#!/usr/bin/env bash
# End-to-end check of the running Compose stack, always through the gateway.
#   usage: ci/smoke-test.sh [base-url]      (default http://localhost:8010)
set -euo pipefail
U="${1:-http://localhost:8010}"
fail() { echo "FAIL: $*"; exit 1; }
expect() {  # expect <status> <method> <path> [json-body]
  local code
  code=$(curl -s -o /tmp/smoke-body -w '%{http_code}' -X "$2" "$U$3" \
         ${4:+-H 'Content-Type: application/json' -d "$4"})
  [ "$code" = "$1" ] || fail "$2 $3 -> $code (expected $1): $(cat /tmp/smoke-body)"
  echo "ok  $code $2 $3"
}

for i in $(seq 1 60); do curl -fs "$U/api/loans" >/dev/null && break; sleep 2; done

expect 200 GET  /
grep -q 'API_BASE = "/api"' /tmp/smoke-body || fail "frontend page not served"
expect 200 GET  /health
expect 201 POST /api/equipment '{"name": "Smoke camera"}'
EID=$(sed -E 's/.*"id":([0-9]+).*/\1/' /tmp/smoke-body)
expect 201 POST /api/loans "{\"equipment_id\": $EID, \"date_from\": \"2031-01-10\", \"date_to\": \"2031-01-15\"}"
LID=$(sed -E 's/.*"id":([0-9]+).*/\1/' /tmp/smoke-body)
expect 409 POST /api/loans "{\"equipment_id\": $EID, \"date_from\": \"2031-01-12\", \"date_to\": \"2031-01-20\"}"
expect 409 DELETE "/api/equipment/$EID"            # equipment-service sees loan-service's data (shared DB)
expect 200 POST "/api/loans/$LID/cancel"
expect 204 DELETE "/api/equipment/$EID"
expect 200 GET  /api/docs/equipment
expect 200 GET  /api/docs/loans
expect 200 GET  /api/openapi/loans.json
expect 404 GET  /api/unknown
echo "smoke test passed"
