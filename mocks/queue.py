"""
Queue answers on the mock services, so you can test a specific situation.
Works the same on Mac, Windows and Linux. Start the mocks first.

    python mocks/queue.py llm malformed
    python mocks/queue.py llm error error ok
    python mocks/queue.py finance record_then_fail ok
    python mocks/queue.py reset

LLM options:     ok, flag, malformed, bad_value, missing_field, error, overloaded
Finance options: ok, fail, record_then_fail, rate_limited, slow
(Details at the top of mock_llm.py and mock_finance.py.)
"""
import json
import sys
import urllib.error
import urllib.request

PORTS = {"llm": 8100, "finance": 8200}
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def post(port, path, body):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(body).encode(),
                                 method="POST", headers={"Content-Type": "application/json"})
    try:
        with OPENER.open(req, timeout=5) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()
    except OSError:
        sys.exit(f"Could not reach the mock on port {port}. Start the mocks first: python mocks/start_mocks.py")


def main(args):
    if args == ["reset"]:
        for name, port in PORTS.items():
            post(port, "/__control/reset", {})
        print("Both mocks reset.")
        return
    if len(args) < 2 or args[0] not in PORTS:
        sys.exit(__doc__)
    status, text = post(PORTS[args[0]], "/__control/queue", {"responses": args[1:]})
    if status != 200:
        sys.exit(f"Not queued: {text}")
    print(f"Queued on {args[0]}: {', '.join(args[1:])}")


if __name__ == "__main__":
    main(sys.argv[1:])
