import sys, os, json, tempfile, io, threading
src = sys.argv[1]
sys.path.insert(0, src)
sys.path.insert(0, src)
from importlib import import_module as _im
_P = 'agent_ci_lite' if os.path.isdir(os.path.join(src, 'agent_ci_lite')) else 'agent_ci'
config, demo = _im(_P + '.config'), _im(_P + '.demo')
ll, tp = _im(_P + '.loopledger.loop_ledger'), _im(_P + '.loopledger.trace_parsers')
ti, td, re_ = _im(_P + '.tracereplay.trace_ingest'), _im(_P + '.tracereplay.trace_diff'), _im(_P + '.tracereplay.replay_engine')
TraceStep = tp.TraceStep
out = {}
def rec(name, fn):
    try:
        v = fn()
    except Exception as e:
        v = "EXC " + type(e).__name__ + ": " + str(e)[:150]
    out[name] = json.loads(json.dumps(v, sort_keys=True, default=repr))
T = tempfile.mkdtemp()
def cfg(name, gates, **kw):
    p = os.path.join(T, name + ".json")
    json.dump({"version": 2, "gates": gates}, open(p, "w"))
    def f():
        c = config.load_config(p, allow_external_paths=True, **kw)
        return c if isinstance(c, dict) else getattr(c, "__dict__", repr(c))
    rec("cfg/" + name, f)
cfg("stdio_empty", {"lock": {"lock_path": "l.json", "allow_exec": True, "stdio": ""}})
cfg("stdio_ws", {"lock": {"lock_path": "l.json", "allow_exec": True, "stdio": "   "}})
cfg("stdio_int", {"lock": {"lock_path": "l.json", "allow_exec": True, "stdio": 5}})
cfg("stdio_list", {"lock": {"lock_path": "l.json", "allow_exec": True, "stdio": ["x"]}})
cfg("stdio_ok", {"lock": {"lock_path": "l.json", "allow_exec": True, "stdio": "python s.py"}}, )
cfg("traces_int", {"ledger": {"traces": 5}})
cfg("traces_obj", {"ledger": {"traces": {"a": 1}}})
cfg("traces_empty", {"ledger": {"traces": []}})
cfg("traces_blank", {"ledger": {"traces": "  "}})
cfg("traces_none", {"ledger": {"enabled": True}})
cfg("traces_ok", {"ledger": {"traces": "t.json"}})
def dm():
    d = tempfile.mkdtemp()
    demo.run_demo(d)
    res = {}
    for root, _, fs in os.walk(d):
        for f in fs:
            res[os.path.relpath(os.path.join(root, f), d)] = json.load(open(os.path.join(root, f))) if f.endswith(".json") else open(os.path.join(root, f)).read()
    return res
rec("demo", dm)
S = TraceStep
for cmd in ["git status", "git log --oneline", "ls -la", "git commit -m x", "cat a && git diff", "cd x && git show"]:
    rec("ro/" + cmd, lambda cmd=cmd: ll.is_read_only(S(0, tool_name="bash", tool_args={"command": cmd})))
for nm in [None, "", "Bash", "Read_File"]:
    rec("sig/%r" % nm, lambda nm=nm: ll.call_signature(S(0, tool_name=nm, tool_args={"a": 1})))
def steps_tools(seq):
    return [S(i, tool_name=n, tool_args=a, kind="tool_call", role="assistant", tool_result="ok") for i, (n, a) in enumerate(seq)]
cyc = steps_tools([("read_file", {"p": "a"}), ("grep", {"q": "b"})] * 3 + [("read_file", {"p": "a"}), ("grep", {"q": "b"}), ("read_file", {"p": "a"}), ("grep", {"q": "b"})])
rec("cycles", lambda: ll._detect_cycles(cyc, cyc))
rec("analyze_cycles", lambda: ll.analyze_steps(cyc))
def hand(seq):
    st = []
    for i, (a, b) in enumerate(seq):
        st.append(S(i, agent_id=a, role="assistant", kind="handoff", handoff_to=b, tool_name="handoff"))
    return st
for nm, seq in {"pp": [("planner", "coder"), ("coder", "planner"), ("planner", "coder"), ("coder", "planner")],
                "pp3": [("a1", "a2"), ("a2", "a3"), ("a3", "a1"), ("a1", "a2")],
                "lin": [("a1", "a2"), ("a2", "a3")],
                "agentdefault": [("agent", "agent")]}.items():
    st = hand(seq)
    rec("handoffs/" + nm, lambda st=st: ll.detect_handoffs(st) if hasattr(ll, "detect_handoffs") else "nofn")
    rec("pingpong/" + nm, lambda st=st: ll.detect_ping_pong(st))
    rec("analyze_pp/" + nm, lambda st=st: ll.analyze_steps(st))
for cmd in ["pytest tests/test_a.py -q", "pytest 3 tests/x.py", "python -m pytest -k foo tests/y.py", "pytest --maxfail 2"]:
    rec("targets/" + cmd, lambda cmd=cmd: ll._test_targets(S(0, tool_name="bash", tool_args={"command": cmd})))
# done claims
def claims():
    st = [S(0, role="user", text="fix it"),
          S(1, tool_name="read_file", tool_args={"p": "a"}, kind="tool_call", tool_result="x"),
          S(2, role="assistant", text="Done. The fix is complete."),
          S(3, tool_name="read_file", tool_args={"p": "a"}, kind="tool_call", tool_result="x"),
          S(4, role="assistant", text="I am done, task complete.")]
    return ll.analyze_steps(st)
