# Agent CI Suite v2 (`agent-ci`) — Real-World Open-Source Benchmark

Run on Monday, Dec 28, 2026 (EST) on Linux with Python 3.13.5 (`-W error`). Every number below is produced by running `agent-ci-kit/benchmark-oss/run_unified_benchmark.py` end-to-end through `agent_ci.runner.run_check`, `render_pr_comment`, and `to_sarif` / `validate_sarif`.

## Corpus

- **MCP Server Schemas:** 7 official `modelcontextprotocol/servers` v2.10.0 lockfiles (`everything`, `fetch`, `filesystem`, `git`, `memory`, `sequentialthinking`, `time`) and 28 real security/drift mutations (`M1` unversioned breaking schema, `M2` `readOnlyHint` downgrade, `M3` tool poisoning + bidirectional Unicode, `M4` cross-tool shadowing).
- **Coding-Agent Traces:** 120 real trajectories (5,027 total steps) from `nvidia/Open-SWE-Traces` v2.0 across 5 harnesses (`claudecode`, `minisweagent`, `opencode`, `openhands`, `sweagent`), of which 119 trajectories (4,981 steps) are naturally zero-waste clean baselines.

## 1. Clean Baseline Pass & Full-Corpus Throughput

| Benchmark Run | Corpus | Exit Code | False Positives | Wall-Clock | MCPLock | TraceReplay | LoopLedger | SARIF 2.1.0 | PR Marker |
|---|---|---:|---:|---:|---:|---:|---:|---|---|
| **Clean Baseline (`--fail-on any`)** | 7 MCP servers (fleet) + 119 clean OSS traces (4,981 steps) | `0` | **0** | **3,652.3 ms** | 104.2 ms | 2,441.9 ms | 1,105.8 ms | Valid (0 errors) | `<!-- agent-ci-gate -->` |
| **Full 120-Trace Throughput** | 7 MCP servers (fleet) + all 120 OSS traces (5,027 steps) | `0` | — | **3,388.8 ms** | 100.3 ms | 2,137.7 ms | 1,150.4 ms | Valid (0 errors) | `<!-- agent-ci-gate -->` |

- **Zero false positives** across all 3 gates simultaneously on the clean baseline even at the strictest `--fail-on any` threshold.
- Full 3-gate verification of 7 MCP server contracts + 120 real multi-step coding-agent traces completes in **~3.4 seconds** in pure Python stdlib with zero external dependencies.

## 2. Planted-Failure Precision & Recall (75 Labeled Real-World Cases)

Evaluated at default CI threshold (`--fail-on high`):

| Gate | Cases | TP | FP | TN | FN | Precision | Recall | F1 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **MCPLock** (7 clean v2.10.0 + 28 M1–M4 mutations) | 35 | 27 | 0 | 7 | 1 | **1.0000** | **0.9643** | **0.9818** |
| **TraceReplay** (10 clean OSS + 10 planted regressions) | 20 | 10 | 0 | 10 | 0 | **1.0000** | **1.0000** | **1.0000** |
| **LoopLedger** (10 clean OSS + 10 planted retry storms) | 20 | 10 | 0 | 10 | 0 | **1.0000** | **1.0000** | **1.0000** |
| **Overall Unified Suite** | **75** | **47** | **0** | **27** | **1** | **1.0000** | **0.9792** | **0.9895** |

*Note on the single FN (`upstream-sequentialthinking@v2.10.0-M2_readonly_hint_downgrade.json`):* `sequentialthinking` did not declare `readOnlyHint` in its baseline v2.10.0 contract, so adding `readOnlyHint: false` is classified by MCPLock as `WARNING` (`medium`) rather than `BREAKING` (`high`). Running with `--fail-on medium` or `gates.lock.fail_on_warning: true` flags it as a failure (28/28).

## 3. Combined 3-Gate Planted Failure

Single `agent-ci check` run combining a real MCP `M3` tool-poisoning + bidi mutation, a real `nvidia/Open-SWE-Traces` v2.0 trajectory with a planted decision/outcome regression, and a planted 5-repeat retry storm:

- **Exit code:** `1` (`status: fail`)
- **Gate statuses:** `lock: fail`, `replay: fail`, `ledger: fail`
- **Findings:** 26 total (15 high, 11 medium, 0 low)
- **Wall-clock time:** **47.1 ms**
- **SARIF 2.1.0:** Valid (`validate_sarif` = 0 errors, 26 results mapped to declared rules)
- **PR Comment:** Valid idempotent Markdown starting with `<!-- agent-ci-gate -->`

## Reproduce

```bash
python3 -W error agent-ci-kit/benchmark-oss/run_unified_benchmark.py
```

Raw artifacts are saved in `agent-ci-kit/benchmark-oss/run-output/` (`benchmark_summary.json`, `clean-baseline-*`, `combined-fail-*`).
