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
eventually() {  # like expect, but retries for up to 30 s: the other service's copy is updated by an event
  local code i
  for i in $(seq 1 150); do
    code=$(status "$2" "$3" "${4:-}"); [ "$code" = "$1" ] && { echo "ok  $code $2 $3  (after event, try $i)"; return; }
    sleep 0.2
  done
  fail "$2 $3 -> $code (expected $1 within 30 s): $(cat "$BODY")"
}
id_of() { sed -E 's/.*"id":([0-9]+).*/\1/' "$BODY"; }

for i in $(seq 1 60); do curl -fs "$U/api/loans" >/dev/null && break; sleep 2; done

expect 200 GET  /
grep -q 'API_BASE = "/api"' "$BODY" || fail "frontend page not served"
expect 200 GET  /health
expect 201 POST /api/equipment '{"name": "Smoke camera"}'
EID=$(id_of)
LOAN="{\"equipment_id\": $EID, \"date_from\": \"2031-01-10\", \"date_to\": \"2031-01-15\"}"
eventually 201 POST /api/loans "$LOAN"                 # equipment.created reached the loan-service
LID=$(id_of)
grep -q '"equipment_name":"Smoke camera"' "$BODY" || fail "loan does not show the copied equipment name"
expect 409 POST /api/loans "{\"equipment_id\": $EID, \"date_from\": \"2031-01-12\", \"date_to\": \"2031-01-20\"}"
# loan.created reached the equipment-service: the item is no longer free on those days
for i in $(seq 1 150); do status GET "/api/equipment/search?from=2031-01-12&to=2031-01-12" >/dev/null
  grep -Eq "\"id\":$EID[,}]" "$BODY" || break; sleep 0.2; done
grep -Eq "\"id\":$EID[,}]" "$BODY" && fail "loan.created did not reach the equipment-service"
echo "ok  search no longer offers the loaned item"
expect 409 DELETE "/api/equipment/$EID"
expect 200 PATCH "/api/equipment/$EID" '{"name": "Smoke camera 2"}'
for i in $(seq 1 150); do status GET "/api/loans/$LID" >/dev/null; grep -q 'Smoke camera 2' "$BODY" && break; sleep 0.2; done
grep -q '"equipment_name":"Smoke camera 2"' "$BODY" || fail "equipment.updated did not reach the loan-service"
echo "ok  loan shows the renamed equipment"
expect 200 POST "/api/loans/$LID/cancel"
eventually 204 DELETE "/api/equipment/$EID"             # loan.cancelled reached the equipment-service
eventually 404 GET "/api/loans/$LID"                    # equipment.deleted: loan history removed
expect 200 GET  /api/docs/equipment
expect 200 GET  /api/docs/loans
expect 200 GET  /api/openapi/loans.json
expect 404 GET  /api/unknown
rm -f "$BODY"
echo "smoke test passed"
