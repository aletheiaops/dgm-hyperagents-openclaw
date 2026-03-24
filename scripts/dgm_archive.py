#!/usr/bin/env python3
"""
dgm_archive.py — DGM-H Stepping Stones Archive
Tracks every improvement generation with full lineage.
Mirrors the archive.jsonl pattern from the Hyperagents paper.

Usage:
  python3 scripts/dgm_archive.py status
  python3 scripts/dgm_archive.py list
  python3 scripts/dgm_archive.py add --candidate-id C001 --score-before 7.2 --score-after 8.5 --status merged
  python3 scripts/dgm_archive.py get-patch --gen-id 5
"""

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

WORKSPACE = Path(__file__).parent.parent
DGM_DIR = WORKSPACE / "data" / "dgm"
ARCHIVE_FILE   = DGM_DIR / "archive.jsonl"
GENERATIONS_FILE = DGM_DIR / "generations.json"
CANDIDATES_FILE  = DGM_DIR / "candidates.json"


def load_generations() -> dict:
    if GENERATIONS_FILE.exists():
        return json.loads(GENERATIONS_FILE.read_text())
    return {"current_gen": 0, "last_merge": None, "total_candidates": 0, "total_merged": 0}


def save_generations(state: dict):
    GENERATIONS_FILE.write_text(json.dumps(state, indent=2))


def load_archive() -> list:
    if not ARCHIVE_FILE.exists():
        return []
    entries = []
    for line in ARCHIVE_FILE.read_text().strip().splitlines():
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


def get_candidate(candidate_id: str):
    for c in load_candidates():
        if c.get("candidate_id") == candidate_id:
            return c
    return None


def merge_gate(score_before: float, score_after: float, risk: str = "low") -> str:
    """Determine merge disposition based on score delta and risk."""
    delta = score_after - score_before
    if risk == "high":
        return "needs_approval"
    if delta >= 0.5:
        return "auto_merge"
    elif delta >= 0:
        return "defer"
    else:
        return "reject"


def cmd_add(args):
    DGM_DIR.mkdir(parents=True, exist_ok=True)
    state = load_generations()

    # Load candidate details
    candidate = get_candidate(args.candidate_id)
    if not candidate:
        print(f"ERROR: Candidate {args.candidate_id} not found in {CANDIDATES_FILE}")
        print("  Run dgm_meta_agent.py first to generate candidates, or check the candidate ID.")
        return 1

    # Auto-determine status if not provided
    status = args.status
    if not status:
        risk = candidate.get("risk", "low")
        status = merge_gate(args.score_before, args.score_after, risk)

    # Build archive entry
    state["current_gen"] += 1
    gen_id = state["current_gen"]
    parent_gen_id = gen_id - 1 if gen_id > 1 else None

    entry = {
        "gen_id":        gen_id,
        "parent_gen_id": parent_gen_id,
        "timestamp":     datetime.now(timezone.utc).isoformat(),
        "candidate_id":  args.candidate_id,
        "target_file":   candidate.get("target_file", "unknown"),
        "change_type":   candidate.get("change_type", "unknown"),
        "score_before":  args.score_before,
        "score_after":   args.score_after,
        "delta":         round(args.score_after - args.score_before, 3),
        "status":        status,
        "patch":         args.patch or candidate.get("proposed_diff", ""),
        "description":   candidate.get("description", ""),
    }

    # Append to archive
    with open(ARCHIVE_FILE, "a") as f:
        f.write(json.dumps(entry) + "\n")

    # Update generations state
    state["total_candidates"] += 1
    if status in ("merged", "auto_merge"):
        state["total_merged"] += 1
        state["last_merge"] = entry["timestamp"]

    save_generations(state)

    delta_str = f"+{entry['delta']}" if entry['delta'] >= 0 else str(entry['delta'])
    print(f"Gen {gen_id} archived | {candidate.get('target_file', 'unknown')} | delta={delta_str} | status={status}")
    return 0


def cmd_list(args):
    entries = load_archive()
    if not entries:
        print("No archive entries yet. Run dgm_loop.py or dgm_archive.py add to create entries.")
        return 0

    limit = getattr(args, 'limit', 20)
    entries = entries[-limit:]

    print(f"{'Gen':>4} | {'Target File':<35} | {'Delta':>6} | {'Status':<18} | {'Timestamp'}")
    print("-" * 90)
    for e in entries:
        fname = Path(e.get("target_file", "?")).name
        delta = e.get("delta", 0)
        delta_str = f"+{delta:.2f}" if delta >= 0 else f"{delta:.2f}"
        ts = e.get("timestamp", "")[:16].replace("T", " ")
        print(f"{e.get('gen_id', '?'):>4} | {fname:<35} | {delta_str:>6} | {e.get('status', '?'):<18} | {ts}")
    return 0


def cmd_status(args):
    state = load_generations()
    entries = load_archive()

    merged_entries = [e for e in entries if e.get("status") in ("merged", "auto_merge")]
    rejected_entries = [e for e in entries if e.get("status") == "reject"]

    avg_delta = 0.0
    if merged_entries:
        avg_delta = sum(e.get("delta", 0) for e in merged_entries) / len(merged_entries)

    print("=== DGM-H Archive Status ===")
    print(f"  Current generation:  {state['current_gen']}")
    print(f"  Total candidates:    {state['total_candidates']}")
    print(f"  Total merged:        {state['total_merged']}")
    print(f"  Total rejected:      {len(rejected_entries)}")
    print(f"  Avg score delta:     +{avg_delta:.2f}")
    print(f"  Last merge:          {state.get('last_merge') or 'never'}")
    print(f"  Archive file:        {ARCHIVE_FILE}")

    if not entries:
        print("\n  No entries yet. System ready for first improvement cycle.")
    return 0


def cmd_get_patch(args):
    entries = load_archive()
    for e in entries:
        if e.get("gen_id") == args.gen_id:
            patch = e.get("patch", "")
            if patch:
                print(patch)
            else:
                print(f"No patch stored for gen {args.gen_id}")
            return 0
    print(f"ERROR: Gen {args.gen_id} not found in archive")
    return 1


def main():
    parser = argparse.ArgumentParser(description="DGM-H Stepping Stones Archive")
    sub = parser.add_subparsers(dest="command")

    # add
    p_add = sub.add_parser("add", help="Add a new archive entry")
    p_add.add_argument("--candidate-id",  required=True)
    p_add.add_argument("--score-before",  required=True, type=float)
    p_add.add_argument("--score-after",   required=True, type=float)
    p_add.add_argument("--status",        choices=["merged", "rejected", "deferred", "needs_approval", "auto_merge"], default=None)
    p_add.add_argument("--patch",         default=None, help="Unified diff string or path to .diff file")

    # list
    p_list = sub.add_parser("list", help="Show recent archive entries")
    p_list.add_argument("--limit", type=int, default=20)

    # status
    sub.add_parser("status", help="Show archive summary")

    # get-patch
    p_patch = sub.add_parser("get-patch", help="Get the diff for a specific generation")
    p_patch.add_argument("--gen-id", required=True, type=int)

    args = parser.parse_args()

    if args.command == "add":
        return cmd_add(args)
    elif args.command == "list":
        return cmd_list(args)
    elif args.command == "status":
        return cmd_status(args)
    elif args.command == "get-patch":
        return cmd_get_patch(args)
    else:
        parser.print_help()
        return 1


if __name__ == "__main__":
    sys.exit(main())
