"""Agent CI Suite Lite: combined local check across MCPLock, TraceReplay and LoopLedger."""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, List, Optional, Sequence

from . import __version__
from .config import ConfigError, VALID_FAIL_ON, load_config, parse_gates_arg, starter_config
from .demo import run_demo
from .runner import EXIT_ERROR, run_check

UPGRADE = ("Agent CI Suite Lite is free and MIT licensed. The paid edition adds the unified MCP server, SARIF, "
           "PR comments and step summaries, the GitHub Actions template, and the direct lock/replay/ledger "
           "commands: https://meitzcraft7.gumroad.com/l/fbftpk")
PAID_COMMANDS = {
    "mcp": "the unified MCP server",
    "lock": "the direct MCPLock commands",
    "replay": "the direct TraceReplay commands",
    "ledger": "the direct LoopLedger commands",
}
PAID_OPTIONS = {
    "--out-sarif": "SARIF output",
    "--out-md": "PR comment output",
    "--write-step-summary": "GitHub step summaries",
}



def _guard_output_path(path):
    """Refuse a relative output path that leaves the current directory, either through
    '..' or through a symlinked directory, so a hostile name cannot write outside the
    output directory. Absolute paths are an explicit choice by the caller and allowed."""
    p = os.fspath(path)
    if os.path.isabs(p):
        return
    root = os.path.realpath(os.getcwd())
    target = os.path.realpath(os.path.abspath(p))
    if target != root and not target.startswith(root + os.sep):
        raise OSError("output path %r resolves outside the current directory %r (use an absolute path to write elsewhere)" % (p, root))

def _atomic_write_text(path: str, text: str) -> None:
    """Write text via a temp file + os.replace so readers never see a partial file and
    concurrent writers never interleave. Cleans up the temp file on failure."""
    _guard_output_path(path)
    import tempfile
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".%s." % os.path.basename(path), suffix=".tmp", dir=parent or ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        try:
            mode = os.stat(path).st_mode & 0o777  # keep existing file permissions
        except OSError:
            cur = os.umask(0)
            os.umask(cur)
            mode = 0o666 & ~cur
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _write_json(path: str, obj: Any) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    import io
    buf = io.StringIO()
    json.dump(obj, buf, indent=2, sort_keys=True, ensure_ascii=False)
    buf.write("\n")
    _atomic_write_text(path, buf.getvalue())


def print_summary(report: dict) -> None:
    counts = report.get("counts", {})
    print("Agent CI %s (exit %s, fail_on=%s)" % (str(report.get("status", "?")).upper(), report.get("exit_code"),
                                                 report.get("fail_on")))
    for name, g in (report.get("gates") or {}).items():
        line = "  %-7s %-8s" % (name, g.get("status"))
        if g.get("summary"):
            line += " %s" % g["summary"]
        elif g.get("reason"):
            line += " %s" % g["reason"]
        print(line.rstrip())
    findings = report.get("findings") or []
    if findings:
        print("findings: %d" % len(findings))
        for f in findings[:15]:
            where = f.get("artifact") or f.get("location") or ""
            print("  [%-8s] %-7s %s %s" % (f.get("severity"), f.get("gate", ""), f.get("message", ""),
                                          ("(%s)" % where) if where else ""))
        if len(findings) > 15:
            print("  ... +%d more" % (len(findings) - 15))
    if counts:
        print("counts: %s" % json.dumps(counts, sort_keys=True))


def _cmd_check(args: argparse.Namespace) -> int:
    try:
        gates = parse_gates_arg(args.gates)
        cfg = load_config(
            config_path=args.config,
            workspace_root=args.workspace_root,
            allow_external_paths=bool(args.allow_external_paths),
        )
        report = run_check(cfg, fail_on=args.fail_on, gates=gates, strict=bool(getattr(args, "strict", False)))
    except ConfigError as exc:
        sys.stderr.write("agent-ci config error: %s\n" % exc)
        return EXIT_ERROR
    except Exception as exc:
        sys.stderr.write("agent-ci error: %s\n" % exc)
        return EXIT_ERROR
    if args.out_json:
        try:
            _write_json(args.out_json, report)
        except (OSError, ValueError) as exc:
            sys.stderr.write("agent-ci error: cannot write output: %s\n" % exc)
            return EXIT_ERROR
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False))
    elif not args.quiet:
        print_summary(report)
    return int(report["exit_code"])


def _cmd_init(args: argparse.Namespace) -> int:
    try:
        return _cmd_init_inner(args)
    except (OSError, ValueError) as exc:
        sys.stderr.write("agent-ci error: cannot write init files in %s: %s\n" % (args.dir, exc))
        return EXIT_ERROR


def _cmd_init_inner(args: argparse.Namespace) -> int:
    target = os.path.abspath(args.dir)
    try:
        os.makedirs(target, exist_ok=True)
    except OSError as exc:
        sys.stderr.write("agent-ci error: cannot create %s: %s\n" % (target, exc))
        return EXIT_ERROR
    cfg_path = os.path.join(target, "agent-ci.json")
    created: List[str] = []
    skipped: List[str] = []
    if os.path.exists(cfg_path) and not args.force:
        skipped.append(cfg_path)
    else:
        _write_json(cfg_path, starter_config())
        created.append(cfg_path)
    print(json.dumps({"created": created, "skipped": skipped}, indent=2))
    print("Edit agent-ci.json so each gate points at your lockfile, snapshots and traces, then run: agent-ci check")
    return 0


