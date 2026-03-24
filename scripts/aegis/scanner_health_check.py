#!/usr/bin/env python3
"""
scanner_health_check.py — AEGIS Pipeline Health Monitor
Surfaces API failures and scanner issues within hours, not days.
Designed to run after every scanner cycle. Fast (<10s).

This was candidate EXP2-004 from Phase 1 DGM-H experiments:
"Would have surfaced the 3-day zero-trades outage within 24 hours."

Usage:
  python3 scripts/aegis/scanner_health_check.py
  python3 scripts/aegis/scanner_health_check.py --quiet
  python3 scripts/aegis/scanner_health_check.py --json

Exit codes: 0=healthy, 1=degraded, 2=critical
"""

import argparse
import json
import os
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

WORKSPACE = Path(__file__).parent.parent.parent
TELEGRAM_TOPIC_9 = "-1003862298615:9"

# DB search order — try empire.db first (canonical), then legacy paths
DB_CANDIDATES = [
    WORKSPACE / "data" / "empire.db",
    WORKSPACE / "data" / "aegis.db",
    WORKSPACE / "data" / "aegis_paper_v2.db",
]

KALSHI_API_BASE = "https://trading-api.kalshi.com/trade-api/v2"


def find_db():
    for path in DB_CANDIDATES:
        if path.exists():
            return path
    return None


def check_recent_trades(db_path: Path, hours: int, table: str = "paper_trades_v2") -> dict:
    """Check if trades were entered in the last N hours."""
    try:
        conn = sqlite3.connect(str(db_path))
        cur = conn.cursor()
        # Check table exists
        cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,))
        if not cur.fetchone():
            # Try alternate table names
            cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE '%trade%'")
            tables = [r[0] for r in cur.fetchall()]
            conn.close()
            return {"ok": False, "count": 0, "error": f"Table {table} not found. Available: {tables}"}

        cur.execute(
            f"SELECT COUNT(*) FROM {table} WHERE created_at > datetime('now', ?)",
            (f"-{hours} hours",)
        )
        count = cur.fetchone()[0]
        conn.close()
        return {"ok": count > 0, "count": count, "hours": hours}
    except Exception as e:
        return {"ok": False, "count": 0, "error": str(e)}


