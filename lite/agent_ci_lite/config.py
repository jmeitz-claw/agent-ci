"""Configuration loader, validator, and path-safety guard for Agent CI Suite v2.

Supports agent-ci.json universally on Python 3.9+ (pure stdlib) and optionally
.toml files on Python 3.11+ via stdlib tomllib.
"""
from __future__ import annotations

import json
import os
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

VALID_GATES: Tuple[str, ...] = ("lock", "replay", "ledger")
VALID_FAIL_ON: Tuple[str, ...] = ("high", "medium", "low", "any")
DEFAULT_CONFIG_NAMES: Tuple[str, ...] = ("agent-ci.json", "agent-ci.toml")


class ConfigError(ValueError):
    """Raised when configuration loading, validation, or path resolution fails."""


def _is_within_root(target_real: str, root_real: str) -> bool:
    try:
        common = os.path.commonpath([target_real, root_real])
    except ValueError:
        return False
    return common == root_real


def resolve_safe_path(
    raw_path: str,
    base_dir: str,
    workspace_root: Optional[str] = None,
    allow_external_paths: bool = False,
    label: str = "path",
) -> str:
    """Resolve a configured file/dir path while blocking path traversal and symlink escapes.

    Raises ConfigError if the resolved path escapes workspace_root (unless
    allow_external_paths is explicitly enabled by the caller/CLI).
    """
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ConfigError("%s must be a non-empty string" % label)
    if "\x00" in raw_path:
        raise ConfigError("%s contains NUL byte" % label)

    root_dir = os.path.abspath(workspace_root or base_dir)
    root_real = os.path.realpath(root_dir)

    if os.path.isabs(raw_path):
        candidate = os.path.normpath(raw_path)
    else:
        candidate = os.path.normpath(os.path.join(os.path.abspath(base_dir), raw_path))

    candidate_real = os.path.realpath(candidate)

    if not allow_external_paths:
        if not _is_within_root(candidate_real, root_real):
            raise ConfigError(
                "%s %r resolves outside workspace root %r (blocked for path-traversal/symlink safety; "
                "pass --allow-external-paths to override)"
                % (label, raw_path, root_dir)
            )
    return candidate_real


def _load_raw_config(config_path: str) -> Dict[str, Any]:
    if not os.path.isfile(config_path):
        raise ConfigError("config file not found: %s" % config_path)
    lower = config_path.lower()
    try:
        with open(config_path, "rb") as fh:
            raw_bytes = fh.read()
    except OSError as exc:
        raise ConfigError("unable to read config %s: %s" % (config_path, exc)) from exc

    if not raw_bytes.strip():
        raise ConfigError("config file is empty: %s" % config_path)

    if lower.endswith(".toml"):
        if sys.version_info < (3, 11):
            raise ConfigError(
                "TOML configs require Python 3.11+ (stdlib tomllib); use agent-ci.json on Python 3.9/3.10"
            )
        import tomllib  # type: ignore[import-not-found]
        try:
            data = tomllib.loads(raw_bytes.decode("utf-8-sig"))
        except Exception as exc:
            raise ConfigError("invalid TOML in %s: %s" % (config_path, exc)) from exc
    else:
        try:
            data = json.loads(raw_bytes.decode("utf-8-sig"))
        except Exception as exc:
            raise ConfigError("invalid JSON in %s: %s" % (config_path, exc)) from exc

    if not isinstance(data, dict):
        raise ConfigError("config root must be a JSON object")
    return data


def _require_bool(val: Any, label: str) -> bool:
    if not isinstance(val, bool):
        raise ConfigError("%s must be a boolean" % label)
    return val


def _optional_float(val: Any, label: str) -> Optional[float]:
    if val is None:
        return None
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ConfigError("%s must be a number" % label)
    f = float(val)
    if f < 0:
        raise ConfigError("%s must be >= 0" % label)
    return f


def _optional_int(val: Any, label: str) -> Optional[int]:
    if val is None:
        return None
    if isinstance(val, bool) or not isinstance(val, int):
        raise ConfigError("%s must be an integer" % label)
    if val < 0:
        raise ConfigError("%s must be >= 0" % label)
    return val


