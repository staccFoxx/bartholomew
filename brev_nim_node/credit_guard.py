"""
NVIDIA Brev $1,000 Credit Watchdog & Idle Circuit Breaker
=========================================================
Monitors the local Brev NIM Gateway (/v1/telemetry/credits) and automatically
stops the Brev GPU instance if:
  1. Session spend exceeds BREV_MAX_SESSION_USD (default $12.00 per session burst, configurable)
  2. Instance has been completely idle for BREV_MAX_IDLE_MINUTES (default 90 min when enabled)
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from urllib import request as urlrequest

GATEWAY_TELEMETRY_URL = os.getenv("GATEWAY_TELEMETRY_URL", "http://127.0.0.1:8090/v1/telemetry/credits")
MAX_SESSION_USD = float(os.getenv("BREV_MAX_SESSION_USD", "25.0"))
MAX_IDLE_MINUTES = float(os.getenv("BREV_MAX_IDLE_MINUTES", "0"))  # 0 = 24/7 production mode; >0 = auto-sleep on idle
POLL_INTERVAL_SEC = int(os.getenv("BREV_GUARD_POLL_SEC", "60"))
AUTO_SHUTDOWN_CMD = os.getenv("BREV_SHUTDOWN_CMD", "sudo shutdown -h now")
DRY_RUN = os.getenv("BREV_GUARD_DRY_RUN", "0") == "1"


def check_once() -> dict:
    req = urlrequest.Request(GATEWAY_TELEMETRY_URL, method="GET")
    with urlrequest.urlopen(req, timeout=5.0) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    econ = data.get("brev_economics") or {}
    burn_usd = float(econ.get("estimated_session_burn_usd") or 0.0)
    idle_min = float(econ.get("idle_seconds") or 0.0) / 60.0

    trigger_reason = None
    if MAX_SESSION_USD > 0 and burn_usd >= MAX_SESSION_USD:
        trigger_reason = f"session_budget_cap_reached (${burn_usd:.2f} >= ${MAX_SESSION_USD:.2f})"
    elif MAX_IDLE_MINUTES > 0 and idle_min >= MAX_IDLE_MINUTES:
        trigger_reason = f"idle_timeout_reached ({idle_min:.1f}m >= {MAX_IDLE_MINUTES:.1f}m)"

    return {
        "burn_usd": burn_usd,
        "idle_min": round(idle_min, 2),
        "trigger_reason": trigger_reason,
    }


def trigger_stop(reason: str) -> None:
    print(f"[BREV-CREDIT-GUARD] CIRCUIT BREAKER TRIGGERED: {reason}", flush=True)
    if DRY_RUN:
        print("[BREV-CREDIT-GUARD] DRY_RUN=1 — skipping shutdown command.", flush=True)
        return
    subprocess.run(AUTO_SHUTDOWN_CMD, shell=True, check=False)


def main() -> None:
    print(
        f"[BREV-CREDIT-GUARD] Active | MaxSession=${MAX_SESSION_USD:.2f} | "
        f"MaxIdleMin={MAX_IDLE_MINUTES} | Poll={POLL_INTERVAL_SEC}s",
        flush=True,
    )
    while True:
        try:
            status = check_once()
            if status["trigger_reason"]:
                trigger_stop(status["trigger_reason"])
                break
        except Exception as exc:
            print(f"[BREV-CREDIT-GUARD] Telemetry check warning: {exc}", flush=True)
        time.sleep(POLL_INTERVAL_SEC)


if __name__ == "__main__":
    main()
