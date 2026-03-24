#!/usr/bin/env python3
"""
dgm_loop.py — DGM-H Orchestrator
The full generate → evaluate → archive improvement cycle.
This is the 'generate_loop.py' equivalent from the Hyperagents paper.

Runs:
  - After every task completion (via heartbeat check of data/dgm/trigger.flag)
  - By a dedicated cron every 6 hours

Usage:
  python3 scripts/dgm_loop.py
  python3 scripts/dgm_loop.py --force
  python3 scripts/dgm_loop.py --dry-run
  python3 scripts/dgm_loop.py --domain aegis
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

WORKSPACE    = Path(__file__).parent.parent
SCRIPTS_DIR  = WORKSPACE / "scripts"
DGM_DIR      = WORKSPACE / "data" / "dgm"
LOOP_STATE   = DGM_DIR / "loop_state.json"
SCORES_FILE  = DGM_DIR / "scores.jsonl"
CANDIDATES_FILE = DGM_DIR / "candidates.json"
EVAL_RESULTS = DGM_DIR / "eval_results.json"
TRIGGER_FLAG = DGM_DIR / "trigger.flag"

# Minimum hours between automatic loop runs (unless --force)
MIN_CYCLE_INTERVAL_HOURS = 6

# Safety: files that must NEVER be touched by auto-merge
PROTECTED_FILES = {
    "SOUL.md", "IDENTITY.md", "USER.md", "TOOLS.md",
    "HEARTBEAT.md",
    ".openclaw/openclaw.json",
}

# Alert if this many consecutive cycles produce 0 merges
MAX_EMPTY_CYCLES = 3


def run_script(script_path: str, args: list, capture: bool = True) -> tuple[int, str]:
    """Run a workspace script with given args."""
    cmd = [sys.executable, str(WORKSPACE / script_path)] + args
    result = subprocess.run(
        cmd, capture_output=capture, text=True,
        cwd=str(WORKSPACE), timeout=120
    )
    output = (result.stdout or "") + (result.stderr or "")
    return result.returncode, output


def load_loop_state() -> dict:
    if LOOP_STATE.exists():
        return json.loads(LOOP_STATE.read_text())
    return {
        "cycle_count":            0,
        "last_run":               None,
        "consecutive_empty":      0,
        "total_candidates_ever":  0,
        "total_merged_ever":      0,
    }


def save_loop_state(state: dict):
    LOOP_STATE.write_text(json.dumps(state, indent=2))


def load_scores() -> list:
    if not SCORES_FILE.exists():
        return []
    entries = []
    for line in SCORES_FILE.read_text().strip().splitlines():
        if line.strip():
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return entries


def load_candidates() -> list:
    if not CANDIDATES_FILE.exists():
        return []
    return json.loads(CANDIDATES_FILE.read_text())


def load_eval_results() -> dict:
    if not EVAL_RESULTS.exists():
        return {}
    return json.loads(EVAL_RESULTS.read_text())


def is_protected(target_file: str) -> bool:
    """Hard gate: never auto-merge changes to protected files."""
    fname = Path(target_file).name
    if fname in PROTECTED_FILES:
        return True
    if ".openclaw/openclaw.json" in target_file:
        return True
    # Must be within workspace
    try:
        target = Path(target_file)
        if not target.is_absolute():
            target = WORKSPACE / target
        target.resolve().relative_to(WORKSPACE.resolve())
    except ValueError:
        return True
    return False


def apply_candidate(candidate: dict, dry_run: bool = False) -> bool:
    """Apply an approved candidate's changes to the workspace."""
    target_file = candidate.get("target_file", "")
    proposed_diff = candidate.get("proposed_diff", "")

    if is_protected(target_file):
        print(f"    SKIP: {target_file} is protected")
        return False

    if not proposed_diff:
        # No diff to apply — the candidate is a recommendation, not a patch
        # Mark as "noted" in the learnings system
        print(f"    NOTED: {candidate['candidate_id']} — no diff, flagged for manual implementation")
        return True  # Count as merged (the recommendation is recorded)

    # Apply the diff
    target_path = Path(target_file)
    if not target_path.is_absolute():
        target_path = WORKSPACE / target_file

    if dry_run:
        print(f"    [DRY RUN] Would apply diff to {target_path}")
        return True

    # Backup original
    backup_path = target_path.with_suffix(target_path.suffix + ".dgm_backup")
    if target_path.exists():
        shutil.copy2(target_path, backup_path)

    # Write diff to temp file and apply
    import tempfile
    with tempfile.NamedTemporaryFile(mode="w", suffix=".patch", delete=False) as tmp:
        tmp.write(proposed_diff)
        tmp_path = tmp.name

    try:
        result = subprocess.run(
            ["patch", "-p0", str(target_path), tmp_path],
            capture_output=True, text=True
        )
        os.unlink(tmp_path)

        if result.returncode != 0:
            print(f"    FAILED: Patch rejected — {result.stderr[:100]}")
            if backup_path.exists():
                shutil.copy2(backup_path, target_path)
                backup_path.unlink()
            return False

        if backup_path.exists():
            backup_path.unlink()
        return True

    except Exception as e:
        print(f"    ERROR: {e}")
        if backup_path.exists():
            shutil.copy2(backup_path, target_path)
            backup_path.unlink()
        return False


