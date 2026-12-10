#!/usr/bin/env python3
"""Minimal MCP server (stdio, JSON-RPC) exposing one tool: blast_radius.

An agent harness can call the tool before editing a function and receive
the ranked blast radius as JSON. Implements initialize / tools/list /
tools/call — the surface an MCP client needs, nothing more.
"""
import json
import sys
from pathlib import Path

from blast import blast_radius

STORE = Path(__file__).parent / "graph.relate"
TOOLS = [{
    "name": "blast_radius",
    "description": "Return the ranked change-impact radius of a function: "
                   "transitive callers by hop distance, covering tests, "
                   "and co-change partners. Call before editing.",
    "inputSchema": {"type": "object",
                    "properties": {"target": {"type": "string"},
                                   "max_hops": {"type": "integer",
                                                "minimum": 1, "maximum": 10}},
                    "required": ["target"]},
}]


class RpcError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def handle(msg):
    method = msg.get("method", "")
    if method == "initialize":
        return {"protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "blast-radius", "version": "0.1.0"}}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        args = msg.get("params", {})
        if not isinstance(args, dict):
            raise RpcError(-32602, "params must be an object")
        if args.get("name") != "blast_radius":
            return {"content": [{"type": "text", "text": "unknown tool"}],
                    "isError": True}
        call_args = args.get("arguments", {})
        if not isinstance(call_args, dict):
            raise RpcError(-32602, "arguments must be an object")
        try:
            result = blast_radius(STORE, call_args.get("target", ""),
                                  max_hops=call_args.get("max_hops", 4))
        except (ValueError, OSError) as e:
            return {"content": [{"type": "text", "text": str(e)}],
                    "isError": True}
        return {"content": [{"type": "text", "text": json.dumps(result)}]}
    raise RpcError(-32601, f"unknown method: {method}")


def main():
    # One bad line must not end the session: before 2026-12-10 a
    # malformed JSON line or an out-of-range max_hops raised out of
    # main and every later request went unanswered.
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            print(json.dumps({"jsonrpc": "2.0", "id": None, "error":
                              {"code": -32700, "message": "parse error"}}),
                  flush=True)
            continue
        if not isinstance(msg, dict):
            print(json.dumps({"jsonrpc": "2.0", "id": None, "error":
                              {"code": -32600, "message": "invalid request"}}),
                  flush=True)
            continue
        if "id" not in msg:
            continue  # notification: no reply
        try:
            reply = {"jsonrpc": "2.0", "id": msg["id"],
                     "result": handle(msg)}
        except RpcError as e:
            reply = {"jsonrpc": "2.0", "id": msg["id"], "error":
                     {"code": e.code, "message": str(e)}}
        print(json.dumps(reply), flush=True)

if __name__ == "__main__":
    main()
