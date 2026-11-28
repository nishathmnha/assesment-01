#!/usr/bin/env python3
"""
Mock of the Claude Messages API (POST /v1/messages), for this assessment.

It behaves like the real API from the point of view of your code, but it does
NOT read your prompt or the policy. It returns scripted answers so you can test
how your service handles both good and bad AI responses.

Run:  python mocks/mock_llm.py            (listens on http://localhost:8100)

Point your service at it with:
    ANTHROPIC_BASE_URL=http://localhost:8100
    ANTHROPIC_API_KEY=mock-key            (any value works)

The official `anthropic` Python SDK reads ANTHROPIC_BASE_URL automatically.

By default (random mode) most answers are valid, but some are deliberately
broken: unusable text, an unexpected value, a missing field, or a server error.
Your service must cope with all of them.

To force specific answers while you test, queue them (used in order):
    POST http://localhost:8100/__control/queue
    {"responses": ["ok", "flag", "malformed", "bad_value", "missing_field", "error"]}

    POST /__control/reset     clears the queue and the call log
    GET  /__control/calls     shows how many calls were made and the last prompt

Only the Python standard library is needed to run this file.
"""
import argparse
import json
import random
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TEXT = {
    "ok": '{"decision": "OK", "reason": "No policy issues found."}',
    "flag": '{"decision": "FLAG", "reason": "Alcohol is not reimbursable under the expense policy."}',
    "malformed": "Sure! This expense looks reasonable to me overall.",
    "bad_value": '{"decision": "MAYBE", "reason": "Not sure about this one."}',
    "missing_field": '{"reason": "Looks fine."}',
}
ERRORS = {
    "error": (500, "api_error", "Internal server error"),
    "overloaded": (529, "overloaded_error", "Overloaded"),
}
RANDOM_WEIGHTS = [("ok", 60), ("flag", 15), ("malformed", 8), ("bad_value", 6),
                  ("missing_field", 5), ("error", 6)]

STATE = {"queue": [], "calls": [], "random": True}
LOCK = threading.Lock()


def _text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
        return "\n".join(parts)
    return ""


def _next_mode():
    with LOCK:
        if STATE["queue"]:
            return STATE["queue"].pop(0)
    if STATE["random"]:
        names, weights = zip(*RANDOM_WEIGHTS)
        return random.choices(names, weights=weights)[0]
    return "ok"


class Handler(BaseHTTPRequestHandler):
    server_version = "MockClaudeAPI/1.0"

    def log_message(self, fmt, *args):
        if not self.server.quiet:
            super().log_message(fmt, *args)

    def _send(self, status, payload):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("request-id", "req_mock_" + uuid.uuid4().hex[:16])
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            return json.loads(raw or b"{}")
        except json.JSONDecodeError:
            return None

    def _invalid(self, message):
        self._send(400, {"type": "error",
                         "error": {"type": "invalid_request_error", "message": message}})

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/__control/calls":
            with LOCK:
                calls = list(STATE["calls"])
            self._send(200, {"count": len(calls),
                             "last_prompt": calls[-1] if calls else None,
                             "prompts": calls})
        elif path in ("/", "/health"):
            self._send(200, {"status": "ok", "service": "mock Claude Messages API"})
        else:
            self._send(404, {"type": "error",
                             "error": {"type": "not_found_error", "message": "Not found"}})

    def do_POST(self):
        path = self.path.split("?")[0]
        data = self._read_json()
        if path == "/__control/queue":
            responses = (data or {}).get("responses")
            valid = set(TEXT) | set(ERRORS)
            if not isinstance(responses, list) or not all(r in valid for r in responses):
                return self._send(400, {"error": f"responses must be a list using: {sorted(valid)}"})
            with LOCK:
                STATE["queue"].extend(responses)
            return self._send(200, {"queued": len(STATE["queue"])})
        if path == "/__control/reset":
            with LOCK:
                STATE["queue"].clear()
                STATE["calls"].clear()
            return self._send(200, {"reset": True})
        if path != "/v1/messages":
            return self._send(404, {"type": "error",
                                    "error": {"type": "not_found_error", "message": "Not found"}})

        # Basic validation, like the real API.
        if data is None:
            return self._invalid("Request body must be valid JSON.")
        if not isinstance(data.get("model"), str) or not data["model"]:
            return self._invalid("model: field required")
        if not isinstance(data.get("max_tokens"), int) or data["max_tokens"] < 1:
            return self._invalid("max_tokens: field required (positive integer)")
        messages = data.get("messages")
        if not isinstance(messages, list) or not messages:
            return self._invalid("messages: field required (non-empty list)")

        prompt = "\n".join(filter(None, [_text_of(data.get("system"))] +
                                  [_text_of(m.get("content")) for m in messages if isinstance(m, dict)]))
        with LOCK:
            STATE["calls"].append(prompt)

        mode = _next_mode()
        if mode in ERRORS:
            status, etype, msg = ERRORS[mode]
            return self._send(status, {"type": "error", "error": {"type": etype, "message": msg}})
        text = TEXT[mode]
        self._send(200, {
            "id": "msg_mock_" + uuid.uuid4().hex[:20],
            "type": "message",
            "role": "assistant",
            "model": data["model"],
            "content": [{"type": "text", "text": text}],
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "usage": {"input_tokens": max(1, len(prompt) // 4), "output_tokens": max(1, len(text) // 4)},
        })


def main():
    parser = argparse.ArgumentParser(description="Mock Claude Messages API")
    parser.add_argument("--port", type=int, default=8100)
    parser.add_argument("--deterministic", action="store_true",
                        help="Always answer 'ok' unless answers are queued (used by reviewers).")
    parser.add_argument("--quiet", action="store_true", help="Do not log each request.")
    args = parser.parse_args()
    STATE["random"] = not args.deterministic
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.quiet = args.quiet
    mode = "deterministic" if args.deterministic else "random"
    print(f"Mock Claude API running on http://localhost:{args.port} ({mode} mode). Ctrl+C to stop.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