def _parse_lock_gate(
    raw: Any,
    base_dir: str,
    workspace_root: str,
    allow_external_paths: bool,
) -> Dict[str, Any]:
    if raw is None:
        return {"configured": False, "enabled": False}
    if not isinstance(raw, dict):
        raise ConfigError("gates.lock must be an object")

    enabled = _require_bool(raw.get("enabled", True), "gates.lock.enabled")
    lock_raw = raw.get("lock_path")
    snap_raw = raw.get("snapshot_path")
    cfg_raw = raw.get("config_path")
    stdio_cmd = raw.get("stdio")
    allow_exec = _require_bool(raw.get("allow_exec", False), "gates.lock.allow_exec")
    fail_on_warning = _require_bool(raw.get("fail_on_warning", False), "gates.lock.fail_on_warning")

    has_inputs = any(x is not None for x in (lock_raw, snap_raw, cfg_raw, stdio_cmd))
    if not enabled or not has_inputs:
        return {"configured": has_inputs, "enabled": False}

    if not lock_raw:
        raise ConfigError("gates.lock.lock_path is required when lock gate is enabled")
    sources = [x for x in (snap_raw, cfg_raw, stdio_cmd) if x is not None]
    if len(sources) != 1:
        raise ConfigError(
            "gates.lock requires exactly one source: snapshot_path, config_path, or stdio"
        )

    lock_path = resolve_safe_path(
        lock_raw, base_dir, workspace_root, allow_external_paths, "gates.lock.lock_path"
    )
    snapshot_path = (
        resolve_safe_path(snap_raw, base_dir, workspace_root, allow_external_paths, "gates.lock.snapshot_path")
        if snap_raw is not None
        else None
    )
    config_path = (
        resolve_safe_path(cfg_raw, base_dir, workspace_root, allow_external_paths, "gates.lock.config_path")
        if cfg_raw is not None
        else None
    )
    if stdio_cmd is not None:
        if not isinstance(stdio_cmd, str) or not stdio_cmd.strip():
            raise ConfigError("gates.lock.stdio must be a non-empty command string")
        if not allow_exec:
            raise ConfigError("gates.lock.stdio requires allow_exec: true")

    return {
        "configured": True,
        "enabled": True,
        "lock_path": lock_path,
        "lock_label": str(lock_raw),
        "snapshot_path": snapshot_path,
        "snapshot_label": str(snap_raw) if snap_raw is not None else None,
        "config_path": config_path,
        "config_label": str(cfg_raw) if cfg_raw is not None else None,
        "stdio": stdio_cmd,
        "allow_exec": allow_exec,
        "fail_on_warning": fail_on_warning,
    }


def _parse_replay_gate(
    raw: Any,
    base_dir: str,
    workspace_root: str,
    allow_external_paths: bool,
) -> Dict[str, Any]:
    if raw is None:
        return {"configured": False, "enabled": False}
    if not isinstance(raw, dict):
        raise ConfigError("gates.replay must be an object")

    enabled = _require_bool(raw.get("enabled", True), "gates.replay.enabled")
    pairs_raw = raw.get("pairs")
    golden_raw = raw.get("golden")
    cand_raw = raw.get("candidate")
    check_results = _require_bool(raw.get("check_results", False), "gates.replay.check_results")
    fail_on_warning = _require_bool(raw.get("fail_on_warning", False), "gates.replay.fail_on_warning")
    thresholds_raw = raw.get("thresholds") or {}
    if not isinstance(thresholds_raw, dict):
        raise ConfigError("gates.replay.thresholds must be an object")
    thresholds: Dict[str, float] = {}
    for k, v in thresholds_raw.items():
        fv = _optional_float(v, "gates.replay.thresholds.%s" % k)
        if fv is not None:
            thresholds[str(k)] = fv

    has_inputs = bool(pairs_raw) or golden_raw is not None or cand_raw is not None
    if not enabled or not has_inputs:
        return {"configured": has_inputs, "enabled": False}

    pairs: List[Dict[str, str]] = []
    if pairs_raw is not None:
        if not isinstance(pairs_raw, list) or not pairs_raw:
            raise ConfigError("gates.replay.pairs must be a non-empty list")
        for idx, item in enumerate(pairs_raw):
            if not isinstance(item, dict):
                raise ConfigError("gates.replay.pairs[%d] must be an object" % idx)
            g = item.get("golden")
            c = item.get("candidate")
            if not g or not c:
                raise ConfigError("gates.replay.pairs[%d] requires golden and candidate" % idx)
            name = str(item.get("name") or ("pair-%d" % (idx + 1)))
            pairs.append({
                "name": name,
                "golden": resolve_safe_path(
                    g, base_dir, workspace_root, allow_external_paths, "gates.replay.pairs[%d].golden" % idx
                ),
                "golden_label": str(g),
                "candidate": resolve_safe_path(
                    c, base_dir, workspace_root, allow_external_paths, "gates.replay.pairs[%d].candidate" % idx
                ),
                "candidate_label": str(c),
            })
    else:
        if not golden_raw or not cand_raw:
            raise ConfigError("gates.replay requires both golden and candidate (or pairs)")
        pairs.append({
            "name": "default",
            "golden": resolve_safe_path(
                golden_raw, base_dir, workspace_root, allow_external_paths, "gates.replay.golden"
            ),
            "golden_label": str(golden_raw),
            "candidate": resolve_safe_path(
                cand_raw, base_dir, workspace_root, allow_external_paths, "gates.replay.candidate"
            ),
            "candidate_label": str(cand_raw),
        })

    return {
        "configured": True,
        "enabled": True,
        "pairs": pairs,
        "check_results": check_results,
        "fail_on_warning": fail_on_warning,
        "thresholds": thresholds,
    }


