#!/usr/bin/env python3
"""
Basic checks for your service. Run them while your service and the mocks are running:

    python mocks/start_mocks.py        (terminal 1)
    python run.py                      (terminal 2, your service on http://localhost:8000)
    python checks/check_basics.py      (terminal 3)

These only confirm the basics and that your API matches the spec. Passing them
does not mean everything is done: we run a fuller set of checks after you submit,
covering things like invalid input, failures and edge cases.

Only the Python standard library is needed.
"""
import json
import sys
import urllib.error
import urllib.request
import uuid

APP = "http://127.0.0.1:8000"
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
# A comment is included so this also works if your service requires one for flagged expenses.
MANAGER = {"actor": "Kamal Silva", "role": "manager", "comment": "Receipt checked."}


def call(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(APP + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with OPENER.open(req, timeout=40) as resp:
            raw, status = resp.read(), resp.status
    except urllib.error.HTTPError as e:
        raw, status = e.read(), e.code
    try:
        return status, json.loads(raw) if raw else None
    except json.JSONDecodeError:
        return status, raw.decode(errors="replace")[:200]


def new_expense():
    return call("POST", "/expenses", {"employee_name": "Nimal Perera", "amount": 4500,
                                      "description": f"Taxi to client meeting, ref {uuid.uuid4().hex[:6]}"})


def main():
    try:
        OPENER.open(APP + "/expenses/ping", timeout=5)
    except urllib.error.HTTPError:
        pass  # any HTTP answer means the service is up
    except Exception:
        sys.exit("Could not reach your service on http://127.0.0.1:8000. Is it running?")

    results = []

    def check(name, fn):
        try:
            fn()
            results.append(True)
            print(f"  PASS  {name}")
        except AssertionError as e:
            results.append(False)
            print(f"  FAIL  {name}\n        -> {e}")

    def create_pending():
        status, exp = new_expense()
        assert status == 201, f"expected HTTP 201, got {status}: {exp}"
        assert isinstance(exp, dict) and "id" in exp, f"response should include an 'id': {exp}"
        assert exp.get("status") == "PENDING", f"status should be PENDING, got {exp.get('status')!r}"
        assert exp.get("policy_status") in ("OK", "FLAGGED", "NEEDS_REVIEW"), \
            f"policy_status should be OK, FLAGGED or NEEDS_REVIEW, got {exp.get('policy_status')!r}"

    def get_by_id():
        _, exp = new_expense()
        status, got = call("GET", f"/expenses/{exp['id']}")
        assert status == 200 and str(got.get("id")) == str(exp["id"]), f"GET returned {status}: {got}"

    def approve():
        _, exp = new_expense()
        status, body = call("POST", f"/expenses/{exp['id']}/approve", MANAGER)
        assert status == 200, f"approve returned {status}: {body}"
        assert body.get("status") == "APPROVED", f"status should be APPROVED, got {body.get('status')!r}"

    def no_reject_after_approve():
        _, exp = new_expense()
        call("POST", f"/expenses/{exp['id']}/approve", MANAGER)
        status, _ = call("POST", f"/expenses/{exp['id']}/reject", MANAGER)
        assert status == 409, f"rejecting an approved expense should return 409, got {status}"

    def audit():
        _, exp = new_expense()
        call("POST", f"/expenses/{exp['id']}/approve", MANAGER)
        status, entries = call("GET", f"/expenses/{exp['id']}/audit")
        assert status == 200 and isinstance(entries, list), f"audit should return a JSON list, got {status}: {entries}"
        actions = [e.get("action") for e in entries if isinstance(e, dict)]
        assert "CREATED" in actions and "APPROVED" in actions, f"expected CREATED and APPROVED, got {actions}"

    def validation():
        status, _ = call("POST", "/expenses", {"employee_name": "Nimal", "amount": -10, "description": "Taxi"})
        assert 400 <= status < 500, f"a negative amount should be rejected with a 4xx status, got {status}"

    print("Basic checks:")
    check("Create an expense (201, PENDING, policy_status set)", create_pending)
    check("Get an expense by id", get_by_id)
    check("Approve an expense", approve)
    check("Cannot reject an approved expense (409)", no_reject_after_approve)
    check("Audit log shows CREATED and APPROVED", audit)
    check("Negative amount is rejected", validation)
    print(f"\n{sum(results)} of {len(results)} basic checks passed.")


if __name__ == "__main__":
    main()
