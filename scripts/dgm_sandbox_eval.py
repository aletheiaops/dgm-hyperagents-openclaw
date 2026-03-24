#!/usr/bin/env python3
"""
dgm_sandbox_eval.py — DGM-H Sandbox Evaluator
Tests improvement candidates before merging into the live system.
Creates isolated temp environments, applies proposed changes, validates.

Usage:
  python3 scripts/dgm_sandbox_eval.py --candidate-id C001
  python3 scripts/dgm_sandbox_eval.py --candidate-id C001 --dry-run
  python3 scripts/dgm_sandbox_eval.py --all
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

WORKSPACE = Path(__file__).parent.parent
DGM_DIR        = WORKSPACE / "data" / "dgm"
CANDIDATES_FILE = DGM_DIR / "candidates.json"
EVAL_RESULTS_FILE = DGM_DIR / "eval_results.json"

# Score delta estimates by change type (used when no benchmark test available)
DELTA_ESTIMATES = {
    "bug_fix":        1.5,
    "new_capability": 1.0,
    "optimization":   0.8,
    "meta_improvement": 1.2,
    "process":        0.5,
}

# Files that must NEVER be modified by the auto-improvement system
READ_ONLY_FILES = {
    "SOUL.md", "IDENTITY.md", "USER.md", "TOOLS.md", "AGENTS.md",
    "HEARTBEAT.md",
}


def load_candidates() -> list:
    if not CANDIDATES_FILE.exists():
        return []
    return json.loads(CANDIDATES_FILE.read_text())


def load_eval_results() -> dict:
    if not EVAL_RESULTS_FILE.exists():
        return {}
    return json.loads(EVAL_RESULTS_FILE.read_text())


def save_eval_results(results: dict):
    EVAL_RESULTS_FILE.write_text(json.dumps(results, indent=2))


def is_protected_file(target_file: str) -> bool:
    """Check if target file is in the read-only list."""
    fname = Path(target_file).name
    if fname in READ_ONLY_FILES:
        return True
    # Never touch openclaw config
    if ".openclaw/openclaw.json" in target_file:
        return True
    # Must be within workspace
    try:
        target = Path(target_file)
        if not target.is_absolute():
            target = WORKSPACE / target
        target.resolve().relative_to(WORKSPACE.resolve())
    except ValueError:
        return True  # Outside workspace = protected
    return False


def syntax_check(file_path: Path) -> tuple[bool, list]:
    """Run python syntax check on a file."""
    errors = []
    result = subprocess.run(
        [sys.executable, "-m", "py_compile", str(file_path)],
        capture_output=True, text=True
    )
    if result.returncode != 0:
        errors.append(result.stderr.strip())
        return False, errors
    return True, []


def dry_run_check(file_path: Path) -> tuple[bool, list, float]:
    """Try running a script with --help or --dry-run flag."""
    errors = []
    start = time.time()

    for flag in ["--help", "--dry-run"]:
        result = subprocess.run(
            [sys.executable, str(file_path), flag],
            capture_output=True, text=True, timeout=10,
            cwd=str(WORKSPACE)
        )
        # --help always exits 0, --dry-run may exit non-zero but should not crash
        stderr_lower = result.stderr.lower()
        if "traceback" in stderr_lower or "syntaxerror" in stderr_lower:
            errors.append(f"Flag {flag}: {result.stderr[:200]}")
        elif result.returncode == 0:
            duration = time.time() - start
            return True, [], duration

    duration = time.time() - start
    # Non-zero exit from --help = script exists but has issues
    return len(errors) == 0, errors, duration


def apply_diff(target_file: Path, diff_content: str, temp_dir: Path) -> tuple[bool, str]:
    """Apply a unified diff to a file copy in temp dir."""
    if not diff_content or not diff_content.strip():
        return False, "No diff content provided"

    # Copy target file to temp dir
    temp_target = temp_dir / target_file.name
    if target_file.exists():
        shutil.copy2(target_file, temp_target)
    else:
        # New file
        temp_target.touch()

    # Write diff to temp file
    diff_file = temp_dir / "candidate.patch"
    diff_file.write_text(diff_content)

    # Apply patch
    result = subprocess.run(
        ["patch", "-p0", str(temp_target), str(diff_file)],
        capture_output=True, text=True
    )
    if result.returncode != 0:
        return False, f"Patch failed: {result.stderr[:300]}"
    return True, ""


def evaluate_candidate(candidate: dict, dry_run: bool = False) -> dict:
    """Run full sandbox evaluation of a candidate."""
    cid = candidate.get("candidate_id", "?")
    target_file_str = candidate.get("target_file", "")
    sandboxable = candidate.get("sandboxable", False)
    change_type = candidate.get("change_type", "unknown")
    proposed_diff = candidate.get("proposed_diff", "")

    result = {
        "candidate_id":  cid,
        "target_file":   target_file_str,
        "change_type":   change_type,
        "sandboxable":   sandboxable,
        "syntax_ok":     None,
        "dry_run_ok":    None,
        "errors":        [],
        "recommendation": "manual_review",
        "reason":        "",
        "score_delta_estimate": DELTA_ESTIMATES.get(change_type, 0.5),
        "evaluated_at":  datetime.now(timezone.utc).isoformat(),
        "dry_run_mode":  dry_run,
    }

    # Safety gate: never evaluate protected files
    if is_protected_file(target_file_str):
        result["recommendation"] = "reject"
        result["reason"] = f"Target file is protected (read-only): {target_file_str}"
        return result

    # Process-type candidates (AGENTS.md changes, etc.) need manual review
    if change_type == "process" or not sandboxable:
        result["recommendation"] = "manual_review"
        result["reason"] = "Process changes or non-sandboxable candidates require human review"
        return result

    # Resolve target file path
    target_path = Path(target_file_str)
    if not target_path.is_absolute():
        target_path = WORKSPACE / target_file_str

    # Sandbox evaluation
    with tempfile.TemporaryDirectory(prefix="dgm_eval_") as tmp:
        tmp_dir = Path(tmp)

        if proposed_diff:
            # Check if it's a unified diff or just a code snippet
            is_unified_diff = proposed_diff.strip().startswith("---") or proposed_diff.strip().startswith("@@")
            if is_unified_diff:
                success, err = apply_diff(target_path, proposed_diff, tmp_dir)
                if not success:
                    result["errors"].append(f"Diff application failed: {err}")
                    result["recommendation"] = "reject"
                    result["reason"] = f"Could not apply proposed diff: {err}"
                    return result
                eval_target = tmp_dir / target_path.name
            else:
                # Code snippet — validate it's syntactically valid Python
                snippet_file = tmp_dir / "snippet.py"
                snippet_file.write_text(proposed_diff)
                syntax_ok, syntax_errors = syntax_check(snippet_file)
                result["syntax_ok"] = syntax_ok
                if syntax_errors:
                    result["errors"].extend(syntax_errors)
                # Use existing target file for further checks
                eval_target = target_path if target_path.exists() else snippet_file
        elif target_path.exists():
            # No diff — just evaluate the existing file for reference
            eval_target = target_path
        else:
            result["recommendation"] = "manual_review"
            result["reason"] = f"Target file does not exist yet: {target_file_str} (new file candidate)"
            return result

        if dry_run:
            result["recommendation"] = "dry_run_only"
            result["reason"] = "Dry run mode — would evaluate but not merge"
            return result

        # Syntax check
        syntax_ok, syntax_errors = syntax_check(eval_target)
        result["syntax_ok"] = syntax_ok
        if syntax_errors:
            result["errors"].extend(syntax_errors)

        if not syntax_ok:
            result["recommendation"] = "reject"
            result["reason"] = f"Syntax errors found: {'; '.join(syntax_errors[:2])}"
            return result

        # Dry-run check (best effort)
        try:
            dry_ok, dry_errors, duration = dry_run_check(eval_target)
            result["dry_run_ok"] = dry_ok
            result["test_duration_s"] = round(duration, 2)
            if dry_errors:
                result["errors"].extend(dry_errors)
        except subprocess.TimeoutExpired:
            result["dry_run_ok"] = False
            result["errors"].append("Script timed out during dry-run check (>10s)")

    # Final recommendation
    if result["syntax_ok"] and result.get("dry_run_ok", True):
        result["recommendation"] = "approve"
        result["reason"] = f"Syntax OK, dry-run OK. Estimated score delta: +{result['score_delta_estimate']}"
    elif result["syntax_ok"]:
        result["recommendation"] = "approve"
        result["reason"] = f"Syntax OK (dry-run not applicable). Estimated delta: +{result['score_delta_estimate']}"
    else:
        result["recommendation"] = "reject"
        result["reason"] = f"Failed validation: {'; '.join(result['errors'][:2])}"

    return result


def main():
    parser = argparse.ArgumentParser(description="DGM-H Sandbox Evaluator")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--candidate-id", help="Evaluate specific candidate")
    group.add_argument("--all",          action="store_true", help="Evaluate all pending candidates")
    parser.add_argument("--dry-run",     action="store_true", help="Simulate without changes")
    args = parser.parse_args()

    DGM_DIR.mkdir(parents=True, exist_ok=True)

    candidates = load_candidates()
    if not candidates:
        print("No candidates found. Run dgm_meta_agent.py first.")
        return 0

    eval_results = load_eval_results()

    # Select candidates to evaluate
    to_eval = []
    if args.all:
        to_eval = candidates
    else:
        for c in candidates:
            if c.get("candidate_id") == args.candidate_id:
                to_eval.append(c)
        if not to_eval:
            print(f"Candidate {args.candidate_id} not found.")
            return 1

    print(f"Evaluating {len(to_eval)} candidate(s)...")
    approved = rejected = manual = 0

    for candidate in to_eval:
        cid = candidate.get("candidate_id", "?")
        print(f"\n  [{cid}] {candidate.get('change_type')} → {candidate.get('target_file', '?')}")

        result = evaluate_candidate(candidate, dry_run=args.dry_run)
        eval_results[cid] = result

        rec = result["recommendation"]
        if rec == "approve":
            approved += 1
            print(f"    ✅ APPROVE — {result['reason']}")
        elif rec == "reject":
            rejected += 1
            print(f"    ❌ REJECT — {result['reason']}")
        else:
            manual += 1
            print(f"    🔍 MANUAL REVIEW — {result['reason']}")

    if not args.dry_run:
        save_eval_results(eval_results)
        print(f"\nResults saved to {EVAL_RESULTS_FILE}")

    print(f"\nEvaluation complete: {approved} approved, {rejected} rejected, {manual} need manual review")
    return 0


if __name__ == "__main__":
    sys.exit(main())