rec("claims", claims)
res = ll.analyze_steps(cyc)
for lim in [0, 1, 2]:
    for v in [0, 1]:
        rec("budget/lim%s/v%s" % (lim, v), lambda lim=lim, v=v: ll.evaluate_budget(dict(res, wasted_steps=v), max_wasted_steps=lim))
        rec("budgettok/lim%s/v%s" % (lim, v), lambda lim=lim, v=v: ll.evaluate_budget(dict(res, wasted_tokens=v), max_wasted_tokens=lim))
for nm, content in {"typed": [{"type": "text", "text": "hello"}], "untyped": [{"text": "hello"}],
                    "other_typed": [{"type": "custom", "text": "hello"}], "img": [{"type": "image", "text": "x"}]}.items():
    rec("astext/" + nm, lambda content=content: tp._as_text(content))
    rec("parser/" + nm, lambda content=content: [s.to_dict() for s in tp.parse_trace_obj({"messages": [{"role": "user", "content": content}, {"role": "assistant", "content": "ok"}]}).steps])
for b, c in [(0, 0), (0, 1), (0, 0.5), (0, 2), (-1, 1), (None, 1), (2, 1)]:
    rec("growth/%s/%s" % (b, c), lambda b=b, c=c: td._growth(b, c))
class R(ti.Redactor):
    pass
rec("redact_email", lambda: ti.Redactor(emails=True).text("contact dev.user@example.com now"))
rec("redact_email_off", lambda: ti.Redactor(emails=False).text("contact dev.user@example.com now"))
fw = {
 "roles_and_types": [{"role": "user", "content": "hi"}, {"type": "ai", "content": "yo"}],
 "types_only": [{"type": "human", "content": "hi"}, {"type": "ai", "content": "yo"}],
 "roles_only": [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "yo"}],
 "handoff_to": [{"event": "handoff", "from": "a", "to": "b"}],
 "handoff_target": [{"event": "agent_handoff", "agent": "a", "target": "c"}],
 "handoff_recipient": [{"event": "handoff", "recipient": "d"}],
 "handoff_none": [{"event": "handoff"}],
}
for nm, items in fw.items():
    rec("fw/" + nm, lambda items=items: ti.parse_framework_jsonl(items, []))
    rec("fw_ingest/" + nm, lambda items=items: ti.ingest_text("\n".join(json.dumps(x) for x in items)))
mcp = [
 {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "read", "arguments": {"p": "a"}}},
 {"jsonrpc": "2.0", "id": 1, "result": {"content": "data"}},
 {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "write", "arguments": {}}},
 {"jsonrpc": "2.0", "id": 2, "error": {"code": -1, "message": "boom"}},
 {"jsonrpc": "2.0", "id": 9, "result": {"content": "orphan"}},
]
rec("mcp", lambda: ti.parse_mcp_jsonrpc(mcp, []))
rec("mcp_ingest", lambda: ti.ingest_text("\n".join(json.dumps(x) for x in mcp)))
gs = [{"kind": "llm", "text": "hi", "tokens": 7}, {"kind": "llm", "text": "x", "tokens": 0}, {"kind": "handoff", "handoff_to": "b"}, {"handoff_to": "c", "text": "t"}]
rec("generic", lambda: ti.parse_generic_steps(gs, []))
rec("generic_ingest", lambda: ti.ingest_text(json.dumps({"steps": gs}), fmt="generic_steps"))
cass = ti.ingest_text(json.dumps({"messages": [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "yo"}]}))
def recan(mod):
    c = json.loads(json.dumps(cass))
    for s in c.get("steps", []):
        if mod and s.get("kind") == "llm":
            s.pop("tokens_estimated", None)
    return ti.recanonicalize_cassette(c)
rec("recan", lambda: recan(False))
rec("recan_missing", lambda: recan(True))
exec(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "probe_extra.py")).read())
import re
def _n(x):
    if isinstance(x, str):
        x = re.sub(r'/tmp/tmp[A-Za-z0-9_]+', '/tmp/T', x)
        x = re.sub(r'"?(duration_ms|elapsed_s)"?: ?[0-9.]+', r': 0', x)
        x = re.sub(r'"?captured_at"?: ?"[^"]*"', 'captured_at: T', x)
        x = re.sub(r'"?recorded_at"?: ?"?[^"\n]*', 'recorded_at: T', x)
        x = re.sub(r'\*\*Recorded:\*\* [^\n]*', '**Recorded:** T', x)
        x = re.sub(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?', '<TS>', x)
        x = re.sub(r'[0-9]+\.[0-9]+ ?ms', '<MS> ms', x)
        x = re.sub(r'\b[0-9]+\.[0-9]+s\b', '<S>s', x)
        x = re.sub(r'/tmp/[A-Za-z0-9_\-]+-demo-[A-Za-z0-9_]+', '/tmp/demo-X', x)
        # Python-version differences: argparse help wrapping and the "optional arguments" heading (3.9)
        if x.lstrip().startswith("usage:"):
            x = " ".join(x.split()).replace("optional arguments:", "options:")
        return x
    if isinstance(x, dict):
        x = {k: ("<PY>" if k == "command" else v) for k, v in x.items()} if isinstance(x.get("command"), list) else x
        return {k: (0 if k in ('duration_ms', 'elapsed_s', 'recorded_at', 'created_at', 'generated_at') else ('T' if k == 'captured_at' else _n(v))) for k, v in x.items()}
    if isinstance(x, list):
        return [_n(v) for v in x]
    return x
print(json.dumps(_n(out), sort_keys=True, default=repr))
