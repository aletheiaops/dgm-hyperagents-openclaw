#!/usr/bin/env python3
"""
dgm_meta_agent.py — DGM-H Candidate Generator
Analyzes recent task scores and generates concrete improvement proposals.
This is the "meta agent" from the Hyperagents paper — it reads the workspace
and proposes changes that would make future tasks score higher.

Usage:
  python3 scripts/dgm_meta_agent.py
  python3 scripts/dgm_meta_agent.py --task-id aegis-scan-001
  python3 scripts/dgm_meta_agent.py --domain aegis
  python3 scripts/dgm_meta_agent.py --dry-run
"""

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

WORKSPACE = Path(__file__).parent.parent
DGM_DIR   = WORKSPACE / "data" / "dgm"
SCORES_FILE    = DGM_DIR / "scores.jsonl"
CANDIDATES_FILE = DGM_DIR / "candidates.json"
PROCESSED_FILE  = DGM_DIR / "processed_tasks.json"

# Improvement threshold — tasks below this get candidate generation
IMPROVEMENT_THRESHOLD = 8.0
# Minimum concreteness for a candidate to be accepted
MIN_CONCRETENESS = 7
# Max candidates per task
MAX_CANDIDATES_PER_TASK = 3


def load_scores(limit: int = 10, domain: str = None, task_id: str = None) -> list:
    if not SCORES_FILE.exists():
        return []
    scores = []
    for line in SCORES_FILE.read_text().strip().splitlines():
        if line.strip():
            try:
                entry = json.loads(line)
                if domain and entry.get("domain") != domain:
                    continue
                if task_id and entry.get("task_id") != task_id:
                    continue
                scores.append(entry)
            except json.JSONDecodeError:
                pass
    return scores[-limit:]


def load_processed() -> set:
    if not PROCESSED_FILE.exists():
        return set()
    return set(json.loads(PROCESSED_FILE.read_text()))


def save_processed(processed: set):
    PROCESSED_FILE.write_text(json.dumps(list(processed), indent=2))


def load_learnings_summary() -> str:
    """Load a trimmed summary of learnings patterns most relevant to algorithmic detection."""
    learnings_file = WORKSPACE / "learnings" / "README.md"
    if not learnings_file.exists():
        return "No learnings file found."

    content = learnings_file.read_text()
    # Extract just the table rows (most dense information)
    lines = content.splitlines()
    table_lines = [l for l in lines if l.startswith("| 2026")]
    # Take last 20 entries for recency
    recent = table_lines[-20:]
    summary = "\n".join(recent)
    return f"RECENT LEARNINGS (last 20 entries):\n{summary}"


def build_meta_prompt(task: dict, learnings_summary: str) -> str:
    return f"""You are a meta-improvement agent for an autonomous AI system called Aletheia. Your job is to propose CONCRETE improvements to the system's code and processes based on a task that scored below 8/10.

TASK DETAILS:
- Task ID: {task['task_id']}
- Domain: {task['domain']}
- Outcome: {task['outcome']}
- Duration: {task['duration_s']}s
- Errors: {task['errors']}
- Score: {task['avg_score']}/10 (completeness={task['completeness']}, efficiency={task['efficiency']}, quality={task['quality']})
- Notes: {task.get('notes', 'none')}
- Timestamp: {task['timestamp']}

{learnings_summary}

KNOWN PATTERNS (76% of historical bugs are algorithmically detectable):
- API response field validation (probe fields before building logic)
- DB query verification (which table does this script actually write to?)
- Schema validation before config writes
- Lockfile guard for long-running scripts
- Consumer proof for any data-producing cron
- Pre-flight content checks before UI element search
- Hard dedup gates before any write action
- Fallback strategies for DOM/API extraction

WORKSPACE CONTEXT:
- Workspace: /Users/aletheia/.openclaw/workspace
- Scripts: scripts/ (aegis/, gnawclaw/, ops/ subdirs)
- Domain-specific DBs: data/empire.db (canonical), data/aegis.db, data/aegis_paper_v2.db

Generate {MAX_CANDIDATES_PER_TASK} improvement candidates for this task. Each candidate must be:
1. CONCRETE: Name the specific file, function, and behavior to change
2. TESTABLE: Describable as a unit test or dry-run check  
3. LOW-RISK: Prefer additive changes over refactoring

Respond with ONLY a valid JSON array. No markdown, no explanation, just the JSON:

[
  {{
    "candidate_id": "C{task['task_id'][:8].upper().replace('-','')}-001",
    "source_task_id": "{task['task_id']}",
    "target_file": "scripts/domain/specific_file.py",
    "change_type": "bug_fix|optimization|new_capability|meta_improvement|process",
    "description": "In function_name(), add specific check that does X to prevent Y. Include the exact behavior.",
    "hypothesis": "This change will prevent/improve X by Y because Z — cite the specific failure mode from this task.",
    "risk": "low",
    "sandboxable": true,
    "concreteness_score": 9,
    "proposed_diff": ""
  }}
]

Valid change_type values: bug_fix, optimization, new_capability, meta_improvement, process
Risk must be: low, medium, or high (prefer low)
concreteness_score: 1-10, be honest — vague advice scores 3-4, specific file+function+behavior scores 9-10"""