def _cmd_demo(args: argparse.Namespace) -> int:
    try:
        summary = run_demo(out_dir=args.out_dir)
    except (OSError, ValueError) as exc:
        sys.stderr.write("agent-ci error: cannot write demo output to %s: %s\n" % (args.out_dir, exc))
        return EXIT_ERROR
    print("Agent CI demo (workdir: %s)" % summary["out_dir"])
    for label in ("clean", "fail"):
        r = summary[label]
        print("  %-5s run: status=%s exit_code=%s findings=%s gates=%s" % (
            label, r["status"], r["exit_code"], r["findings"], json.dumps(r["gates"], sort_keys=True)))
    ok = summary["clean"]["exit_code"] == 0 and summary["fail"]["exit_code"] != 0
    print("demo: %s" % ("PASSED - clean run passed and the planted failure was caught" if ok else "FAILED"))
    return 0 if ok else 1


def _load_report(path):
    import sys as _sys
    if path == "-":
        raw = _sys.stdin.buffer.read()
        label = "<stdin>"
    else:
        label = path
        if not os.path.isfile(path):
            raise ValueError("report file not found: %s" % path)
        with open(path, "rb") as fh:
            raw = fh.read()
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError, RecursionError) as exc:
        raise ValueError("invalid JSON report %s: %s" % (label, exc))
    if not isinstance(data, dict):
        raise ValueError("report %s must be a JSON object" % label)
    return data


def _cmd_explain(args: argparse.Namespace) -> int:
    from .runner import explain_report
    try:
        report = _load_report(args.report)
        explanation = explain_report(report)
    except (OSError, ValueError) as exc:
        sys.stderr.write("agent-ci error: %s\n" % exc)
        return EXIT_ERROR
    print(json.dumps(explanation, indent=2, sort_keys=True, ensure_ascii=False))
    code = report.get("exit_code")
    if isinstance(code, int) and not isinstance(code, bool) and code in (0, 1, 2):
        return code
    return 1 if explanation.get("failed_gates") else 0


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="agent-ci",
        description="Agent CI Suite Lite: one local check across MCPLock, TraceReplay and LoopLedger.",
        epilog=UPGRADE,
    )
    p.add_argument("--version", action="version", version="agent-ci %s (lite)" % __version__)
    sub = p.add_subparsers(dest="command")

    p_check = sub.add_parser("check", help="Run all enabled gates in one pass")
    p_check.add_argument("--config", default=None, help="Path to agent-ci.json (default: auto-detect)")
    p_check.add_argument("--workspace-root", default=None, help="Workspace root for path safety checks")
    p_check.add_argument("--allow-external-paths", action="store_true", help="Allow config paths outside workspace root")
    p_check.add_argument("--out-json", default=None, help="Write unified JSON report to path")
    p_check.add_argument("--fail-on", choices=VALID_FAIL_ON, default=None, help="Minimum severity to fail on")
    p_check.add_argument("--strict", action="store_true",
                         help="Lock gate: also fail on an added tool or a description change (medium by default)")
    p_check.add_argument("--gates", default=None, help="Comma-separated gates to run (lock,replay,ledger)")
    p_check.add_argument("--json", action="store_true", help="Emit the full JSON report instead of the terminal summary")
    p_check.add_argument("--quiet", action="store_true", help="Suppress stdout report")

    p_explain = sub.add_parser("explain", help="Explain a saved check report and list remediation steps (JSON)")
    p_explain.add_argument("report", nargs="?", default="agent-ci-report.json",
                           help="Report written by 'agent-ci check --out-json' (default: agent-ci-report.json; '-' reads stdin)")

    p_init = sub.add_parser("init", help="Write a starter agent-ci.json in the target directory")
    p_init.add_argument("--dir", default=".", help="Target directory (default: current directory)")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing files")

    p_demo = sub.add_parser("demo", help="Run self-contained 3-gate demo (clean pass + planted failure)")
    p_demo.add_argument("--out-dir", default=None, help="Output directory for demo fixtures and reports")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    if args_list and args_list[0] in PAID_COMMANDS:
        sys.stderr.write("'%s' (%s) is part of the paid Agent CI Suite: https://meitzcraft7.gumroad.com/l/fbftpk\n"
                         % (args_list[0], PAID_COMMANDS[args_list[0]]))
        return EXIT_ERROR
    for arg in args_list[1:]:
        opt = arg.split("=", 1)[0]
        if opt in PAID_OPTIONS:
            sys.stderr.write("'%s' (%s) is part of the paid Agent CI Suite: https://meitzcraft7.gumroad.com/l/fbftpk\n"
                             % (opt, PAID_OPTIONS[opt]))
            return EXIT_ERROR
    parser = _build_parser()
    if not args_list:
        parser.print_help()
        return EXIT_ERROR
    args = parser.parse_args(args_list)
    if args.command == "check":
        return _cmd_check(args)
    if args.command == "init":
        return _cmd_init(args)
    if args.command == "demo":
        return _cmd_demo(args)
    if args.command == "explain":
        return _cmd_explain(args)
    parser.print_help()
    return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