def check_kalshi_connectivity() -> dict:
    """Check Kalshi API is reachable and returns valid data."""
    try:
        import urllib.request
        import urllib.error
        start = time.time()
        req = urllib.request.Request(
            f"{KALSHI_API_BASE}/markets?limit=1&status=open",
            headers={"User-Agent": "aegis-health-check/1.0"},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            duration = time.time() - start
            body = json.loads(resp.read())
            markets = body.get("markets", [])
            return {
                "ok": True,
                "response_ms": round(duration * 1000),
                "markets_returned": len(markets),
            }
    except Exception as e:
        return {"ok": False, "error": str(e)}


def check_field_validation() -> dict:
    """Verify Kalshi API price fields are present and not null."""
    try:
        import urllib.request
        req = urllib.request.Request(
            f"{KALSHI_API_BASE}/markets?limit=3&status=open",
            headers={"User-Agent": "aegis-health-check/1.0"},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            body = json.loads(resp.read())
            markets = body.get("markets", [])
            if not markets:
                return {"ok": False, "error": "No markets returned for field validation"}

            market = markets[0]
            # Check for any valid price field
            price_fields = ["yes_ask_cents", "yes_ask_dollars", "yes_ask", "yes_sub_account"]
            found_fields = [f for f in price_fields if market.get(f) is not None]
            all_fields = list(market.keys())

            return {
                "ok": bool(found_fields),
                "price_fields_found": found_fields,
                "expected_fields": price_fields[:2],
                "sample_ticker": market.get("ticker", "?"),
                "available_fields_sample": all_fields[:10],
                "warning": "" if found_fields else "NO PRICE FIELDS FOUND — Kalshi API may have changed field names",
            }
    except Exception as e:
        return {"ok": False, "error": str(e)}


def send_alert(message: str):
    """Send alert to AEGIS topic 9 via openclaw."""
    try:
        result = subprocess.run(
            ["openclaw", "message", "send", "--target", TELEGRAM_TOPIC_9, "--message", message],
            capture_output=True, text=True, timeout=10
        )
        if result.returncode != 0:
            # Fallback: try direct telegram via python
            pass
    except (subprocess.TimeoutExpired, FileNotFoundError):
        pass


def main():
    parser = argparse.ArgumentParser(description="AEGIS Scanner Health Check")
    parser.add_argument("--quiet",     action="store_true", help="Suppress stdout except errors")
    parser.add_argument("--json",      action="store_true", help="Output JSON only")
    parser.add_argument("--no-alert",  action="store_true", help="Skip Telegram alerts")
    args = parser.parse_args()

    checks = {}
    alerts = []

    # Check 1: DB exists
    db_path = find_db()
    if not db_path:
        checks["db_found"] = {"ok": False, "error": "No AEGIS DB found in any expected location"}
        alerts.append("AEGIS DB not found — cannot perform trade checks")
    else:
        checks["db_found"] = {"ok": True, "path": str(db_path.name)}

        # Check 2: Trades in last 4 hours
        result_4h = check_recent_trades(db_path, hours=4)
        checks["trades_last_4h"] = result_4h
        if not result_4h["ok"]:
            msg = f"⚠️ AEGIS: 0 trades in last 4h"
            if "error" in result_4h:
                msg += f" (DB error: {result_4h['error'][:100]})"
            alerts.append(msg)

        # Check 3: Trades in last 24 hours
        result_24h = check_recent_trades(db_path, hours=24)
        checks["trades_last_24h"] = result_24h
        if not result_24h["ok"]:
            alerts.append(f"⚠️ AEGIS: 0 trades in last 24h — scanner may not be running")

    # Check 4: Kalshi API connectivity
    conn_result = check_kalshi_connectivity()
    checks["kalshi_connectivity"] = conn_result
    if not conn_result["ok"]:
        alerts.append(f"🚨 AEGIS CRITICAL: Kalshi API unreachable — {conn_result.get('error', 'unknown')[:100]}")

    # Check 5: Field validation
    if conn_result.get("ok"):
        field_result = check_field_validation()
        checks["kalshi_fields"] = field_result
        if not field_result.get("ok"):
            alerts.append(
                f"🚨 AEGIS CRITICAL: Kalshi price fields missing — "
                f"checked: {field_result.get('expected_fields')}, "
                f"available: {field_result.get('available_fields_sample', [])[:5]}"
            )

    # Determine overall status
    critical_checks = ["kalshi_connectivity", "kalshi_fields"]
    degraded_checks = ["trades_last_4h", "trades_last_24h", "db_found"]

    has_critical = any(
        not checks.get(k, {}).get("ok", True)
        for k in critical_checks
        if k in checks
    )
    has_degraded = any(
        not checks.get(k, {}).get("ok", True)
        for k in degraded_checks
        if k in checks
    )

    if has_critical:
        status = "critical"
    elif has_degraded:
        status = "degraded"
    else:
        status = "healthy"

    output = {
        "status":    status,
        "checks":    checks,
        "alerts":    alerts,
        "db_used":   str(db_path.name) if db_path else None,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }

    if args.json:
        print(json.dumps(output, indent=2))
    elif not args.quiet or status != "healthy":
        print(f"AEGIS Health: {status.upper()}")
        for name, check in checks.items():
            icon = "✅" if check.get("ok") else "❌"
            detail = ""
            if "count" in check:
                detail = f"({check['count']} trades)"
            elif "response_ms" in check:
                detail = f"({check['response_ms']}ms)"
            elif "error" in check:
                detail = f"({check['error'][:60]})"
            print(f"  {icon} {name} {detail}")

    # Send alerts
    if alerts and not args.no_alert:
        last_4h_count = checks.get("trades_last_4h", {}).get("count", "?")
        last_24h_count = checks.get("trades_last_24h", {}).get("count", "?")
        alert_text = (
            f"🔴 AEGIS Health Check FAILED\n"
            f"Status: {status.upper()}\n"
            f"Trades (4h/24h): {last_4h_count}/{last_24h_count}\n"
            f"\n".join(alerts[:3])
        )
        send_alert(alert_text)

    exit_codes = {"healthy": 0, "degraded": 1, "critical": 2}
    return exit_codes.get(status, 1)


if __name__ == "__main__":
    sys.exit(main())