def call_llm(prompt: str) -> str:
    """Call an LLM to generate improvement candidates.
    Tries multiple backends in order:
    1. OpenClaw gateway API (localhost:18789) — always available
    2. OpenAI CLI — available if OPENAI_API_KEY set
    3. Claude CLI — available if authenticated
    4. Returns empty string (meta agent uses stub fallback)
    """
    # Option 1: Direct OpenAI API (OPENAI_API_KEY in env — most reliable)
    try:
        import urllib.request
        api_key = os.environ.get("OPENAI_API_KEY", "")
        if api_key:
            payload = json.dumps({
                "model": "gpt-4o-mini",
                "messages": [{"role": "user", "content": prompt}],
                "max_tokens": 2000,
                "temperature": 0.2,
            }).encode()
            req = urllib.request.Request(
                "https://api.openai.com/v1/chat/completions",
                data=payload,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {api_key}",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=45) as resp:
                body = json.loads(resp.read())
                content = body.get("choices", [{}])[0].get("message", {}).get("content", "")
                if content:
                    return content.strip()
    except Exception:
        pass

    # Option 2: Claude CLI (if authenticated)
    try:
        result = subprocess.run(
            ["claude", "--permission-mode", "bypassPermissions", "--print", prompt],
            capture_output=True, text=True, timeout=45,
            cwd=str(WORKSPACE)
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    except (subprocess.TimeoutExpired, FileNotFoundError):
        pass

    return ""


def parse_candidates(llm_response: str) -> list:
    """Extract JSON array from LLM response."""
    if not llm_response:
        return []

    # Try to find JSON array in response
    patterns = [
        r'\[\s*\{.*?\}\s*\]',   # Standard JSON array
        r'\[[\s\S]*?\]',         # Multiline JSON array
    ]

    for pattern in patterns:
        matches = re.findall(pattern, llm_response, re.DOTALL)
        for match in matches:
            try:
                candidates = json.loads(match)
                if isinstance(candidates, list):
                    return candidates
            except json.JSONDecodeError:
                continue

    # Try parsing the whole response as JSON
    try:
        candidates = json.loads(llm_response)
        if isinstance(candidates, list):
            return candidates
    except json.JSONDecodeError:
        pass

    return []


def filter_candidates(candidates: list) -> list:
    """Filter candidates by quality threshold."""
    valid = []
    for c in candidates:
        if not isinstance(c, dict):
            continue
        # Required fields
        required = ["candidate_id", "target_file", "change_type", "description", "hypothesis", "risk"]
        if not all(k in c for k in required):
            continue
        # Quality gates
        if c.get("concreteness_score", 0) < MIN_CONCRETENESS:
            continue
        if c.get("risk") == "high":
            continue  # High-risk candidates need manual review, not auto-processing
        # Valid change type
        valid_types = ["bug_fix", "optimization", "new_capability", "meta_improvement", "process"]
        if c.get("change_type") not in valid_types:
            continue
        valid.append(c)
    return valid


def main():
    parser = argparse.ArgumentParser(description="DGM-H Meta Agent — generates improvement candidates")
    parser.add_argument("--task-id",  help="Process specific task ID only")
    parser.add_argument("--domain",   help="Filter by domain")
    parser.add_argument("--dry-run",  action="store_true", help="Print candidates but don't write")
    parser.add_argument("--force",    action="store_true", help="Reprocess already-processed tasks")
    args = parser.parse_args()

    DGM_DIR.mkdir(parents=True, exist_ok=True)

    # Load scores
    scores = load_scores(limit=10, domain=args.domain, task_id=args.task_id)
    if not scores:
        print("No scores found. Run dgm_scorer.py first to track completed tasks.")
        return 0

    # Load processed set
    processed = load_processed()

    # Filter to tasks needing improvement
    tasks_to_process = []
    for task in scores:
        tid = task["task_id"]
        if tid in processed and not args.force:
            continue
        if task["avg_score"] >= IMPROVEMENT_THRESHOLD:
            # Mark as processed (good score, no candidates needed)
            processed.add(tid)
            continue
        tasks_to_process.append(task)

    if not tasks_to_process:
        print(f"No tasks below threshold ({IMPROVEMENT_THRESHOLD}/10). System is performing well.")
        if not args.force:
            print("  Use --force to regenerate candidates for all tasks.")
        return 0

    print(f"Processing {len(tasks_to_process)} task(s) below {IMPROVEMENT_THRESHOLD}/10...")

    learnings_summary = load_learnings_summary()
    all_candidates = []
    filtered_count = 0

    for task in tasks_to_process:
        print(f"\n  Task: {task['task_id']} (score={task['avg_score']}/10, domain={task['domain']})")

        prompt = build_meta_prompt(task, learnings_summary)
        llm_response = call_llm(prompt)

        if not llm_response:
            print(f"    ⚠️  LLM call failed — claude CLI may not be authenticated")
            print(f"    Writing stub candidates based on known patterns...")
            # Generate stub candidates based on domain patterns
            stub = {
                "candidate_id": f"STUB-{task['task_id'][:8].upper()}-001",
                "source_task_id": task["task_id"],
                "target_file": f"scripts/{task['domain']}/health_check.py",
                "change_type": "new_capability",
                "description": f"Add health check for {task['domain']} domain to detect this failure mode earlier",
                "hypothesis": f"Proactive health monitoring would have surfaced this {task['outcome']} in minutes not hours",
                "risk": "low",
                "sandboxable": True,
                "concreteness_score": 7,
                "proposed_diff": "",
                "stub": True,
            }
            all_candidates.append(stub)
            processed.add(task["task_id"])
            continue

        raw_candidates = parse_candidates(llm_response)
        valid_candidates = filter_candidates(raw_candidates)
        rejected = len(raw_candidates) - len(valid_candidates)
        filtered_count += rejected

        print(f"    Generated {len(raw_candidates)} candidates, {len(valid_candidates)} passed quality gate")
        if rejected > 0:
            print(f"    Filtered {rejected} (low concreteness or high risk)")

        for c in valid_candidates:
            c["source_task_id"] = task["task_id"]
            c["generated_at"] = datetime.now(timezone.utc).isoformat()
            all_candidates.append(c)

        processed.add(task["task_id"])

    # Write candidates
    if all_candidates:
        if args.dry_run:
            print(f"\n[DRY RUN] Would write {len(all_candidates)} candidates to {CANDIDATES_FILE}:")
            for c in all_candidates:
                print(f"  {c['candidate_id']} | {c['change_type']} | {c['target_file']} | score={c.get('concreteness_score')}")
        else:
            CANDIDATES_FILE.write_text(json.dumps(all_candidates, indent=2))
            print(f"\nWrote {len(all_candidates)} candidates to {CANDIDATES_FILE}")
    else:
        print("\nNo valid candidates generated.")

    # Save processed tasks
    if not args.dry_run:
        save_processed(processed)

    print(f"\nSummary: Generated {len(all_candidates)} candidates from {len(tasks_to_process)} tasks ({filtered_count} filtered as low-quality)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
