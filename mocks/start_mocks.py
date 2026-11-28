#!/usr/bin/env python3
"""Start both mock services together. Ctrl+C stops both.

    python mocks/start_mocks.py

Mock Claude API  -> http://localhost:8100
Mock finance     -> http://localhost:8200
"""
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main():
    extra = sys.argv[1:]  # e.g. --deterministic
    procs = [
        subprocess.Popen([sys.executable, str(HERE / "mock_llm.py"), *extra]),
        subprocess.Popen([sys.executable, str(HERE / "mock_finance.py"), *extra]),
    ]
    try:
        while all(p.poll() is None for p in procs):
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        for p in procs:
            if p.poll() is None:
                p.terminate()
        for p in procs:
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()


if __name__ == "__main__":
    main()
