#!/usr/bin/env python3
"""
dgm_task_hooks.py — DGM-H Task Completion Hooks
Wires dgm_scorer.py into real task completions across all three empire domains.

This module provides:
  1. score_task() — call after any task completes to record a DGM score
  2. Domain-specific wrappers that know how to extract metrics from script outputs
  3. fire_and_forget() — non-blocking scorer call (never blocks the calling script)

Usage (in any script):
  from scripts.dgm_task_hooks import score_task, score_from_stats
  score_task("aegis-scan-20260323", "aegis", outcome="success", duration_s=45, errors=0)

Or via CLI wrapper (for cron-triggered scripts):
  python3 scripts/dgm_task_hooks.py --task-id aegis-scan-001 --domain aegis \
    --outcome success --duration-seconds 45 --errors-count 0

Phase 3 of the DGM-H self-improvement architecture.
"""

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

WORKSPACE = Path(__file__).parent.parent
SCORER    = WORKSPACE / "scripts" / "dgm_scorer.py"
TRIGGER_FLAG = WORKSPACE / "data" / "dgm" / "trigger.flag"


# ─────────────────────────────────────────────
# Core hook — call this from any script
# ─────────────────────────────────────────────

def score_task(task_id: str, domain: str, outcome: str,
               duration_s: float, errors: int = 0, notes: str = "",
               blocking: bool = False) -> bool:
    """
    Record a DGM score for a completed task.
    Non-blocking by default — spawns scorer as background subprocess.

    Args:
        task_id:    Unique identifier for this task run (e.g. "aegis-scan-20260323-1430")
        domain:     One of: aegis, ai_league, gnawclaw, ops, security
        outcome:    One of: success, partial, fail
        duration_s: How long the task took in seconds
        errors:     Number of errors/exceptions encountered
        notes:      Optional context string
        blocking:   If True, wait for scorer to finish (default: fire and forget)

    Returns:
        True if scorer was launched successfully, False otherwise
    """
    if not SCORER.exists():
        return False

    cmd = [
        sys.executable, str(SCORER),
        "--task-id",          task_id,
        "--domain",           domain,
        "--outcome",          outcome,
        "--duration-seconds", str(duration_s),
        "--errors-count",     str(errors),
        "--notes",            notes,
        "--quiet",
    ]

    try:
        if blocking:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
            # Touch trigger flag so DGM loop knows there's new data
            _touch_trigger()
            return result.returncode == 0
        else:
            subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            _touch_trigger()
            return True
    except Exception:
        return False


def _touch_trigger():
    """Signal to dgm_loop.py that new scores are available."""
    try:
        TRIGGER_FLAG.parent.mkdir(parents=True, exist_ok=True)
        TRIGGER_FLAG.touch()
    except Exception:
        pass


# ─────────────────────────────────────────────
# Domain-specific extractors
# ─────────────────────────────────────────────

def score_from_aegis_stats(stats: dict, start_time: float, task_suffix: str = "") -> bool:
    """
    Extract DGM score from AEGIS domination scanner stats dict.
    Call this at the end of aegis_domination_v2.py main().

    stats keys expected: trades_entered, errors (optional), dry_run
    """
    if stats.get("dry_run"):
        return False  # Don't score dry runs

    duration_s  = time.time() - start_time
    trades      = stats.get("trades_entered", 0)
    errors      = stats.get("errors", 0)
    status      = stats.get("status", "")

    # Determine outcome
    if status == "skipped":
        return False  # Lock held, don't score
    elif trades > 0 and errors == 0:
        outcome = "success"
    elif trades > 0 and errors > 0:
        outcome = "partial"
    elif trades == 0 and errors > 0:
        outcome = "fail"
    else:
        outcome = "partial"  # 0 trades but no errors = degraded but not failed

    ts = datetime.now().strftime("%Y%m%d-%H%M")
    task_id = f"aegis-scan-{ts}{task_suffix}"
    notes   = f"trades={trades} errors={errors}"

    return score_task(task_id, "aegis", outcome, duration_s, errors, notes)


