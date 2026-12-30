"""Unified 3-gate CI runner for Agent CI Suite v2.

Runs MCPLock (lock), TraceReplay (replay), and LoopLedger (ledger) in one pass,
normalizes findings and severities, evaluates --fail-on thresholds, and returns
a deterministic JSON-serializable report with exit codes:
  0 = all enabled gates passed
  1 = one or more enabled gates failed threshold
  2 = config / CLI / input error
"""
from __future__ import annotations

import json
import os
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from . import __version__
from .config import ConfigError, VALID_FAIL_ON, VALID_GATES, load_config, parse_gates_arg
from .mcplock import mcp_lock
from .tracereplay import trace_diff, trace_ingest
from .loopledger import loop_ledger

EXIT_PASS = 0
EXIT_FAIL = 1
EXIT_ERROR = 2

_SEVERITY_RANK = {"high": 3, "medium": 2, "low": 1}
_FAIL_ON_MIN_RANK = {"high": 3, "medium": 2, "low": 1, "any": 1}


class GateInputError(ValueError):
    """Raised when a gate's input file is missing, empty, or malformed."""


def _rel_label(path: str, base_dir: Optional[str] = None, fallback: Optional[str] = None) -> str:
    if fallback:
        return fallback.replace("\\", "/")
    if base_dir:
        try:
            rel = os.path.relpath(path, base_dir)
            if not rel.startswith(".."):
                return rel.replace("\\", "/")
        except ValueError:
            pass
    return os.path.basename(path) or path


def _severity_fails(severity: str, fail_on: str) -> bool:
    rank = _SEVERITY_RANK.get(severity, 1)
    min_rank = _FAIL_ON_MIN_RANK.get(fail_on, 3)
    return rank >= min_rank


def _count_severities(findings: Sequence[Dict[str, Any]]) -> Dict[str, int]:
    counts = {"high": 0, "medium": 0, "low": 0}
    for f in findings:
        sev = f.get("severity", "low")
        if sev in counts:
            counts[sev] += 1
    return counts


def _effective_fail_on(global_fail_on: str, fail_on_warning: bool) -> str:
    if fail_on_warning and global_fail_on == "high":
        return "medium"
    return global_fail_on


def _require_nonempty_file(path: str, label: str) -> None:
    if not os.path.exists(path):
        raise GateInputError("%s not found: %s" % (label, path))
    if os.path.isdir(path):
        raise GateInputError("%s is a directory, expected a file: %s" % (label, path))
    try:
        size = os.path.getsize(path)
    except OSError as exc:
        raise GateInputError("unable to stat %s (%s): %s" % (label, path, exc)) from exc
    if size == 0:
        raise GateInputError("%s is empty: %s" % (label, path))


