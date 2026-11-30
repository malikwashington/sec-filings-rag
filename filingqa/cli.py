import argparse
import os
import sys
from pathlib import Path

from filingqa import canonical, store


def _serve_mcp(args) -> int:
    token = os.environ.get("FILINGQA_TOKEN")
    if not token:
        print("FILINGQA_TOKEN is required", file=sys.stderr)
        return 1

    try:
        import uvicorn

        from filingqa import server_mcp
        from filingqa.ledger import Ledger

        app = server_mcp.build_app(args.store, Ledger(args.ledger), token)
        report = {"serving": "mcp", "host": args.host, "port": args.port}
        print(canonical(report).decode("utf-8"), flush=True)
        uvicorn.run(app, host=args.host, port=args.port, access_log=False)
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="filingqa")
    commands = parser.add_subparsers(dest="command", required=True)
    load = commands.add_parser("load")
    load.add_argument("--extractions", type=Path, required=True)
    load.add_argument("--out", type=Path, required=True)
    load.add_argument("--allow", nargs="+", required=True)
    serve_mcp = commands.add_parser("serve-mcp")
    serve_mcp.add_argument("--store", type=Path, required=True)
    serve_mcp.add_argument("--ledger", type=Path, required=True)
    serve_mcp.add_argument("--port", type=int, required=True)
    serve_mcp.add_argument("--host", default="127.0.0.1")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(bool(exc.code))

    if args.command == "serve-mcp":
        return _serve_mcp(args)

    try:
        report = store.load(args.extractions, args.out, args.allow)
    except store.LoadRefused as exc:
        print(exc.reason, file=sys.stderr)
        return 1

    print(canonical(report).decode("utf-8"))
    return 0