def _parse_ledger_gate(
    raw: Any,
    base_dir: str,
    workspace_root: str,
    allow_external_paths: bool,
) -> Dict[str, Any]:
    if raw is None:
        return {"configured": False, "enabled": False}
    if not isinstance(raw, dict):
        raise ConfigError("gates.ledger must be an object")

    enabled = _require_bool(raw.get("enabled", True), "gates.ledger.enabled")
    traces_raw = raw.get("traces")
    has_inputs = traces_raw is not None and (
        (isinstance(traces_raw, str) and bool(traces_raw.strip()))
        or (isinstance(traces_raw, list) and len(traces_raw) > 0)
    )
    if not enabled or not has_inputs:
        return {"configured": has_inputs, "enabled": False}

    if isinstance(traces_raw, str):
        trace_list = [traces_raw]
    elif isinstance(traces_raw, list):
        trace_list = traces_raw
    else:
        raise ConfigError("gates.ledger.traces must be a string or list of strings")

    resolved_traces: List[str] = []
    trace_labels: List[str] = []
    for idx, t in enumerate(trace_list):
        resolved_traces.append(
            resolve_safe_path(
                t, base_dir, workspace_root, allow_external_paths, "gates.ledger.traces[%d]" % idx
            )
        )
        trace_labels.append(str(t))

    fmt = raw.get("format")
    if fmt is not None and not isinstance(fmt, str):
        raise ConfigError("gates.ledger.format must be a string or null")

    min_repeats = _optional_int(raw.get("min_repeats", 3), "gates.ledger.min_repeats")
    if min_repeats is None or min_repeats < 2:
        raise ConfigError("gates.ledger.min_repeats must be >= 2")

    max_waste_pct = _optional_float(raw.get("max_waste_pct"), "gates.ledger.max_waste_pct")
    max_wasted_tokens = _optional_int(raw.get("max_wasted_tokens"), "gates.ledger.max_wasted_tokens")
    max_wasted_steps = _optional_int(raw.get("max_wasted_steps"), "gates.ledger.max_wasted_steps")

    fail_patterns_raw = raw.get("fail_on_patterns") or []
    if not isinstance(fail_patterns_raw, list) or not all(isinstance(p, str) for p in fail_patterns_raw):
        raise ConfigError("gates.ledger.fail_on_patterns must be a list of pattern names")

    return {
        "configured": True,
        "enabled": True,
        "traces": resolved_traces,
        "trace_labels": trace_labels,
        "format": fmt,
        "min_repeats": min_repeats,
        "max_waste_pct": max_waste_pct,
        "max_wasted_tokens": max_wasted_tokens,
        "max_wasted_steps": max_wasted_steps,
        "fail_on_patterns": [p.strip() for p in fail_patterns_raw if p.strip()],
    }


