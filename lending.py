#!/usr/bin/env python3
"""Command-line client for the Equipment Lending API.

Usage: lending.py COMMAND [OPTIONS]

Commands:
  equipment list
  equipment add --name NAME --description TEXT
  equipment update ID [--name NAME] [--description TEXT]
  equipment remove ID
  loan list
  loan create --equipment ID --from DATE --to DATE [--borrower NAME]
  loan change ID [--from DATE] [--to DATE] [--borrower NAME]
  loan cancel ID
  equipment search --from DATE --to DATE

The API URL defaults to the gateway, http://localhost:8010/api (override with LENDING_API_URL).
"""
import argparse
import json
import os
import sys

import httpx

API = os.getenv("LENDING_API_URL", "http://localhost:8010/api")


def call(method, path, **kw):
    try:
        r = httpx.request(method, API + path, timeout=10, **kw)
    except httpx.HTTPError as e:
        sys.exit(f"Cannot reach API at {API}: {e}")
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail")
        except ValueError:
            detail = r.text
        sys.exit(f"Error {r.status_code}: {detail}")
    if r.status_code != 204:
        print(json.dumps(r.json(), indent=2))


def drop_none(d):
    return {k: v for k, v in d.items() if v is not None}


def main(argv=None):
    p = argparse.ArgumentParser(prog="lending.py", description=__doc__.split("\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    top = p.add_subparsers(dest="noun", required=True)

    eq = top.add_parser("equipment").add_subparsers(dest="verb", required=True)
    eq.add_parser("list")
    a = eq.add_parser("add"); a.add_argument("--name", required=True); a.add_argument("--description", default="")
    u = eq.add_parser("update"); u.add_argument("id", type=int); u.add_argument("--name"); u.add_argument("--description")
    r = eq.add_parser("remove"); r.add_argument("id", type=int)
    s = eq.add_parser("search"); s.add_argument("--from", dest="date_from", required=True); s.add_argument("--to", dest="date_to", required=True)

    ln = top.add_parser("loan").add_subparsers(dest="verb", required=True)
    ln.add_parser("list")
    c = ln.add_parser("create"); c.add_argument("--equipment", type=int, required=True)
    c.add_argument("--from", dest="date_from", required=True); c.add_argument("--to", dest="date_to", required=True)
    c.add_argument("--borrower", default="")
    ch = ln.add_parser("change"); ch.add_argument("id", type=int)
    ch.add_argument("--from", dest="date_from"); ch.add_argument("--to", dest="date_to"); ch.add_argument("--borrower")
    cc = ln.add_parser("cancel"); cc.add_argument("id", type=int)

    x = p.parse_args(argv)
    if x.noun == "equipment":
        if x.verb == "list":     call("GET", "/equipment")
        elif x.verb == "add":    call("POST", "/equipment", json={"name": x.name, "description": x.description})
        elif x.verb == "update": call("PATCH", f"/equipment/{x.id}", json=drop_none({"name": x.name, "description": x.description}))
        elif x.verb == "remove": call("DELETE", f"/equipment/{x.id}"); print(f"Equipment {x.id} removed")
        elif x.verb == "search": call("GET", "/equipment/search", params={"from": x.date_from, "to": x.date_to})
    else:
        if x.verb == "list":     call("GET", "/loans")
        elif x.verb == "create": call("POST", "/loans", json={"equipment_id": x.equipment, "borrower": x.borrower,
                                                                "date_from": x.date_from, "date_to": x.date_to})
        elif x.verb == "change": call("PATCH", f"/loans/{x.id}", json=drop_none({"date_from": x.date_from, "date_to": x.date_to, "borrower": x.borrower}))
        elif x.verb == "cancel": call("POST", f"/loans/{x.id}/cancel")


if __name__ == "__main__":
    main()
