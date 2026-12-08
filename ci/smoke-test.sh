#!/usr/bin/env bash
# End-to-end check of the running Compose stack, always through the gateway.
#   usage: ci/smoke-test.sh [base-url]      (default http://localhost:8010)
set -euo pipefail
U="${1:-http://localhost:8010}"
BODY=$(mktemp)
fail() { echo "FAIL: $*"; exit 1; }
status() {  # status <method> <path> [json-body]  -> prints the HTTP status (000 = no answer), body in $BODY
  curl -s -o "$BODY" -w '%{http_code}' -X "$1" "$U$2" ${3:+-H 'Content-Type: application/json' -d "$3"} || true
}
expect() {  # expect <status> <method> <path> [json-body]
  local code; code=$(status "$2" "$3" "${4:-}")
  [ "$code" = "$1" ] || fail "$2 $3 -> $code (expected $1): $(cat "$BODY")"
  echo "ok  $code $2 $3"
}
id_of() { sed -E 's/.*"id":([0-9]+).*/\1/' "$BODY"; }

for i in $(seq 1 60); do curl -fs "$U/api/loans" >/dev/null && break; sleep 2; done

expect 200 GET  /
grep -q 'API_BASE = "/api"' "$BODY" || fail "frontend page not served"
expect 200 GET  /health
expect 201 POST /api/equipment '{"name": "Smoke camera"}'
EID=$(id_of)
LOAN="{\"equipment_id\": $EID, \"date_from\": \"2031-01-10\", \"date_to\": \"2031-01-15\"}"
expect 201 POST /api/loans "$LOAN"                     # direct call: loan-service asks equipment-service
LID=$(id_of)
expect 404 POST /api/loans '{"equipment_id": 999999, "date_from": "2031-01-10", "date_to": "2031-01-15"}'
expect 409 POST /api/loans "{\"equipment_id\": $EID, \"date_from\": \"2031-01-12\", \"date_to\": \"2031-01-20\"}"
# loan.created travels through RabbitMQ to the equipment-service: the item is no longer free on those days
for i in $(seq 1 150); do status GET "/api/equipment/search?from=2031-01-12&to=2031-01-12" >/dev/null
  grep -Eq "\"id\":$EID[,}]" "$BODY" || break; sleep 0.2; done
grep -Eq "\"id\":$EID[,}]" "$BODY" && fail "loan.created did not reach the equipment-service"
echo "ok  search no longer offers the loaned item (event arrived)"
expect 409 DELETE "/api/equipment/$EID"                # direct call: the loan-service still has an active loan
expect 200 PATCH "/api/equipment/$EID" '{"name": "Smoke camera 2"}'
expect 200 POST "/api/loans/$LID/cancel"
expect 204 DELETE "/api/equipment/$EID"                # direct call: loan-service released the item
expect 404 GET "/api/loans/$LID"                       # ... and removed its loan history
expect 404 DELETE "/api/internal/equipment/$EID/loans" # the internal API is not reachable through the gateway
expect 200 GET  /api/docs/equipment
expect 200 GET  /api/docs/loans
expect 200 GET  /api/openapi/loans.json
expect 404 GET  /api/unknown
rm -f "$BODY"
echo "smoke test passed"
