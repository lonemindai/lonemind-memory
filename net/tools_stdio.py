"""MCP stdio transport. Seat is a launcher argument, never supplied by a model."""
import argparse
import json
import sys
import uuid

import adapter
import lmnet


def tool(name, fields, required):
    return dict(name=name, description=name.replace("_", " ") + " in test scope",
                inputSchema=dict(type="object", required=required, additionalProperties=False,
                                 properties={k: {"type": "string"} for k in fields}))


TOOLS = [tool("lmnet_read", ["key"], ["key"]),
         tool("lmnet_save", ["key", "value", "source", "replaces", "op"], ["key", "value", "source"])]


def dispatch(msg, cfg, seat):
    method = msg["method"]
    if method == "initialize":
        asked = msg["params"].get("protocolVersion")
        versions = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
        return dict(protocolVersion=asked if asked in versions else versions[-1], capabilities={"tools": {}},
                    serverInfo={"name": "net-local", "version": "1.0.0"})
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": TOOLS}
    if method != "tools/call":
        raise NotImplementedError()
    params = msg["params"]
    name = params["name"]
    schema = {t["name"]: t["inputSchema"] for t in TOOLS}[name]
    req = params.get("arguments", {}).copy()
    if (not set(schema["required"]) <= req.keys() <= schema["properties"].keys()
            or not all(isinstance(v, str) for v in req.values())):
        raise ValueError()
    if name == "lmnet_save":
        req.setdefault("op", uuid.uuid4().hex)
    result = adapter.call(cfg, dict(req, seat=seat, call=name.removeprefix("lmnet_")))
    return dict(isError=not result["ok"], content=[dict(type="text", text=json.dumps(result))])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--seat", required=True)
    seat = parser.parse_args().seat
    cfg = lmnet.client_config()
    if seat not in cfg["seats"] or seat == "partner" or "client_dir" not in cfg:
        parser.error("configured local client and seat required")
    for line in sys.stdin:
        reply = {"jsonrpc": "2.0", "id": None}
        try:
            msg = json.loads(line)
            if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
                raise ValueError()
            if "id" not in msg:
                continue
            reply["id"] = msg["id"]
            reply["result"] = dispatch(msg, cfg, seat)
        except json.JSONDecodeError:
            reply["error"] = dict(code=-32700, message="parse error")
        except NotImplementedError:
            reply["error"] = dict(code=-32601, message="method not found")
        except (ValueError, TypeError, AttributeError, KeyError):
            reply["error"] = dict(code=-32602, message="invalid parameters")
        except Exception:
            reply["error"] = dict(code=-32603, message="client failure")
        print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    main()
