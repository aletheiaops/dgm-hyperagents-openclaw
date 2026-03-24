#!/usr/bin/env python3
"""
cron_audit.py — Orphaned Cron Detector
Finds producer crons with no named consumers.
Implements Standing Order 6: "No producer cron without a named consumer."

This was candidate EXP2-006 from Phase 1 DGM-H experiments:
"Would have caught Bane Signal Bus within one week."

Usage:
  python3 scripts/ops/cron_audit.py
  python3 scripts/ops/cron_audit.py --json
  python3 scripts/ops/cron_audit.py --output data/ops/cron_audit_today.json

Exit codes: 0=all healthy, 1=orphaned crons found
"""

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

WORKSPACE = Path(__file__).parent.parent.parent
SCRIPTS_DIR = WORKSPACE / "scripts"
DATA_DIR = WORKSPACE / "data"
OPS_DIR = DATA_DIR / "ops"

# Patterns that indicate a file WRITE operation
WRITE_PATTERNS = [
    r"open\s*\([^,]+,\s*['\"]w",       # open(..., 'w')
    r"open\s*\([^,]+,\s*['\"]a",       # open(..., 'a')
    r"\.write\s*\(",                     # .write(
    r"json\.dump\s*\(",                  # json.dump(
    r"to_json\s*\(",                     # pandas .to_json()
    r"to_csv\s*\(",                      # pandas .to_csv()
    r"\.to_sql\s*\(",                    # pandas .to_sql()
    r"INSERT\s+INTO",                    # SQL INSERT
    r"sqlite3\.connect",                 # SQLite usage
    r"\.execute\s*\(['\"]INSERT",        # SQL execute INSERT
    r"jsonl.*append\|write",            # JSONL writes
]

# Patterns that indicate a file READ operation
READ_PATTERNS = [
    r"open\s*\([^,]+,\s*['\"]r",        # open(..., 'r')
    r"\.read\s*\(",                       # .read()
    r"\.readlines\s*\(",                  # .readlines()
    r"json\.load\s*\(",                   # json.load()
    r"read_json\s*\(",                    # pandas read_json
    r"read_csv\s*\(",                     # pandas read_csv
    r"pd\.read_sql",                      # pandas read_sql
    r"SELECT\s+",                         # SQL SELECT
    r"sqlite3\.connect",                  # SQLite usage (read)
    r"\.execute\s*\(['\"]SELECT",         # SQL execute SELECT
]


def get_active_crons() -> list:
    """Get all active crons from openclaw cron list."""
    try:
        result = subprocess.run(
            ["openclaw", "cron", "list"],
            capture_output=True, text=True, timeout=10
        )
        if result.returncode != 0:
            return []

        output = result.stdout.strip()
        if not output:
            return []

        # Try to parse as JSON
        try:
            data = json.loads(output)
            if isinstance(data, list):
                return data
            if isinstance(data, dict) and "jobs" in data:
                return data["jobs"]
        except json.JSONDecodeError:
            pass

        # Fallback: try to parse as text table and extract job IDs
        crons = []
        for line in output.splitlines():
            # Look for lines with cron IDs (8-char hex patterns)
            match = re.search(r'\b([0-9a-f]{8})\b', line)
            if match:
                crons.append({"id": match.group(1), "raw_line": line.strip()})
        return crons

    except (subprocess.TimeoutExpired, FileNotFoundError):
        return []


def extract_script_from_cron(cron: dict):
    """Extract the script path from a cron payload."""
    payload = cron.get("payload", {})
    if isinstance(payload, dict):
        # systemEvent payload
        text = payload.get("text", "") or payload.get("message", "")
    else:
        text = str(cron)

    # Look for python script paths
    script_patterns = [
        r"python3?\s+([\w./~-]+\.py)",
        r"scripts/([\w./~-]+\.py)",
    ]
    for pattern in script_patterns:
        match = re.search(pattern, text)
        if match:
            path = match.group(1)
            if not path.startswith("/"):
                path = str(WORKSPACE / path)
            return path

    return None


def find_write_targets(script_path: str) -> list:
    """Find what files/paths/tables a script writes to."""
    path = Path(script_path)
    if not path.exists():
        return []

    try:
        content = path.read_text(errors="ignore")
    except Exception:
        return []

    targets = set()

    # Find string literals near write operations
    for pattern in WRITE_PATTERNS:
        matches = re.finditer(pattern, content, re.IGNORECASE | re.MULTILINE)
        for match in matches:
            # Extract nearby string literals (file paths, table names)
            context = content[max(0, match.start()-50):match.end()+100]
            # File path strings
            file_matches = re.findall(r'["\']([^"\']+\.(?:json|jsonl|db|csv|log|txt))["\']', context)
            targets.update(file_matches)
            # SQL table names
            table_matches = re.findall(r'INSERT\s+INTO\s+(\w+)', context, re.IGNORECASE)
            targets.update(table_matches)
            # data/ paths
            data_matches = re.findall(r'data/[\w./]+', context)
            targets.update(data_matches)

    return list(targets)


def find_consumers(output_targets: list, exclude_script: str = "") -> list:
    """Find scripts that read the given output paths/tables."""
    if not output_targets:
        return []

    consumers = set()

    # Search all Python scripts in workspace
    all_scripts = list(SCRIPTS_DIR.rglob("*.py"))
    all_scripts += list(WORKSPACE.glob("*.py"))

    for script in all_scripts:
        if str(script) == exclude_script:
            continue
        try:
            content = script.read_text(errors="ignore")
        except Exception:
            continue

        for target in output_targets:
            # Normalize target name for search
            target_base = Path(target).stem if "." in target else target
            if len(target_base) < 4:  # Skip very short names
                continue

            if target_base.lower() in content.lower():
                consumers.add(str(script.relative_to(WORKSPACE)))
                break

    return sorted(consumers)