def run_lock_gate(
    gate_cfg: Dict[str, Any],
    fail_on: str = "high",
    base_dir: Optional[str] = None,
    strict: bool = False,
) -> Dict[str, Any]:
    """Run the MCPLock schema/contract/poisoning gate."""
    t0 = time.perf_counter()
    lock_path = gate_cfg["lock_path"]
    lock_label = _rel_label(lock_path, base_dir, gate_cfg.get("lock_label"))

    _require_nonempty_file(lock_path, "MCPLock lockfile")
    try:
        lock_doc = mcp_lock.load_json_file(lock_path)
    except Exception as exc:
        raise GateInputError("failed to load lockfile %s: %s" % (lock_label, exc)) from exc

    fix_cmd = "agent-ci lock lock --snapshot <approved-tools.json> -o %s" % lock_label
    try:
        if gate_cfg.get("snapshot_path"):
            snap_path = gate_cfg["snapshot_path"]
            snap_label = _rel_label(snap_path, base_dir, gate_cfg.get("snapshot_label"))
            _require_nonempty_file(snap_path, "MCPLock snapshot")
            current_doc = mcp_lock.load_json_file(snap_path)
            fix_cmd = "agent-ci lock lock --snapshot %s -o %s" % (snap_label, lock_label)
        elif gate_cfg.get("config_path"):
            cfg_path = gate_cfg["config_path"]
            cfg_label = _rel_label(cfg_path, base_dir, gate_cfg.get("config_label"))
            _require_nonempty_file(cfg_path, "MCPLock config")
            current_doc, _probes = mcp_lock.capture_config(cfg_path, allow_exec=bool(gate_cfg.get("allow_exec", False)), timeout=15.0)
            fix_cmd = "agent-ci lock lock --config %s -o %s" % (cfg_label, lock_label)
        elif gate_cfg.get("stdio"):
            if not gate_cfg.get("allow_exec"):
                raise GateInputError("stdio probing requires allow_exec=True")
            probe = mcp_lock.probe_stdio(gate_cfg["stdio"])
            current_doc = mcp_lock.build_lock(probe)
            fix_cmd = "agent-ci lock lock --stdio %s --allow-exec -o %s" % (
                json.dumps(gate_cfg["stdio"]),
                lock_label,
            )
        else:
            raise GateInputError("lock gate missing snapshot_path, config_path, or stdio")
    except GateInputError:
        raise
    except Exception as exc:
        raise GateInputError("failed to load current MCP contract: %s" % exc) from exc

    try:
        if mcp_lock.is_fleet(lock_doc) or mcp_lock.is_fleet(current_doc):
            cur_servers = current_doc.get("servers", {}) if mcp_lock.is_fleet(current_doc) else current_doc
            lock_fleet = lock_doc if mcp_lock.is_fleet(lock_doc) else mcp_lock.build_fleet_lock({"default": lock_doc})
            result = mcp_lock.verify_fleet(lock_fleet, cur_servers)
        else:
            result = mcp_lock.verify_lock(lock_doc, current_doc)
    except Exception as exc:
        raise GateInputError("MCPLock verification error: %s" % exc) from exc

    native_to_sev = {
        "CRITICAL": "high",
        "BREAKING": "high",
        "WARNING": "medium",
        "INFO": "low",
    }
    findings: List[Dict[str, Any]] = []
    for c in mcp_lock.flatten_changes(result):
        native_sev = str(c.get("severity", "INFO")).upper()
        sev = native_to_sev.get(native_sev, "low")
        tool_name = str(c.get("tool") or "server")
        srv = c.get("server")
        msg = "%s: %s" % (tool_name, c.get("message", ""))
        if srv:
            msg = "[%s] %s" % (srv, msg)
        loc_parts = [str(x) for x in (srv, tool_name, c.get("location")) if x]
        findings.append({
            "gate": "lock",
            "rule_id": "lock.%s" % c.get("kind", "drift"),
            "severity": sev,
            "native_severity": native_sev,
            "message": mcp_lock.visible(msg),
            "artifact": lock_label,
            "location": "/".join(loc_parts) or tool_name,
            "remediation": fix_cmd,
            "properties": {
                "kind": c.get("kind"),
                "tool": tool_name,
                "server": srv,
                "rule": c.get("rule_id"),
                "evidence": mcp_lock.visible(c.get("evidence") or ""),
            },
        })

    eff_fail_on = _effective_fail_on(fail_on, bool(gate_cfg.get("fail_on_warning", False)))
    failed = any(_severity_fails(f["severity"], eff_fail_on) for f in findings)
    if strict:
        # --strict: an added tool or a description change fails the gate too
        for f in findings:
            if f["properties"].get("kind") in STRICT_LOCK_KINDS and f["severity"] == "medium":
                f["severity"] = "high"
                f["properties"]["strict_promoted"] = True
        failed = any(_severity_fails(f["severity"], eff_fail_on) for f in findings)
    counts = _count_severities(findings)
    dur_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    native_status = result.get("status", "CLEAN")

    if failed:
        summary = "%s (%d high, %d medium, %d low)" % (
            native_status, counts["high"], counts["medium"], counts["low"]
        )
    elif findings:
        summary = "%s below threshold (%d findings)" % (native_status, len(findings))
    else:
        summary = "CLEAN (0 contract drift or poisoning findings)"

    return {
        "gate": "lock",
        "status": "fail" if failed else "pass",
        "duration_ms": dur_ms,
        "finding_count": len(findings),
        "counts": counts,
        "summary": summary,
        "findings": findings,
        "fix_command": fix_cmd,
        "details": {
            "native_status": native_status,
            "native_counts": result.get("counts", {}),
            "lock_path": lock_label,
            "unversioned_drift": bool(result.get("unversioned_drift", False)),
        },
    }


