import argparse
import json
import os
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from filingqa import canonical, search, store


def _load_progress(done: int, total: int, accession: str) -> None:
    if done % 100 == 0 or done == total:
        print(f"loaded {done}/{total}", file=sys.stderr, flush=True)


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


def _ask(args) -> int:
    token = os.environ.get("FILINGQA_TOKEN")
    if not token:
        print("FILINGQA_TOKEN is required", file=sys.stderr)
        return 1

    try:
        from filingqa import ask, standin
        from filingqa.ledger import Ledger
        from filingqa.tools import Scope

        script = json.loads(args.script.read_text(encoding="utf-8"))
        result = ask.ask(
            args.question,
            Scope(("NVDA",), ("10-K",)),
            args.submission_id if args.submission_id is not None else str(uuid4()),
            standin.ScriptedProvider(script),
            args.store,
            Ledger(args.ledger),
            args.records,
            args.mcp_url,
            token,
            {
                "max_tool_calls": 8,
                "max_result_chars": 24000,
                "key_ttl_seconds": 300,
                "model": "stand-in",
                "instructions_version": "s1-1",
            },
        )
        if result["status"] != "ok":
            print(result.get("failure") or result["status"], file=sys.stderr)
            return 1
        question_id = result["question_id"]
        report = {
            "question_id": question_id,
            "status": result["status"],
            "outcome": result["outcome"],
            "record": str(args.records / f"{question_id}.json"),
        }
        print(canonical(report).decode("utf-8"))
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


def _serve_page(args) -> int:
    host = "127.0.0.1"
    try:
        import uvicorn

        from filingqa import server_http

        app = server_http.build_app(args.records, args.web)
        report = {"serving": "page", "host": host, "port": args.port}
        print(canonical(report).decode("utf-8"), flush=True)
        uvicorn.run(app, host=host, port=args.port, access_log=False)
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


def _search(args) -> int:
    path = Path(args.store)
    if not path.is_file():
        print(f"no store: {args.store}", file=sys.stderr)
        return 1

    try:
        with closing(store.open_store(path)) as db:
            items = search.search_text(
                db, args.query, args.tickers, args.forms,
                k=args.k, snippet_chars=args.snippet_chars, mode=args.mode,
            )
    except sqlite3.Error as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if args.text:
        if not items:
            print("no results")
        for rank, item in enumerate(items, start=1):
            snippet = re.sub(r"\s+", " ", item["text"])
            print(rank, item["ticker"], item["form"], item["filed"], item["handle"], snippet, sep="\t")
        return 0

    report = {
        "query": args.query,
        "words": search.query_words(args.query),
        "mode": args.mode,
        "items": items,
    }
    print(canonical(report).decode("utf-8"))
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="filingqa")
    commands = parser.add_subparsers(dest="command", required=True)
    load = commands.add_parser("load")
    load.add_argument("--extractions", type=Path, required=True)
    load.add_argument("--out", type=Path, required=True)
    selection = load.add_mutually_exclusive_group(required=True)
    selection.add_argument("--allow", nargs="+")
    selection.add_argument("--allow-file", type=Path)
    selection.add_argument("--tickers", nargs="+")
    selection.add_argument("--all", action="store_true")
    load.add_argument("--root", type=Path)
    load.add_argument("--progress", action="store_true")
    serve_mcp = commands.add_parser("serve-mcp")
    serve_mcp.add_argument("--store", type=Path, required=True)
    serve_mcp.add_argument("--ledger", type=Path, required=True)
    serve_mcp.add_argument("--port", type=int, required=True)
    serve_mcp.add_argument("--host", default="127.0.0.1")
    ask = commands.add_parser("ask")
    ask.add_argument("--script", type=Path, required=True)
    ask.add_argument("--question", required=True)
    ask.add_argument("--store", type=Path, required=True)
    ask.add_argument("--ledger", type=Path, required=True)
    ask.add_argument("--records", type=Path, required=True)
    ask.add_argument("--mcp-url", required=True)
    ask.add_argument("--submission-id")
    serve_page = commands.add_parser("serve-page")
    serve_page.add_argument("--records", type=Path, required=True)
    serve_page.add_argument("--port", type=int, required=True)
    serve_page.add_argument("--web", type=Path, default=Path(__file__).resolve().parents[1] / "web")
    search_command = commands.add_parser("search")
    search_command.add_argument("--store", required=True)
    search_command.add_argument("--query", required=True)
    search_command.add_argument("--tickers", nargs="+")
    search_command.add_argument("--forms", nargs="+")
    search_command.add_argument("--k", type=int, default=5, metavar="1..50")
    search_command.add_argument("--mode", choices=("all", "any"), default="all")
    search_command.add_argument("--snippet-chars", type=int, default=300)
    search_command.add_argument("--text", action="store_true")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(bool(exc.code))

    if args.command == "serve-mcp":
        return _serve_mcp(args)
    if args.command == "ask":
        return _ask(args)
    if args.command == "serve-page":
        return _serve_page(args)
    if args.command == "search":
        if not 1 <= args.k <= 50:
            print("--k must be between 1 and 50", file=sys.stderr)
            return 1
        return _search(args)

    if args.root is not None:
        try:
            store.use_root(args.root)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1

    allow = args.allow
    if args.allow_file is not None:
        try:
            with args.allow_file.open(encoding="utf-8") as source:
                lines = (line.strip() for line in source)
                allow = list(dict.fromkeys(line for line in lines if line and not line.startswith("#")))
        except FileNotFoundError:
            print(f"no allow file: {args.allow_file}", file=sys.stderr)
            return 1
        except (OSError, UnicodeError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    elif args.tickers is not None or args.all:
        try:
            allow = store.select_accessions(args.tickers)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1

    try:
        if args.progress:
            report = store.load(args.extractions, args.out, allow, progress=_load_progress)
        else:
            report = store.load(args.extractions, args.out, allow)
    except store.LoadRefused as exc:
        print(exc.reason, file=sys.stderr)
        return 1

    print(canonical(report).decode("utf-8"))
    return 0