def load_config(
    config_path: Optional[str] = None,
    workspace_root: Optional[str] = None,
    allow_external_paths: bool = False,
) -> Dict[str, Any]:
    """Load and validate an agent-ci configuration file."""
    if config_path is None:
        cwd = os.path.abspath(workspace_root or os.getcwd())
        found = None
        for name in DEFAULT_CONFIG_NAMES:
            cand = os.path.join(cwd, name)
            if os.path.isfile(cand):
                found = cand
                break
        if found is None:
            raise ConfigError(
                "no config file found (looked for %s in %s; run 'agent-ci init' or pass --config)"
                % (", ".join(DEFAULT_CONFIG_NAMES), cwd)
            )
        config_path = found

    config_abs = os.path.abspath(config_path)
    base_dir = os.path.dirname(config_abs)
    ws_root = os.path.abspath(workspace_root or base_dir)
    raw = _load_raw_config(config_abs)

    return parse_config_dict(
        raw,
        base_dir=base_dir,
        workspace_root=ws_root,
        allow_external_paths=allow_external_paths,
        config_path=config_abs,
    )


def parse_config_dict(
    raw: Dict[str, Any],
    base_dir: str,
    workspace_root: Optional[str] = None,
    allow_external_paths: bool = False,
    config_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Validate an in-memory config dictionary and resolve all paths safely."""
    if not isinstance(raw, dict):
        raise ConfigError("config must be a JSON object")

    ws_root = os.path.abspath(workspace_root or base_dir)
    fail_on = str(raw.get("fail_on", "high")).lower()
    if fail_on not in VALID_FAIL_ON:
        raise ConfigError("fail_on must be one of %s (got %r)" % (", ".join(VALID_FAIL_ON), fail_on))

    gates_raw = raw.get("gates")
    if gates_raw is None:
        gates_raw = {}
    if not isinstance(gates_raw, dict):
        raise ConfigError("gates must be an object")

    unknown = sorted(set(gates_raw.keys()) - set(VALID_GATES))
    if unknown:
        raise ConfigError("unknown gate(s) in config: %s" % ", ".join(unknown))

    gates = {
        "lock": _parse_lock_gate(gates_raw.get("lock"), base_dir, ws_root, allow_external_paths),
        "replay": _parse_replay_gate(gates_raw.get("replay"), base_dir, ws_root, allow_external_paths),
        "ledger": _parse_ledger_gate(gates_raw.get("ledger"), base_dir, ws_root, allow_external_paths),
    }

    return {
        "version": raw.get("version", 2),
        "config_path": config_path,
        "base_dir": os.path.abspath(base_dir),
        "workspace_root": ws_root,
        "fail_on": fail_on,
        "gates": gates,
    }


def parse_gates_arg(raw: Optional[str]) -> Optional[List[str]]:
    """Parse --gates lock,replay,ledger into a validated list or None."""
    if raw is None:
        return None
    parts = [p.strip().lower() for p in raw.split(",") if p.strip()]
    if not parts:
        raise ConfigError("--gates must specify at least one gate (%s)" % ", ".join(VALID_GATES))
    bad = [p for p in parts if p not in VALID_GATES]
    if bad:
        raise ConfigError(
            "unknown gate(s) in --gates: %s (choose from %s)" % (", ".join(bad), ", ".join(VALID_GATES))
        )
    # preserve order, deduplicate
    seen: List[str] = []
    for p in parts:
        if p not in seen:
            seen.append(p)
    return seen


def starter_config() -> Dict[str, Any]:
    """Return a clean starter agent-ci.json dictionary for agent-ci init."""
    return {
        "version": 2,
        "fail_on": "high",
        "gates": {
            "lock": {
                "enabled": True,
                "lock_path": "mcp-lock.json",
                "snapshot_path": "mcp-snapshot.json",
                "fail_on_warning": False,
            },
            "replay": {
                "enabled": True,
                "pairs": [
                    {
                        "name": "primary-workflow",
                        "golden": "traces/golden.json",
                        "candidate": "traces/candidate.json",
                    }
                ],
                "check_results": False,
                "thresholds": {
                    "step_growth_pct": 20.0,
                    "token_growth_pct": 20.0,
                },
            },
            "ledger": {
                "enabled": True,
                "traces": ["traces/"],
                "min_repeats": 3,
                "max_waste_pct": 15.0,
                "fail_on_patterns": ["ping_pong_handoff", "retry_storm"],
            },
        },
    }