def get_output_file_age(output_targets: list):
    """Get hours since any of the output files were last modified."""
    ages = []
    for target in output_targets:
        # Try workspace-relative path
        candidates = [
            WORKSPACE / target,
            Path(target),
        ]
        for path in candidates:
            if path.exists():
                age_s = datetime.now().timestamp() - path.stat().st_mtime
                ages.append(age_s / 3600)
                break

    return min(ages) if ages else None


def estimate_executions_per_day(cron: dict) -> float:
    """Rough estimate of daily executions from schedule."""
    schedule = cron.get("schedule", {})
    if isinstance(schedule, dict):
        kind = schedule.get("kind", "")
        if kind == "every":
            every_ms = schedule.get("everyMs", 86400000)
            return 86400000 / max(every_ms, 1000)
        elif kind == "cron":
            # Very rough: parse cron expression
            expr = schedule.get("expr", "")
            parts = expr.split()
            if len(parts) >= 5:
                minute_part = parts[0]
                if minute_part == "*":
                    return 1440  # every minute
                elif "/" in minute_part:
                    interval = int(minute_part.split("/")[1])
                    return 1440 / interval
                else:
                    # Count comma-separated values
                    count_min = len(minute_part.split(","))
                    return count_min * 24
        elif kind == "at":
            return 1  # One-shot
    return 24  # Default: once per hour estimate


def main():
    parser = argparse.ArgumentParser(description="Cron orphan detector — finds producer crons with no consumers")
    parser.add_argument("--json",    action="store_true",  help="Output JSON report")
    parser.add_argument("--output",  default=None,          help="Save report to file")
    parser.add_argument("--verbose", action="store_true",   help="Show all details")
    args = parser.parse_args()

    OPS_DIR.mkdir(parents=True, exist_ok=True)

    print("Scanning active crons...")
    crons = get_active_crons()

    if not crons:
        print("No active crons found (openclaw cron list returned empty or failed)")
        return 0

    print(f"Found {len(crons)} active crons. Analyzing producers/consumers...")

    report_crons = []
    orphaned_count = 0
    stale_count = 0

    for cron in crons:
        cron_id = cron.get("id", cron.get("jobId", "?"))
        script = extract_script_from_cron(cron)
        enabled = cron.get("enabled", True)

        output_targets = find_write_targets(script) if script else []
        consumers = find_consumers(output_targets, exclude_script=script or "") if output_targets else []
        output_age = get_output_file_age(output_targets)
        executions_per_day = estimate_executions_per_day(cron)

        has_consumer = bool(consumers)
        is_stale = (output_age is not None and output_age > 48)

        if not has_consumer and enabled and output_targets:
            verdict = "orphaned"
            orphaned_count += 1
        elif is_stale and enabled:
            verdict = "stale"
            stale_count += 1
        else:
            verdict = "healthy"

        entry = {
            "cron_id":                cron_id,
            "script":                 script,
            "enabled":                enabled,
            "output_paths":           output_targets[:5],
            "has_consumer":           has_consumer,
            "consumer_scripts":       consumers[:5],
            "last_output_age_hours":  round(output_age, 1) if output_age is not None else None,
            "executions_per_day":     round(executions_per_day, 1),
            "verdict":                verdict,
        }
        report_crons.append(entry)

        if args.verbose:
            icon = {"healthy": "✅", "orphaned": "⚠️", "stale": "🕐"}.get(verdict, "❓")
            print(f"  {icon} [{cron_id}] {Path(script).name if script else 'unknown'} → {verdict}")
            if output_targets:
                print(f"     Writes: {output_targets[:3]}")
            if consumers:
                print(f"     Consumers: {[Path(c).name for c in consumers[:3]]}")

    summary = {
        "total":    len(report_crons),
        "healthy":  sum(1 for c in report_crons if c["verdict"] == "healthy"),
        "orphaned": orphaned_count,
        "stale":    stale_count,
    }

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "workspace":    str(WORKSPACE),
        "crons":        report_crons,
        "summary":      summary,
    }

    # Save report
    today = datetime.now().strftime("%Y-%m-%d")
    output_path = args.output or str(OPS_DIR / f"cron_audit_{today}.json")
    Path(output_path).write_text(json.dumps(report, indent=2))

    # Print output
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"\n{'─'*60}")
        print(f"Cron Audit Summary — {today}")
        print(f"{'─'*60}")
        print(f"  Total crons:   {summary['total']}")
        print(f"  Healthy:       {summary['healthy']}")
        print(f"  Orphaned:      {summary['orphaned']}")
        print(f"  Stale:         {summary['stale']}")
        print(f"  Report saved:  {output_path}")

        if orphaned_count > 0:
            print(f"\n⚠️  WARNING: {orphaned_count} orphaned cron(s) found:")
            for c in report_crons:
                if c["verdict"] == "orphaned":
                    script_name = Path(c["script"]).name if c["script"] else "unknown"
                    print(f"   [{c['cron_id']}] {script_name}")
                    print(f"     Writes to: {c['output_paths'][:2]}")
                    print(f"     No consumers found. {c['executions_per_day']:.0f} executions/day wasted.")
            print(f"\n  Per Standing Order 6: these crons must be disabled or a consumer must be built.")

    return 1 if orphaned_count > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
