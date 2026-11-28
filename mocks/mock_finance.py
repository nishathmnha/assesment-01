#!/usr/bin/env python3
"""
Mock finance system, for Part C (finance integration) of this assessment.

Like many real external systems, it is unreliable: some requests fail. Your
service has to cope with that without ever paying the same expense twice.

Run:  python mocks/mock_finance.py         (listens on http://localhost:8200)

API
---
POST /payments
    Headers:  Content-Type: application/json
              Idempotency-Key: <string>      (optional, see below)
    Body:     {"reference": "<your expense id>",
               "payee": "<employee name>",
               "amount_minor": <amount in cents, integer, e.g. LKR 1,250.50 -> 125050>,
               "currency": "LKR"}
    Returns:  201 {"payment_id": "pay_...", "status": "RECEIVED", ...}   payment created
              200 {...same payment...}   a request with this Idempotency-Key was already processed
              400 {"error": "..."}       invalid request, do not retry
              500 / 503                  temporary failure, safe to retry
              429                        too many requests: wait for Retry-After seconds

    Idempotency-Key: if you send the same key again, the finance system returns
    the original payment instead of creating a new one.

    Note: a 500 does not always mean nothing happened. Sometimes the payment is
    recorded and only the response fails, just like real systems.

GET /payments?reference=<expense id>
    Lists payments recorded for that reference.

Failures
--------
By default (random mode) some requests fail at random. To force specific
behaviour while you test, queue outcomes (used in order):
    POST http://localhost:8200/__control/queue
    {"responses": ["fail", "record_then_fail", "ok"]}
        fail              -> 503, nothing recorded
        record_then_fail  -> payment IS recorded, but the response is a 500
        rate_limited      -> 429 with a Retry-After header (seconds), nothing recorded
        slow              -> waits 2 seconds, then normal behaviour
        ok                -> normal behaviour

    POST /__control/reset     clears the queue and all recorded payments

Only the Python standard library is needed to run this file.
"""
import argparse
import json
import random
import threading
import time
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

STATE = {"queue": [], "payments": [], "by_key": {}, "random": True}
LOCK = threading.Lock()
RANDOM_WEIGHTS = [("ok", 70), ("fail", 20), ("record_then_fail", 10)]


def _next_mode():
    with LOCK:
        if STATE["queue"]:
            return STATE["queue"].pop(0)
    if STATE["random"]:
        names, weights = zip(*RANDOM_WEIGHTS)
        return random.choices(names, weights=weights)[0]
    return "ok"


def _validate(data):
    if not isinstance(data, dict):
        return "Body must be a JSON object."
    for field in ("reference", "payee"):
        if not isinstance(data.get(field), str) or not data[field].strip():
            return f"'{field}' is required and must be a non-empty string."
    amount = data.get("amount_minor")
    if isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0:
        return "'amount_minor' is required and must be a positive integer (amount in cents)."
    if data.get("currency") != "LKR":
        return "'currency' must be 'LKR'."
    return None


class Handler(BaseHTTPRequestHandler):
    server_version = "MockFinance/1.0"

    def log_message(self, fmt, *args):
        if not self.server.quiet:
            super().log_message(fmt, *args)

    def _send(self, status, payload, extra_headers=None):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            return json.loads(raw or b"{}")
        except json.JSONDecodeError:
            return None

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/payments":
            ref = parse_qs(url.query).get("reference", [None])[0]
            with LOCK:
                items = [p for p in STATE["payments"] if ref is None or p["reference"] == ref]
            self._send(200, {"payments": items, "count": len(items)})
        elif url.path in ("/", "/health"):
            self._send(200, {"status": "ok", "service": "mock finance system"})
        else:
            self._send(404, {"error": "Not found"})

    def do_POST(self):
        path = urlparse(self.path).path
        data = self._read_json()
        if path == "/__control/queue":
            responses = (data or {}).get("responses")
            valid = {"ok", "fail", "record_then_fail", "rate_limited", "slow"}
            if not isinstance(responses, list) or not all(r in valid for r in responses):
                return self._send(400, {"error": f"responses must be a list using: {sorted(valid)}"})
            with LOCK:
                STATE["queue"].extend(responses)
            return self._send(200, {"queued": len(STATE["queue"])})
        if path == "/__control/reset":
            with LOCK:
                STATE["queue"].clear()
                STATE["payments"].clear()
                STATE["by_key"].clear()
            return self._send(200, {"reset": True})
        if path != "/payments":
            return self._send(404, {"error": "Not found"})

        if data is None:
            return self._send(400, {"error": "Body must be valid JSON."})
        problem = _validate(data)
        if problem:
            return self._send(400, {"error": problem})

        mode = _next_mode()
        if mode == "fail":
            return self._send(503, {"error": "Finance system temporarily unavailable. Please retry."})
        if mode == "rate_limited":
            return self._send(429, {"error": "Too many requests. Retry after the time in Retry-After."},
                              {"Retry-After": "2"})
        if mode == "slow":
            time.sleep(2)

        key = self.headers.get("Idempotency-Key")
        with LOCK:
            existing = STATE["by_key"].get(key) if key else None
            if existing is None:
                payment = {
                    "payment_id": "pay_" + uuid.uuid4().hex[:12],
                    "status": "RECEIVED",
                    "reference": data["reference"],
                    "payee": data["payee"],
                    "amount_minor": data["amount_minor"],
                    "currency": data["currency"],
                    "received_at": datetime.now(timezone.utc).isoformat(),
                }
                STATE["payments"].append(payment)
                if key:
                    STATE["by_key"][key] = payment
        if mode == "record_then_fail":
            return self._send(500, {"error": "Internal error. The request may or may not have been processed."})
        if existing is not None:
            return self._send(200, existing, {"Idempotent-Replayed": "true"})
        return self._send(201, payment)


def main():
    parser = argparse.ArgumentParser(description="Mock finance system")
    parser.add_argument("--port", type=int, default=8200)
    parser.add_argument("--deterministic", action="store_true",
                        help="Never fail unless failures are queued (used by reviewers).")
    parser.add_argument("--quiet", action="store_true", help="Do not log each request.")
    args = parser.parse_args()
    STATE["random"] = not args.deterministic
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.quiet = args.quiet
    mode = "deterministic" if args.deterministic else "random"
    print(f"Mock finance system running on http://localhost:{args.port} ({mode} mode). Ctrl+C to stop.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