def score_from_ai_league_stats(stats_before: dict, stats_after: dict,
                                enriched: int, news_written: int,
                                site_ok: bool, start_time: float) -> bool:
    """
    Extract DGM score from AI League daily engine stats.
    Call this at end of ai_league_daily_engine.py main().
    """
    duration_s = time.time() - start_time
    errors     = 0

    if not site_ok:
        errors += 1

    enriched_delta = stats_after.get("enriched", 0) - stats_before.get("enriched", 0)

    if enriched_delta > 0 and news_written > 0 and site_ok:
        outcome = "success"
    elif enriched_delta > 0 or news_written > 0:
        outcome = "partial"
    else:
        outcome = "fail"
        errors += 1

    ts      = datetime.now().strftime("%Y%m%d-%H%M")
    task_id = f"ai-league-daily-{ts}"
    notes   = f"enriched={enriched_delta} news={news_written} site={'ok' if site_ok else 'down'}"

    return score_task(task_id, "ai_league", outcome, duration_s, errors, notes)


def score_from_gnawclaw_reply(ok_count: int, fail_count: int,
                               start_time: float, dry_run: bool = False) -> bool:
    """
    Extract DGM score from GnawClaw reply engine run stats.
    Call this at end of gnawclaw_reply_engine.py run().
    """
    if dry_run:
        return False

    duration_s = time.time() - start_time
    total      = ok_count + fail_count
    errors     = fail_count

    if total == 0:
        return False  # Nothing to score (no pending replies)

    fail_rate = fail_count / total if total > 0 else 0

    if fail_rate == 0:
        outcome = "success"
    elif fail_rate <= 0.25:
        outcome = "partial"
    else:
        outcome = "fail"

    ts      = datetime.now().strftime("%Y%m%d-%H%M")
    task_id = f"gnawclaw-reply-{ts}"
    notes   = f"posted={ok_count} failed={fail_count} fail_rate={fail_rate:.0%}"

    return score_task(task_id, "gnawclaw", outcome, duration_s, errors, notes)


def score_from_gnawclaw_commenter(comments_posted: int, quality_fails: int,
                                   posts_checked: int, start_time: float,
                                   dry_run: bool = False) -> bool:
    """
    Extract DGM score from GnawClaw FB commenter run.
    Call this at end of gnawclaw_fb_commenter_v5.py main().
    """
    if dry_run:
        return False

    duration_s = time.time() - start_time
    errors     = quality_fails

    if posts_checked == 0:
        return False

    if comments_posted > 0 and quality_fails == 0:
        outcome = "success"
    elif comments_posted > 0:
        outcome = "partial"
    else:
        outcome = "fail"

    ts      = datetime.now().strftime("%Y%m%d-%H%M")
    task_id = f"gnawclaw-comment-{ts}"
    notes   = f"posted={comments_posted} quality_fails={quality_fails} posts_checked={posts_checked}"

    return score_task(task_id, "gnawclaw", outcome, duration_s, errors, notes)


# ─────────────────────────────────────────────
# CLI wrapper — for scripts that can't import
# ─────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="DGM task hook — record a task completion score"
    )
    parser.add_argument("--task-id",          required=True)
    parser.add_argument("--domain",           required=True,
                        choices=["aegis", "ai_league", "gnawclaw", "ops", "security"])
    parser.add_argument("--outcome",          required=True,
                        choices=["success", "partial", "fail"])
    parser.add_argument("--duration-seconds", required=True, type=float)
    parser.add_argument("--errors-count",     default=0, type=int)
    parser.add_argument("--notes",            default="")
    parser.add_argument("--blocking",         action="store_true")
    args = parser.parse_args()

    ok = score_task(
        args.task_id, args.domain, args.outcome,
        args.duration_seconds, args.errors_count, args.notes,
        blocking=args.blocking,
    )
    if ok:
        print(f"✅ DGM score recorded: {args.task_id} [{args.domain}/{args.outcome}]")
    else:
        print(f"⚠️  DGM scorer not available or failed", file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
