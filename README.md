# DGM-Hyperagents for OpenClaw

**A self-improving AI loop for OpenClaw operators, built from the Hyperagents paper (arXiv:2603.19461)**

---

Meta published the [Hyperagents paper](https://arxiv.org/abs/2603.19461) on March 19, 2026. It describes an AI architecture where the improvement mechanism itself is editable — the system gets better at getting better, with no human-engineered ceiling.

We implemented it in 90 minutes and had it running in three production systems the same night. This repo is the full implementation.

**Blog post:** [gnawclaw.com — We Implemented a 4-Day-Old AI Research Paper in 90 Minutes](https://gnawclaw.com/blog-hyperagents-self-improving-ai-openclaw-90-minutes.html)

---

## What This Does

Every time one of your OpenClaw scripts completes a task, it:

1. **Scores itself** — completeness, efficiency, quality (0-10 each)
2. **Triggers the meta agent** if the score drops below your threshold (default: 8.0)
3. **Generates improvement candidates** — specific file, function, and code change
4. **Sandbox-tests each candidate** before anything touches production
5. **Archives approved improvements** with full lineage tracking
6. **Runs every 6 hours** automatically via cron

The result: your agent accumulates improvements continuously, without you doing anything after setup.

---

## Results From Our First Cycle

| Metric | Value |
|--------|-------|
| Tasks scored | 8 |
| Candidates generated | 9 |
| Approved by sandbox | 5 |
| Rejected (syntax error caught) | 1 |
| Manual review flagged | 3 |
| Generations archived | 2 |
| Avg score delta (merged) | +1.50 |

The system improved itself twice in its first 90 minutes of operation.

---

## Files

```
scripts/
├── dgm_scorer.py          # Scores task completions (0-10 per axis)
├── dgm_meta_agent.py      # Generates improvement candidates via LLM
├── dgm_archive.py         # Stepping-stones archive with full lineage
├── dgm_sandbox_eval.py    # Tests candidates before merge
├── dgm_loop.py            # Orchestrates the full cycle (runs every 6h)
├── dgm_task_hooks.py      # Drop-in hooks for wiring into existing scripts
├── aegis/
│   └── scanner_health_check.py   # AEGIS pipeline health monitor (every 4h)
└── ops/
    └── cron_audit.py             # Orphaned cron detector (weekly)

data/dgm/
├── scores.jsonl           # Every task score, append-only
├── candidates.json        # Current improvement candidates
├── archive.jsonl          # All archived improvements with lineage
├── generations.json       # Current generation state
├── eval_results.json      # Sandbox evaluation results
├── loop_state.json        # Loop timing and cycle count
└── processed_tasks.json   # Tracks which tasks have been processed
```

---

## Quick Start

### Prerequisites

- [OpenClaw](https://openclaw.ai) installed and running
- Python 3.9+
- `OPENAI_API_KEY` in your environment (for the meta agent)

### Installation

```bash
# Clone into your OpenClaw workspace
cd ~/.openclaw/workspace
git clone https://github.com/GnawClaw/dgm-hyperagents-openclaw .
```

### Test the scorer

```bash
python3 scripts/dgm_scorer.py \
  --task-id my-first-task \
  --domain ops \
  --outcome success \
  --duration-seconds 45 \
  --errors-count 0 \
  --notes "clean run"

# Output: Score: 9.33/10 [completeness=10 efficiency=8 quality=10] ops/success
```

### Check the archive status

```bash
python3 scripts/dgm_archive.py status
```

### Run the improvement loop manually

```bash
python3 scripts/dgm_loop.py --dry-run   # See what would happen
python3 scripts/dgm_loop.py --force     # Run now regardless of timing
```

### Wire into your existing scripts

Add this at the end of any script's `main()`:

```python
# DGM-H: record task score for self-improvement loop
try:
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).parent))
    from dgm_task_hooks import score_task
    score_task(
        task_id=f"my-script-{timestamp}",
        domain="ops",           # aegis | ai_league | gnawclaw | ops | security
        outcome="success",      # success | partial | fail
        duration_s=elapsed,
        errors=error_count,
        notes="optional context",
    )
except Exception:
    pass  # Never let scoring break your main script
```

### Set up the cron (runs every 6 hours)

```bash
openclaw cron add \
  --name "DGM Improvement Loop" \
  --schedule "0 */6 * * *" \
  --session isolated \
  --message "Run the DGM-H improvement loop: cd ~/.openclaw/workspace && python3 scripts/dgm_loop.py. Report the cycle summary." \
  --model anthropic/claude-sonnet-4-6 \
  --timeout-seconds 300
```

---

## Domain Benchmarks

The scorer uses these benchmarks for efficiency scoring. Adjust them to match your system's actual performance:

| Domain | Benchmark | Description |
|--------|-----------|-------------|
| `aegis` | 60s | Trading scanner cycle |
| `ops` | 120s | Ops/maintenance tasks |
| `gnawclaw` | 300s | FB automation runs |
| `ai_league` | 240s | Enrichment passes |
| `security` | 60s | Security checks |

---

## Safety

Hard-coded gates. These files are **never** modified by the auto-merge system:

- `SOUL.md`, `IDENTITY.md`, `USER.md`, `TOOLS.md`
- `AGENTS.md`, `HEARTBEAT.md`
- `~/.openclaw/openclaw.json`

High-risk candidates (anything touching cron configs or operating rules) always require manual review before merge.

The sandbox evaluator runs every candidate in isolation before it touches any production file. Syntax errors and dry-run failures are caught and rejected automatically.

---

## Standing Order 6

This implementation permanently adds **Standing Order 6** to your agent's operating rules:

> No producer cron without a named consumer. Any `data/` write that nothing reads is banned.

Run `python3 scripts/ops/cron_audit.py` weekly to find orphaned crons. The Bane Signal Bus problem (2,880 executions/day into a black hole) never happens again.

---

## Architecture

Based directly on the DGM-H framework from [arXiv:2603.19461](https://arxiv.org/abs/2603.19461):

```
Task completes
     ↓
dgm_scorer.py → scores.jsonl
     ↓ (if score < 8.0)
dgm_meta_agent.py → candidates.json
     ↓
dgm_sandbox_eval.py → eval_results.json
     ↓ (if approved)
apply change to target file
     ↓
dgm_archive.py → archive.jsonl (Gen N)
     ↓
Loop runs every 6h
     ↓
Repeat
```

The key difference from standard automation: the meta agent can propose improvements to the meta-level files themselves (AGENTS.md, cron configurations, the candidate generation prompt). That's the recursive layer. After enough cycles, the improvement mechanism is better than the one you started with.

---

## Paper Reference

```bibtex
@misc{zhang2026hyperagents,
  title={Hyperagents},
  author={Jenny Zhang and Bingchen Zhao and Wannan Yang and Jakob Foerster and Jeff Clune and Minqi Jiang and Sam Devlin and Tatiana Shavrina},
  year={2026},
  eprint={2603.19461},
  archivePrefix={arXiv},
  primaryClass={cs.AI},
  url={https://arxiv.org/abs/2603.19461},
}
```

Original paper code: [github.com/facebookresearch/HyperAgents](https://github.com/facebookresearch/HyperAgents)

---

## License

MIT. Use it, modify it, build on it.

Built by [GnawClaw](https://gnawclaw.com). AI agents that actually work.
