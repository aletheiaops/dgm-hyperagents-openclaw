#!/usr/bin/env python3
"""
dgm_scorer.py — DGM-H Performance Scorer
Scores completed tasks on 3 axes: completeness, efficiency, quality.
Appends to data/dgm/scores.jsonl for the meta agent to consume.

Usage:
  python3 scripts/dgm_scorer.py --task-id aegis-scan-001 --domain aegis \
    --outcome success --duration-seconds 45 --errors-count 0 --notes "clean run"
"""

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

WORKSPACE = Path(__file__).parent.parent
DGM_DIR = WORKSPACE / "data" / "dgm"
SCORES_FILE = DGM_DIR / "scores.jsonl"

# Benchmark durations per domain (seconds) — "at benchmark" = score 5
DOMAIN_BENCHMARKS = {
    "aegis":     60,
    "ops":       120,
    "gnawclaw":  300,
    "ai_league": 240,
    "security":  60,
    "default":   120,
}


def score_completeness(outcome: str, errors: int) -> int:
    base = {"success": 10, "partial": 6, "fail": 2}.get(outcome, 5)
    penalty = max(0, errors - 1)  # First error free, then -1 each
    return max(0, base - penalty)


def score_efficiency(domain: str, duration_s: float) -> int:
    benchmark = DOMAIN_BENCHMARKS.get(domain, DOMAIN_BENCHMARKS["default"])
    ratio = duration_s / benchmark if benchmark > 0 else 1.0

    if ratio <= 0.5:   return 10
    elif ratio <= 0.8: return 8
    elif ratio <= 1.0: return 5
    elif ratio <= 1.5: return 4
    elif ratio <= 2.0: return 3
    elif ratio <= 3.0: return 2
    else:              return 1


def score_quality(errors: int, notes: str) -> int:
    score = 10
    score -= errors * 2
    notes_lower = notes.lower()
    if "manual" in notes_lower:    score -= 1
    if "workaround" in notes_lower: score -= 1
    if "hack" in notes_lower:       score -= 1
    if "broken" in notes_lower:     score -= 2
    if "failed" in notes_lower:     score -= 1
    return max(0, min(10, score))


def main():
    parser = argparse.ArgumentParser(description="Score a completed task for DGM-H tracking")
    parser.add_argument("--task-id",         required=True,  help="Unique task identifier")
    parser.add_argument("--domain",          required=True,
                        choices=["aegis", "ai_league", "gnawclaw", "ops", "security", "default"],
                        help="Task domain")
    parser.add_argument("--outcome",         required=True,
                        choices=["success", "partial", "fail"],
                        help="Task outcome")
    parser.add_argument("--duration-seconds", required=True, type=float,
                        help="How long the task took in seconds")
    parser.add_argument("--errors-count",    required=True, type=int,
                        help="Number of errors encountered")
    parser.add_argument("--notes",           default="",    help="Optional notes about the run")
    parser.add_argument("--quiet",           action="store_true", help="Suppress stdout output")
    args = parser.parse_args()

    # Create DGM dir if missing
    DGM_DIR.mkdir(parents=True, exist_ok=True)

    # Calculate scores
    completeness = score_completeness(args.outcome, args.errors_count)
    efficiency   = score_efficiency(args.domain, args.duration_seconds)
    quality      = score_quality(args.errors_count, args.notes)
    avg_score    = round((completeness + efficiency + quality) / 3, 2)

    # Build record
    record = {
        "task_id":      args.task_id,
        "domain":       args.domain,
        "outcome":      args.outcome,
        "duration_s":   args.duration_seconds,
        "errors":       args.errors_count,
        "completeness": completeness,
        "efficiency":   efficiency,
        "quality":      quality,
        "avg_score":    avg_score,
        "notes":        args.notes,
        "timestamp":    datetime.now(timezone.utc).isoformat(),
        "processed":    False,
    }

    # Append to scores.jsonl
    with open(SCORES_FILE, "a") as f:
        f.write(json.dumps(record) + "\n")

    if not args.quiet:
        print(f"Score: {avg_score}/10 [completeness={completeness} efficiency={efficiency} quality={quality}] {args.domain}/{args.outcome}")
        if avg_score < 7.0:
            print(f"  ⚠️  Below threshold (7.0) — meta agent will generate improvement candidates")
        elif avg_score < 8.5:
            print(f"  📊 Good — meta agent will review for optimizations")
        else:
            print(f"  ✅ Excellent — no immediate improvements needed")

    return 0


if __name__ == "__main__":
    sys.exit(main())