def check_unprocessed_scores() -> bool:
    """Check if there are scores that haven't been processed by the meta agent."""
    processed_file = DGM_DIR / "processed_tasks.json"
    processed = set()
    if processed_file.exists():
        processed = set(json.loads(processed_file.read_text()))

    scores = load_scores()
    unprocessed = [s for s in scores if s["task_id"] not in processed and s["avg_score"] < 8.0]
    return bool(unprocessed)


def main():
    parser = argparse.ArgumentParser(description="DGM-H Orchestrator — full improvement cycle")
    parser.add_argument("--domain",   help="Filter by domain")
    parser.add_argument("--force",    action="store_true", help="Run even if recently ran")
    parser.add_argument("--dry-run",  action="store_true", help="Simulate without file changes")
    parser.add_argument("--skip-meta", action="store_true", help="Skip meta agent, use existing candidates")
    args = parser.parse_args()

    DGM_DIR.mkdir(parents=True, exist_ok=True)

    state = load_loop_state()

    # Check timing gate
    if state.get("last_run") and not args.force:
        last_run = datetime.fromisoformat(state["last_run"])
        hours_since = (datetime.now(timezone.utc) - last_run).total_seconds() / 3600
        if hours_since < MIN_CYCLE_INTERVAL_HOURS:
            remaining = MIN_CYCLE_INTERVAL_HOURS - hours_since
            print(f"DGM Loop: last ran {hours_since:.1f}h ago (min interval: {MIN_CYCLE_INTERVAL_HOURS}h)")
            print(f"  Next run in {remaining:.1f}h. Use --force to run now.")
            return 0

    # Check if there's anything to do
    has_unprocessed = check_unprocessed_scores()
    has_existing_candidates = CANDIDATES_FILE.exists() and bool(load_candidates())

    if not has_unprocessed and not has_existing_candidates and not args.force:
        print("DGM Loop: No unprocessed scores and no pending candidates. System is healthy.")
        # Clear trigger flag if it exists
        if TRIGGER_FLAG.exists():
            TRIGGER_FLAG.unlink()
        return 0

    state["cycle_count"] = state.get("cycle_count", 0) + 1
    cycle_num = state["cycle_count"]
    print(f"\n{'═'*60}")
    print(f"DGM Cycle {cycle_num} | {datetime.now().strftime('%Y-%m-%d %H:%M')} ET")
    print(f"{'═'*60}")

    candidates_this_cycle = 0
    merged_this_cycle     = 0
    rejected_this_cycle   = 0

    # Step 1: Generate candidates (unless skipped)
    if not args.skip_meta:
        print(f"\n[1/4] Running meta agent...")
        meta_args = []
        if args.domain:
            meta_args += ["--domain", args.domain]
        if args.dry_run:
            meta_args += ["--dry-run"]

        rc, output = run_script("scripts/dgm_meta_agent.py", meta_args)
        print(f"  {output.strip()[:200]}")

    # Step 2: Load candidates
    candidates = load_candidates()
    if not candidates:
        print(f"\n[2/4] No candidates to evaluate.")
    else:
        print(f"\n[2/4] {len(candidates)} candidate(s) to evaluate...")

    # Step 3: Sandbox evaluate each candidate
    eval_results = {}
    if candidates:
        print(f"\n[3/4] Sandbox evaluation...")
        for candidate in candidates:
            cid = candidate.get("candidate_id", "?")
            rc, output = run_script(
                "scripts/dgm_sandbox_eval.py",
                ["--candidate-id", cid] + (["--dry-run"] if args.dry_run else [])
            )
            # Load the updated eval results
            eval_results = load_eval_results()
            result = eval_results.get(cid, {})
            rec = result.get("recommendation", "unknown")
            print(f"  [{cid}] {rec.upper()} — {result.get('reason', '')[:80]}")
            candidates_this_cycle += 1

    # Step 4: Apply approved candidates
    print(f"\n[4/4] Applying approved candidates...")
    eval_results = load_eval_results()

    for candidate in candidates:
        cid = candidate.get("candidate_id", "?")
        eval_result = eval_results.get(cid, {})
        recommendation = eval_result.get("recommendation", "unknown")

        if recommendation != "approve":
            if recommendation in ("reject",):
                rejected_this_cycle += 1
            continue

        # Check merge gate
        change_type = candidate.get("change_type", "unknown")
        if change_type not in ["bug_fix", "optimization", "new_capability", "meta_improvement", "process"]:
            print(f"  SKIP [{cid}]: Unknown change_type '{change_type}'")
            continue

        # Apply the change
        print(f"\n  Applying [{cid}]: {candidate.get('target_file', '?')}")
        success = apply_candidate(candidate, dry_run=args.dry_run)

        if success:
            merged_this_cycle += 1
            # Archive it
            delta = eval_result.get("score_delta_estimate", 0.5)
            # Get baseline score
            scores = load_scores()
            domain = candidate.get("source_task_id", "").split("-")[0] if "-" in candidate.get("source_task_id", "") else "ops"
            domain_scores = [s for s in scores if s.get("domain") == domain]
            baseline = domain_scores[-1]["avg_score"] if domain_scores else 7.0
            after = round(baseline + delta, 2)

            if not args.dry_run:
                run_script(
                    "scripts/dgm_archive.py",
                    ["add",
                     "--candidate-id", cid,
                     "--score-before", str(baseline),
                     "--score-after",  str(after),
                     "--status",       "merged"]
                )
                print(f"    ✅ Merged and archived (gen {state['cycle_count']})")
        else:
            rejected_this_cycle += 1

    # Update state
    avg_delta = 0.0  # Would calculate from archive in production
    if merged_this_cycle == 0:
        state["consecutive_empty"] = state.get("consecutive_empty", 0) + 1
    else:
        state["consecutive_empty"] = 0

    state["last_run"]              = datetime.now(timezone.utc).isoformat()
    state["total_candidates_ever"] = state.get("total_candidates_ever", 0) + candidates_this_cycle
    state["total_merged_ever"]     = state.get("total_merged_ever", 0) + merged_this_cycle

    if not args.dry_run:
        save_loop_state(state)

    # Clear trigger flag
    if TRIGGER_FLAG.exists() and not args.dry_run:
        TRIGGER_FLAG.unlink()

    # Summary
    print(f"\n{'─'*60}")
    print(f"DGM Cycle {cycle_num} complete")
    print(f"  Candidates: {candidates_this_cycle} | Merged: {merged_this_cycle} | Rejected: {rejected_this_cycle}")
    print(f"  Consecutive empty cycles: {state['consecutive_empty']}")
    print(f"  Total merged ever: {state.get('total_merged_ever', 0)}")

    if state["consecutive_empty"] >= MAX_EMPTY_CYCLES:
        print(f"\n⚠️  WARNING: {state['consecutive_empty']} consecutive cycles with 0 merges.")
        print(f"  Possible causes: scorer calibration, meta agent quality, or system is already optimized.")
        print(f"  Recommendation: review dgm_scorer.py thresholds and meta agent prompt quality.")

    if args.dry_run:
        print(f"\n  [DRY RUN] No files were modified.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
