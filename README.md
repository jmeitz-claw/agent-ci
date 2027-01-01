# Agent CI Suite Lite

Run one local check that catches MCP tool drift and poisoning, agent behavior changes, and agents stuck in loops.

Free and MIT licensed. Runs locally on your computer with Python 3.9+ and no dependencies. No account, no telemetry.

## Quickstart

```bash
pip install agent-ci-suite
agent-ci demo
agent-ci init
# point agent-ci.json at your lockfile, snapshots and traces
agent-ci check
```

## Detection changes in 2.0.1

- **Dropped tool calls (replay).** When a tool call recorded in the golden trace is missing from the candidate, the `TOOL_SEQUENCE_DRIFT` finding is now an error (high), so it fails `agent-ci check` at the default `fail_on: high`. Added or moved calls and argument drift stay warnings (medium); set `fail_on: medium` or `fail_on_warning: true` on the replay gate to fail on those too.
- **Outcome regressions (replay).** `OUTCOME_REGRESSION` fires when the golden outcome is success and the candidate outcome is failure. The outcome is read from `resolved`, `success`, `passed`, `status` or `outcome.status`. If the golden run had already failed, a failing candidate is not a regression.
- **Repeated calls and cycles (ledger).** Two loop patterns are detected on the calls themselves, regardless of tool results, and fail the gate on their own even when the wasted steps stay under `max_waste_pct`:
  - `repeated_call`: the same call made 3 or more times in a row (`min_repeats`) with identical or near-identical arguments (whitespace-only differences).
  - `call_cycle`: a cycle of 2 to 4 calls repeated 3 or more times with the same arguments.

  Neither is reported when the arguments differ only in pagination or line ranges, when a mutation happened between occurrences and the repeated call only reads (for example re-reading a file after an edit), or for repeated terminal-interrupt inputs such as `C-c`. These findings add no wasted steps, so waste percentages and budgets are unchanged.

## What's included

- `agent-ci init` writes a starter `agent-ci.json`.
- `agent-ci check` runs the three gates and prints a readable summary (add `--json` for the full report or `--out-json` to save it), with exit code 0 pass, 1 fail, 2 error.
- `agent-ci demo` builds fixtures, runs a clean pass and a planted failure.

## Upgrade

The paid edition adds the unified MCP server, SARIF output, PR comments and step summaries, the GitHub Actions template, and the direct `lock`, `replay` and `ledger` commands: [Agent CI Suite on Gumroad](https://meitzcraft7.gumroad.com/l/fbftpk).

Source and docs: [https://github.com/jmeitz-claw/agent-ci](https://github.com/jmeitz-claw/agent-ci)

## Lock drift severities

The lock gate compares the approved lockfile with the current MCP manifest. Severities follow what the change can do to an agent that trusted the locked definition:

| Change | Severity | Why |
| --- | --- | --- |
| `readOnlyHint` or `destructiveHint` flipped, in either direction | high (CRITICAL) | The safety label a client or approval policy relies on no longer matches the locked one. |
| Breaking input or output schema change (type change, new required parameter, removed property) | high | Calls or results that matched the locked contract can stop working. |
| `outputSchema` removed | high (BREAKING) | The declared output contract is dropped, so consumers lose their guarantee about results. |
| `outputSchema` added | medium (WARNING) | A new output contract appears; existing callers are not broken, but the contract changed. |
| Tool added | medium (WARNING) | A new capability appears that was never approved. |
| Tool or parameter description changed, adding instruction-like or hidden content | high (CRITICAL) | The edit adds text that may redirect the model or hide instructions from a reviewer (tool poisoning). |
| Tool or parameter description otherwise reworded or removed | medium (WARNING) | Descriptions steer the model, but ordinary text edits are routine. |

By default `check` fails on high findings, so added tools and plain description rewording are reported but do not fail the build. `agent-ci check --strict` promotes an added tool and any description change from medium to high, so they fail the build. `--strict` only affects the lock gate.

### Detecting instructions added to descriptions

The paid and Lite editions use the same detector. It compares each tool's previous and current description, title, and nested input and output schema descriptions. Only newly added signals raise the finding, and the finding message names the categories that matched:

- **Instructions to the model:** overriding earlier instructions ("ignore previous"), hiding actions from the user ("do not tell the user"), or steering tool use ("always call", "before using this tool").
- **Data requests:** imperative requests to read or send secrets, environment variables, files, or content from or to URLs.
- **Hidden content:** HTML comments, directive tags such as `<IMPORTANT>`, zero-width or bidirectional Unicode characters, and base64 blobs.
- **Sudden expansion:** a description grows by at least 100 characters and either doubles or grows by 300 or more, while adding several new imperative sentences.

These checks are heuristics and can miss unusual wording. Use `--strict` to fail the build on every description change. Plain rewording, formatting tags, documentation links, and removing an earlier suspicious phrase do not by themselves raise severity.
