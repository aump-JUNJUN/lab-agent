"""Start spike servers, wait for ports, run clients, then tear down."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

from common import SPIKES_DIR, ensure_backend_path, port_open, print_versions, wait_port

ensure_backend_path()

PYTHON = sys.executable
ENV = os.environ.copy()
ENV["NO_PROXY"] = "127.0.0.1,localhost"
ENV["no_proxy"] = "127.0.0.1,localhost"
ENV["PYTHONIOENCODING"] = "utf-8"


def _popen(script: str, log_name: str) -> subprocess.Popen:
    log_path = SPIKES_DIR / log_name
    log_file = open(log_path, "w", encoding="utf-8", errors="replace")
    return subprocess.Popen(
        [PYTHON, str(SPIKES_DIR / script)],
        cwd=str(SPIKES_DIR),
        env=ENV,
        stdout=log_file,
        stderr=subprocess.STDOUT,
        text=True,
    )


def _run_script(script: str, timeout: int = 180) -> tuple[int, str]:
    proc = subprocess.run(
        [PYTHON, str(SPIKES_DIR / script)],
        cwd=str(SPIKES_DIR),
        env=ENV,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    return proc.returncode, out


def _terminate(proc: subprocess.Popen | None) -> str:
    if proc is None:
        return ""
    # Close log handle if present
    try:
        if proc.stdout:
            proc.stdout.close()
    except Exception:  # noqa: BLE001
        pass
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
    return ""


def main() -> int:
    print("=== L0.1 run_all ===")
    print_versions()
    results: dict[str, tuple[int, str]] = {}

    # Spike 1
    code, out = _run_script("spike_01_deepagents.py", timeout=180)
    print(out)
    results["spike_01"] = (code, out)

    # Spike 2
    s2 = None
    try:
        if port_open("127.0.0.1", 19100):
            print("WARN: port 19100 already in use")
        s2 = _popen("spike_02_server.py", "spike_02_server.log")
        wait_port("127.0.0.1", 19100, timeout=25)
        code, out = _run_script("spike_02_client.py", timeout=60)
        print(out)
        results["spike_02"] = (code, out)
    except Exception as exc:  # noqa: BLE001
        results["spike_02"] = (1, f"FAIL: {exc}")
        print(results["spike_02"][1])
    finally:
        print(_terminate(s2))

    # Spike 3
    biz = None
    s3 = None
    try:
        biz = _popen("spike_business_api.py", "spike_business_api.log")
        wait_port("127.0.0.1", 18000, timeout=25)
        s3 = _popen("spike_03_server.py", "spike_03_server.log")
        wait_port("127.0.0.1", 19101, timeout=25)
        code, out = _run_script("spike_03_client.py", timeout=60)
        print(out)
        results["spike_03"] = (code, out)
    except Exception as exc:  # noqa: BLE001
        results["spike_03"] = (1, f"FAIL: {exc}")
        print(results["spike_03"][1])
    finally:
        print(_terminate(s3))
        print(_terminate(biz))

    # Spike 4
    code, out = _run_script("spike_04_default_backend.py", timeout=120)
    print(out)
    results["spike_04"] = (code, out)

    print("\n=== SUMMARY ===")
    overall = 0
    for name, (code, _) in results.items():
        status = "PASS" if code == 0 else ("ACTION" if code == 2 else "FAIL")
        print(f"{name}: {status} (exit={code})")
        if code not in (0, 2):
            overall = 1
        if code == 2 and overall == 0:
            overall = 2
    return overall


if __name__ == "__main__":
    raise SystemExit(main())
