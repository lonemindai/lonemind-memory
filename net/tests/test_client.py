"""Disposable integration including actual MCP stdio framing and erase."""
from harness import Env, SRC
import json
from pathlib import Path
import subprocess
import sys
import adapter


def cli(*args, ok=True):
    p = env.cli(*args)
    assert (p.returncode == 0) == ok, (p.stderr, p.stdout)
    return json.loads(p.stdout)


def rpc(method, **params):
    msg = dict(jsonrpc="2.0", method=method, params=params, id=1)
    proc.stdin.write(json.dumps(msg) + "\n")
    proc.stdin.flush()
    return json.loads(proc.stdout.readline())


def tool(name, **args):
    r = rpc("tools/call", name="lmnet_" + name, arguments=args)
    return json.loads(r["result"]["content"][0]["text"])


env = Env()
cache = env.tmp / "client"
approval = env.tmp / "approved.json"
env.cfg.update(client_dir=str(cache), approval=str(approval), note_root=str(env.tmp))
env.save_config()
key = "test/ink/colour"
marker = "cerulean-test-swatch"
try:
    env.start()
    proc = subprocess.Popen([sys.executable, "-B", str(SRC / "tools_stdio.py"), "--seat", "indigo"],
                            env=env.env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    assert rpc("initialize", protocolVersion="2025-03-26")["result"]["capabilities"] == {"tools": {}}
    assert len(rpc("tools/list")["result"]["tools"]) == 2
    assert "error" in rpc("tools/call", name="lmnet_read", arguments=dict(key=key, seat="amber"))
    assert not tool("read", key="work/ink/colour")["ok"]
    saved = cli("save", key, marker, "--source", "swatch")
    assert tool("read", key=key)["entry"]["seat"] == "amber"
    updated = tool("save", key=key, value=marker+"2", source="new", replaces=saved["op"])
    assert updated["ok"], updated
    stale = cli("save", key, "wrong", "--source", "old", "--replaces", saved["op"], ok=False)
    assert stale["current"]["value"] == marker+"2"
    assert cli("read", key)["entry"]["seat"] == "indigo"
    env.stop()
    cached = cli("read", key)
    print("offline", cached)
    assert cached["entry"]["value"] == marker+"2"
    assert cli("save", "test/ink/next", "rose", "--source", "swatch", ok=False)["detail"] == "queued, not stored"
    env.start()
    assert cli("read", "test/ink/next")["entry"]["value"] == "rose"
    assert cli("backup")["ok"]
    assert cli("save", "test/ink/lost", "aqua", "--source", "swatch")["ok"]
    assert cli("restore")["ok"]
    assert cli("read", "test/ink/lost")["entry"]["value"] == "aqua"
    print("queued recovery and restored generation replay OK")
    assert cli("read", key)["entry"]["value"] == marker+"2"
    def copies():
        return [p.name for p in cache.rglob("*") if p.is_file() and marker.encode() in p.read_bytes()]
    before = copies()
    print("before erase", before)
    assert any(n.startswith("head") for n in before)
    print("erase", cli("erase", key, "--source", "sample cleanup")["result"])
    after = tool("read", key=key)
    other = cli("read", key)
    print("MCP", after, "CLI", other, "cache files containing marker", copies())
    assert after["result"] == other["result"] == "none" and not copies()
    f = env.tmp / "test-blue.md"
    f.write_text("lake")
    approval.write_text(json.dumps(dict(erase_id=adapter.erase_id(env.cfg),
        files=[dict(seat="amber", file=f.name)])))
    assert cli("bridge")["ok"]
    env.stop()
    f.write_text("ocean")
    print("down", cli("bridge", ok=False))
    env.start()
    print("up", cli("bridge"))
    doc = "test/amber/" + f.name
    assert cli("read-doc", doc)["entry"]["body"] == "ocean"
    f.rename(env.tmp / "test-red.md")
    print("rename", cli("bridge"))
    assert cli("read-doc", doc)["entry"]["body"] == ""
    assert cli("read-doc", "test/amber/test-red.md")["result"] == "none"
    assert cli("bridge")["files"][f.name]["result"] == "unchanged"
    f.symlink_to(env.tmp / "test-red.md")
    assert not cli("bridge", ok=False)["ok"]
    assert cli("erase", doc, "--source", "cleanup")["ok"]
    assert cli("bridge", ok=False)["result"] == "renew-approval-after-erase"
    print("no duplicate removals, unlisted copy, symlink read or replay after erase")
finally:
    if "proc" in globals():
        proc.stdin.close()
        proc.wait(10)
    env.close()