def run_replay_gate(
    gate_cfg: Dict[str, Any],
    fail_on: str = "high",
    base_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """Run the TraceReplay deterministic trace regression gate."""
    t0 = time.perf_counter()
    pairs = gate_cfg.get("pairs") or []
    if not pairs:
        raise GateInputError("replay gate has no golden/candidate pairs")

    thresholds = gate_cfg.get("thresholds") or None
    check_results = bool(gate_cfg.get("check_results", False))

    native_to_sev = {"error": "high", "warning": "medium", "note": "low"}
    findings: List[Dict[str, Any]] = []
    pair_summaries: List[Dict[str, Any]] = []
    fix_commands: List[str] = []

    for pair in pairs:
        name = pair.get("name", "default")
        g_path = pair["golden"]
        c_path = pair["candidate"]
        g_label = _rel_label(g_path, base_dir, pair.get("golden_label"))
        c_label = _rel_label(c_path, base_dir, pair.get("candidate_label"))

        _require_nonempty_file(g_path, "TraceReplay golden trace (%s)" % name)
        _require_nonempty_file(c_path, "TraceReplay candidate trace (%s)" % name)

        try:
            g_cass = trace_diff.load_any(g_path)
            c_cass = trace_diff.load_any(c_path)
        except Exception as exc:
            raise GateInputError(
                "failed to load trace pair %r (%s vs %s): %s" % (name, g_label, c_label, exc)
            ) from exc
        for cass, lbl in ((g_cass, g_label), (c_cass, c_label)):
            if len(cass.get("steps") or []) == 0 and cass.get("warnings"):
                first_w = cass["warnings"][0]
                wmsg = first_w.get("message", "parse error") if isinstance(first_w, dict) else str(first_w)
                raise GateInputError("malformed trace %s: %s" % (lbl, wmsg))

        try:
            diff = trace_diff.diff_cassettes(
                g_cass,
                c_cass,
                thresholds=thresholds,
                check_results=check_results,
            )
        except Exception as exc:
            raise GateInputError("TraceReplay diff failed for pair %r: %s" % (name, exc)) from exc

        pair_fix = "agent-ci replay diff %s %s" % (g_label, c_label)
        pair_findings_count = 0
        for f in diff.get("findings", []):
            native_sev = str(f.get("severity", "note")).lower()
            sev = native_to_sev.get(native_sev, "low")
            ftype = str(f.get("type", "REGRESSION"))
            loc_bits = [name]
            if f.get("tool"):
                loc_bits.append(str(f["tool"]))
            if f.get("candidate_call") is not None:
                loc_bits.append("call:%s" % f["candidate_call"])
            elif f.get("golden_call") is not None:
                loc_bits.append("golden_call:%s" % f["golden_call"])
            findings.append({
                "gate": "replay",
                "rule_id": "replay.%s" % ftype,
                "severity": sev,
                "native_severity": native_sev,
                "message": "[%s] %s" % (name, f.get("message", ftype)),
                "artifact": c_label,
                "location": "/".join(loc_bits),
                "remediation": pair_fix,
                "properties": {
                    "pair": name,
                    "type": ftype,
                    "regression": bool(f.get("regression", False)),
                    "tool": f.get("tool"),
                    "golden": g_label,
                    "candidate": c_label,
                },
            })
            pair_findings_count += 1

        if pair_findings_count > 0 and pair_fix not in fix_commands:
            fix_commands.append(pair_fix)

        pair_summaries.append({
            "name": name,
            "golden": g_label,
            "candidate": c_label,
            "passed": bool(diff.get("passed", pair_findings_count == 0)),
            "finding_count": pair_findings_count,
            "benign_count": len(diff.get("benign", [])),
        })

    eff_fail_on = _effective_fail_on(fail_on, bool(gate_cfg.get("fail_on_warning", False)))
    failed = any(_severity_fails(f["severity"], eff_fail_on) for f in findings)
    counts = _count_severities(findings)
    dur_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    fix_cmd = fix_commands[0] if fix_commands else (
        "agent-ci replay diff %s %s"
        % (
            _rel_label(pairs[0]["golden"], base_dir, pairs[0].get("golden_label")),
            _rel_label(pairs[0]["candidate"], base_dir, pairs[0].get("candidate_label")),
        )
    )

    if failed:
        summary = "%d regression finding(s) across %d pair(s) (%d high, %d medium)" % (
            len(findings), len(pairs), counts["high"], counts["medium"]
        )
    elif findings:
        summary = "%d finding(s) below threshold across %d pair(s)" % (len(findings), len(pairs))
    else:
        summary = "PASS (%d pair(s) matched deterministically)" % len(pairs)

    return {
        "gate": "replay",
        "status": "fail" if failed else "pass",
        "duration_ms": dur_ms,
        "finding_count": len(findings),
        "counts": counts,
        "summary": summary,
        "findings": findings,
        "fix_command": fix_cmd,
        "details": {
            "pairs_checked": len(pairs),
            "pairs": pair_summaries,
        },
    }


def run_ledger_gate(
    gate_cfg: Dict[str, Any],
    fail_on: str = "high",
    base_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """Run the LoopLedger loop/thrash/retry-storm/token-burn budget gate."""
    t0 = time.perf_counter()
    trace_paths = gate_cfg.get("traces") or []
    trace_labels = gate_cfg.get("trace_labels") or trace_paths
    if not trace_paths:
        raise GateInputError("ledger gate has no trace paths")

    # Verify every configured path exists before scanning
    for p, lbl in zip(trace_paths, trace_labels):
        if not os.path.exists(p):
            raise GateInputError("LoopLedger trace path not found: %s" % lbl)

    files: List[str] = []
    seen_files = set()
    for p in trace_paths:
        for fpath in loop_ledger.iter_trace_files(p):
            rp = os.path.realpath(fpath)
            if rp not in seen_files:
                seen_files.add(rp)
                files.append(fpath)
    if not files:
        raise GateInputError("no trace files found in: %s" % ", ".join(trace_labels))

    fmt = gate_cfg.get("format")
    min_repeats = int(gate_cfg.get("min_repeats", 3))
    fail_patterns = list(gate_cfg.get("fail_on_patterns") or [])
    for pat in fail_patterns:
        if pat not in loop_ledger.PATTERNS:
            raise GateInputError(
                "unknown LoopLedger pattern %r (choose from %s)"
                % (pat, ", ".join(loop_ledger.PATTERNS))
            )

    results: List[Dict[str, Any]] = []
    for fpath in files:
        _require_nonempty_file(fpath, "LoopLedger trace file")
        try:
            res = loop_ledger.analyze_file(fpath, fmt=fmt, min_repeats=min_repeats)
        except Exception as exc:
            raise GateInputError(
                "failed to parse/analyze trace %s: %s" % (_rel_label(fpath, base_dir), exc)
            ) from exc
        # Reject files that produced 0 steps AND parse warnings/errors (malformed JSON/JSONL)
        pwarn = res.get("parse_warnings") or res.get("warnings") or []
        if res.get("total_steps", 0) == 0 and pwarn:
            first_pw = pwarn[0]
            pw_msg = first_pw.get("message", "parse error") if isinstance(first_pw, dict) else str(first_pw)
            raise GateInputError(
                "malformed trace %s: %s"
                % (_rel_label(fpath, base_dir), pw_msg)
            )
        results.append(res)

    summary_obj = loop_ledger.summarize_results(results)
    budget = loop_ledger.evaluate_budget(
        summary_obj,
        max_waste_pct=gate_cfg.get("max_waste_pct"),
        max_wasted_steps=gate_cfg.get("max_wasted_steps"),
        max_wasted_tokens=gate_cfg.get("max_wasted_tokens"),
        fail_on_pattern=fail_patterns or None,
    )

    fix_cmd = "agent-ci ledger budget %s" % " ".join(trace_labels)
    if gate_cfg.get("max_waste_pct") is not None:
        fix_cmd += " --max-waste-pct %s" % gate_cfg["max_waste_pct"]
    if fail_patterns:
        fix_cmd += " --fail-on-pattern %s" % ",".join(fail_patterns)

    findings: List[Dict[str, Any]] = []
    fail_pattern_set = set(fail_patterns)
    for res in results:
        src = res.get("source") or "trace"
        art = _rel_label(src, base_dir)
        for f in res.get("findings", []):
            pat = str(f.get("pattern", "unknown"))
            if pat in fail_pattern_set:
                sev = "high"
            elif pat in loop_ledger.LOOP_PATTERNS:
                # repeated calls / cycles fail on their own, independent of the waste budget
                sev = "high"
            elif pat in ("retry_storm", "ping_pong_handoff"):
                sev = "medium"
            else:
                sev = "low"
            msg = "%s (steps %s-%s, %d wasted step(s), %d wasted tokens)" % (
                f.get("detail", pat),
                f.get("step_start"),
                f.get("step_end"),
                f.get("wasted_step_count", 0),
                f.get("wasted_tokens", 0),
            )
            findings.append({
                "gate": "ledger",
                "rule_id": "ledger.%s" % pat,
                "severity": sev,
                "native_severity": pat,
                "message": msg,
                "artifact": art,
                "location": "steps:%s-%s" % (f.get("step_start"), f.get("step_end")),
                "remediation": fix_cmd,
                "properties": {
                    "pattern": pat,
                    "step_start": f.get("step_start"),
                    "step_end": f.get("step_end"),
                    "wasted_step_count": f.get("wasted_step_count", 0),
                    "wasted_tokens": f.get("wasted_tokens", 0),
                    "confidence": f.get("confidence"),
                    "agents": f.get("agents", []),
                },
            })

    # Emit explicit high finding for numeric budget violations (waste_step_pct / wasted_steps / wasted_tokens)
    for v in budget.get("violations", []):
        if "(--fail-on-pattern)" in v:
            continue
        findings.append({
            "gate": "ledger",
            "rule_id": "ledger.budget_exceeded",
            "severity": "high",
            "native_severity": "FAIL",
            "message": "LoopLedger waste budget exceeded: %s" % v,
            "artifact": _rel_label(files[0], base_dir),
            "location": "budget",
            "remediation": fix_cmd,
            "properties": {
                "violation": v,
                "waste_step_pct": summary_obj.get("waste_step_pct", 0.0),
                "wasted_steps": summary_obj.get("wasted_steps", 0),
                "wasted_tokens": summary_obj.get("wasted_tokens", 0),
            },
        })

    failed = (budget.get("verdict") == "FAIL") or any(
        _severity_fails(f["severity"], fail_on) for f in findings
    )
    counts = _count_severities(findings)
    dur_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    waste_pct = summary_obj.get("waste_step_pct", 0.0)
    wasted_steps = summary_obj.get("wasted_steps", 0)
    wasted_tokens = summary_obj.get("wasted_tokens", 0)
    if failed:
        summary = "FAIL (%.1f%% waste, %d wasted steps, %d wasted tokens across %d trace(s))" % (
            waste_pct, wasted_steps, wasted_tokens, len(results)
        )
    elif findings:
        summary = "%s (%.1f%% waste, %d finding(s) below threshold across %d trace(s))" % (
            budget.get("verdict", "PASS"), waste_pct, len(findings), len(results)
        )
    else:
        summary = "PASS (0.0%% waste across %d trace(s), %d steps)" % (
            len(results), summary_obj.get("total_steps", 0)
        )

    return {
        "gate": "ledger",
        "status": "fail" if failed else "pass",
        "duration_ms": dur_ms,
        "finding_count": len(findings),
        "counts": counts,
        "summary": summary,
        "findings": findings,
        "fix_command": fix_cmd,
        "details": {
            "traces_scanned": len(results),
            "total_steps": summary_obj.get("total_steps", 0),
            "wasted_steps": wasted_steps,
            "waste_step_pct": waste_pct,
            "wasted_tokens": wasted_tokens,
            "budget_verdict": budget.get("verdict"),
            "budget_violations": budget.get("violations", []),
        },
    }


def _skipped_gate(gate: str, reason: str = "not configured") -> Dict[str, Any]:
    return {
        "gate": gate,
        "status": "skipped",
        "duration_ms": 0.0,
        "finding_count": 0,
        "counts": {"high": 0, "medium": 0, "low": 0},
        "summary": "skipped (%s)" % reason,
        "findings": [],
        "fix_command": None,
        "details": {"reason": reason},
    }


def _error_gate(gate: str, message: str, duration_ms: float) -> Dict[str, Any]:
    return {
        "gate": gate,
        "status": "error",
        "duration_ms": round(duration_ms, 2),
        "finding_count": 0,
        "counts": {"high": 0, "medium": 0, "low": 0},
        "summary": "error: %s" % message,
        "findings": [],
        "fix_command": None,
        "details": {"error": message},
    }


STRICT_LOCK_KINDS = ("tool_added", "description_changed", "parameter_description_changed")


def run_check(
    config: Dict[str, Any],
    fail_on: Optional[str] = None,
    gates: Optional[Sequence[str]] = None,
    strict: bool = False,
) -> Dict[str, Any]:
    """Run the unified 3-gate check for a validated config dict."""
    t0 = time.perf_counter()
    eff_fail_on = (fail_on or config.get("fail_on") or "high").lower()
    if eff_fail_on not in VALID_FAIL_ON:
        raise ConfigError("fail_on must be one of %s" % ", ".join(VALID_FAIL_ON))

    requested = list(gates) if gates is not None else None
    if requested is not None:
        for g in requested:
            if g not in VALID_GATES:
                raise ConfigError("unknown gate %r" % g)
            if not config["gates"][g].get("enabled"):
                raise ConfigError(
                    "gate %r was explicitly requested via --gates but is not configured/enabled" % g
                )

    base_dir = config.get("base_dir")
    runners = {
        "lock": run_lock_gate,
        "replay": run_replay_gate,
        "ledger": run_ledger_gate,
    }

    gate_results: Dict[str, Dict[str, Any]] = {}
    all_findings: List[Dict[str, Any]] = []
    any_error = False
    any_fail = False

    for g in VALID_GATES:
        g_cfg = config["gates"][g]
        if requested is not None and g not in requested:
            gate_results[g] = _skipped_gate(g, "excluded by --gates")
            continue
        if not g_cfg.get("enabled"):
            reason = "disabled" if g_cfg.get("configured") else "not configured"
            gate_results[g] = _skipped_gate(g, reason)
            continue

        gt0 = time.perf_counter()
        try:
            res = runners[g](g_cfg, fail_on=eff_fail_on, base_dir=base_dir, strict=strict) if g == "lock" else runners[g](g_cfg, fail_on=eff_fail_on, base_dir=base_dir)
        except GateInputError as exc:
            res = _error_gate(g, str(exc), (time.perf_counter() - gt0) * 1000.0)
            any_error = True
        except Exception as exc:
            res = _error_gate(g, "unexpected error: %s" % exc, (time.perf_counter() - gt0) * 1000.0)
            any_error = True

        gate_results[g] = res
        all_findings.extend(res.get("findings", []))
        if res["status"] == "fail":
            any_fail = True

    total_counts = _count_severities(all_findings)
    total_counts["total"] = len(all_findings)
    dur_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    if any_error:
        status = "error"
        exit_code = EXIT_ERROR
    elif any_fail:
        status = "fail"
        exit_code = EXIT_FAIL
    else:
        status = "pass"
        exit_code = EXIT_PASS

    return _sanitize_report({
        "schema_version": "2.0.0",
        "tool": "agent-ci",
        "version": __version__,
        "status": status,
        "exit_code": exit_code,
        "fail_on": eff_fail_on,
        "duration_ms": dur_ms,
        "counts": total_counts,
        "gates": gate_results,
        "findings": all_findings,
    })



def _sanitize_report(obj: Any) -> Any:
    """Render control and invisible characters in every report string as unicode escapes,
    so terminal, JSON, SARIF and PR-comment output cannot carry ANSI sequences or bidi overrides."""
    if isinstance(obj, str):
        return mcp_lock.visible(obj)
    if isinstance(obj, dict):
        return {k: _sanitize_report(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize_report(v) for v in obj]
    return obj


def explain_report(report: Dict[str, Any]) -> Dict[str, Any]:
    """Produce a concise, structured remediation guide from a unified report or single gate result."""
    if "gates" in report and isinstance(report["gates"], dict):
        gates = report["gates"]
        status = report.get("status", "unknown")
        findings = report.get("findings", [])
    elif "gate" in report:
        gates = {report["gate"]: report}
        status = report.get("status", "unknown")
        findings = report.get("findings", [])
    else:
        raise ValueError("unrecognized report object (expected unified report or gate result)")

    failed_gates = [g for g, r in gates.items() if r.get("status") in ("fail", "error")]
    actions: List[Dict[str, Any]] = []
    for g in failed_gates:
        r = gates[g]
        top_findings = [
            {
                "rule_id": f.get("rule_id"),
                "severity": f.get("severity"),
                "message": f.get("message"),
                "artifact": f.get("artifact"),
                "location": f.get("location"),
            }
            for f in r.get("findings", [])[:10]
        ]
        actions.append({
            "gate": g,
            "status": r.get("status"),
            "summary": r.get("summary"),
            "fix_command": r.get("fix_command"),
            "top_findings": top_findings,
        })

    if not failed_gates:
        headline = "All enabled Agent CI gates passed (%d total finding(s))." % len(findings)
    else:
        headline = "Agent CI %s: %d gate(s) need attention (%s)." % (
            status.upper(), len(failed_gates), ", ".join(failed_gates)
        )

    return {
        "status": status,
        "headline": headline,
        "failed_gates": failed_gates,
        "remediation": actions,
    }
