import argparse
import json
import os
import re
import secrets
import sqlite3
import subprocess
import sys
from contextlib import ExitStack, closing
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from filingqa import canonical, search, store


def _load_progress(done: int, total: int, accession: str) -> None:
    if done % 100 == 0 or done == total:
        print(f"loaded {done}/{total}", file=sys.stderr, flush=True)


def _index(args) -> int:
    from filingqa import embed, index

    if not Path(args.store).is_file():
        print(f"no store: {args.store}", file=sys.stderr)
        return 1
    store_path = Path(args.store)
    out = args.out
    had_output = out.exists()
    if had_output and out.samefile(store_path):
        print("index output is the store", file=sys.stderr)
        return 1

    embedded = False

    def progress(done: int, total: int) -> None:
        nonlocal embedded
        embedded = True
        if args.progress:
            print(f"embedded {done}/{total}", file=sys.stderr, flush=True)

    # Calls and provider-reported tokens of this run only: a resumed build
    # counts what it embedded, not what an earlier run did.
    # A fake embedder makes no calls and reports nothing, so it is not asked to.
    usage = {"calls": 0, "tokens": 0}
    try:
        embedder = embed.load_embedder(args.embedder)
        counted = None if isinstance(embedder, embed.FakeEmbedder) else usage
        report = index.build(store_path, out, embedder, batch=args.batch, progress=progress, usage=counted)
    except (ValueError, RuntimeError, embed.EmbedError, OSError, sqlite3.Error, KeyboardInterrupt) as exc:
        if not had_output and not embedded and out.is_file():
            out.unlink()
        if usage["calls"]:
            print(f"embedding calls made: {usage['calls']}, tokens: {usage['tokens']}", file=sys.stderr)
        print(str(exc) or "index build interrupted", file=sys.stderr)
        return 1

    from filingqa.record import embedding_cost_usd

    tokens = usage["tokens"]
    if usage["calls"] == 0:
        cost = "0"
    else:
        cost = None if tokens is None else embedding_cost_usd(embedder.name, tokens)
    report["embedding"] = {"model": embedder.name, "calls": usage["calls"], "tokens": tokens, "cost_usd": cost}
    print(canonical(report).decode("utf-8"))
    return 0


def _load_company_table(args):
    from filingqa import companies

    try:
        return companies.load(
            store_path=args.store,
            companies_path=args.companies,
            aliases_path=args.company_aliases,
        )
    except Exception as exc:
        print(f"company table not loaded: {exc}", file=sys.stderr)
        return None


def _serve_mcp(args) -> int:
    from filingqa import embed, index

    token = os.environ.get("FILINGQA_TOKEN")
    if not token:
        print("FILINGQA_TOKEN is required", file=sys.stderr)
        return 1

    if (args.index is None) != (args.embedder is None):
        print("give --index and --embedder together", file=sys.stderr)
        return 1
    if args.index is not None and not args.index.is_file():
        print(f"no index: {args.index}", file=sys.stderr)
        return 1

    try:
        import uvicorn

        from filingqa import server_mcp
        from filingqa.ledger import Ledger
        from filingqa.tools import SearchSettings

        search_options = {
            name: getattr(args, name)
            for name in ("mode", "collapse", "keep", "drop_names", "read_period")
            if getattr(args, name) is not None
        }
        report = {"serving": "mcp", "host": args.host, "port": args.port}
        app_options = {}
        if search_options or args.index is not None:
            embedder = embed.load_embedder(args.embedder) if args.embedder is not None else None
            settings = SearchSettings(**search_options, embedder=embedder)
            app_options.update(settings=settings, index_path=args.index)
        table = _load_company_table(args)
        report["companies"] = table.sha256 if table is not None else None
        app = server_mcp.build_app(
            args.store, Ledger(args.ledger), token,
            companies=table, soft_stop=True, quota=True, drop_served=True, **app_options,
        )
        if app_options:
            report["search"] = {
                "mode": settings.mode,
                "collapse": settings.collapse,
                "keep": settings.keep,
                "drop_names": settings.drop_names,
                "read_period": settings.read_period,
                "depth": settings.depth,
                "period_window": settings.period_window,
                "near_share": settings.near_share,
                "rrf_k": settings.rrf_k,
                "embedder": embedder.name if embedder is not None else None,
                "index_sha256": index.fingerprint(args.index) if args.index is not None else None,
            }
        print(canonical(report).decode("utf-8"), flush=True)
        search_index = getattr(getattr(app, "state", None), "search_index", None)
        try:
            uvicorn.run(app, host=args.host, port=args.port, access_log=False)
        finally:
            if search_index is not None:
                search_index.close()
    except index.IndexMismatch as exc:
        print(f"index mismatch: {exc.reason}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


_ASK_REQUIRED = ("question", "store", "ledger", "records", "mcp_url")


def _local_now() -> datetime:
    return datetime.now().astimezone()


def _helper_spend_today(records, now) -> Decimal:
    total = Decimal(0)
    today = now.date()
    for path in records.glob("*.json"):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(record, dict) or not isinstance(record.get("workflow"), dict):
            continue
        cost_usd = record["workflow"].get("cost_usd")
        if not isinstance(cost_usd, str):
            continue
        try:
            created = datetime.fromisoformat(record["created"])
            cost = Decimal(cost_usd)
            # astimezone interprets a naive timestamp as machine-local time.
            if cost.is_finite() and cost >= 0 and created.astimezone(now.tzinfo).date() == today:
                total += cost
        except (OSError, ValueError, TypeError, KeyError, ArithmeticError):
            continue
    return total


def _helper_daily_limit(value: str) -> Decimal:
    try:
        limit = Decimal(value)
        if limit.is_finite() and limit >= 0:
            return limit
    except InvalidOperation:
        pass
    raise argparse.ArgumentTypeError("expected a finite, non-negative decimal")


def _warn_missing_helper_key(args):
    if args.mode == "workflow" and not args.no_helpers and not os.environ.get("ANTHROPIC_API_KEY"):
        print("ANTHROPIC_API_KEY is missing or empty; workflow helpers are disabled", file=sys.stderr)


def _workflow_options(args, helper_call, rounds=None):
    resources = Path(__file__).with_name("resources")
    config = json.loads((resources / "workflow.json").read_text(encoding="utf-8"))
    defaults = config["defaults"]
    steps = ("needs", "judge", "enough")
    key = os.environ.get("ANTHROPIC_API_KEY")
    limit = None
    limit_usd = None
    if args.helper_daily_limit is not None:
        limit = Decimal(args.helper_daily_limit)
        limit_usd = format(limit, "f") if limit else "0"
        if "." in limit_usd:
            limit_usd = limit_usd.rstrip("0").rstrip(".")
    if args.no_helpers:
        reason = "disabled"
        note = "--no-helpers was given"
    elif not key:
        reason = "no_key"
        note = "no ANTHROPIC_API_KEY was set"
    elif limit is not None and _helper_spend_today(args.records, _local_now()) >= limit:
        reason = "daily_limit"
        note = f"the daily limit of ${limit_usd} was reached"
    else:
        reason = "key"
        note = None

    helpers = None
    if reason == "key":
        from filingqa import anthropic_client

        def helpers(model, system, user, schema, **options):
            client = anthropic_client.call if helper_call is None else helper_call
            options["price"] = config["prices"].get(model)
            return client(model, system, user, schema, api_key=key, effort="low", **options)

    models = {}
    for step in steps:
        name = f"{step}_model"
        override = getattr(args, name)
        models[name] = (defaults[name] if override is None else override) if helpers else "none"
    bounds = defaults["bounds"].copy()
    if rounds is None:
        rounds = getattr(args, "rounds", None)
    if rounds is not None:
        bounds["rounds"] = rounds
    if "per_company" not in bounds:
        bounds["per_company"] = defaults["per_company"]
    candidates = defaults["candidates"] if args.judge_candidates is None else args.judge_candidates
    options = {
        **models, "candidates": candidates, "bounds": bounds,
        "helpers": {
            "on": reason == "key", "reason": reason, "daily_limit_usd": limit_usd,
            "note": f"helper steps ran in code: {note}" if note else None,
        },
    }
    digests = {
        step: sha256(config["rubrics"][f"{step}-1"]["text"].encode("utf-8")).hexdigest()
        for step in steps
    }
    return helpers, options, {"mode": "workflow", **options, "rubric_sha256": digests}


def _live_ask_provider(args, api_key, question, tickers, *, table=None, workflow=None):
    from filingqa import openai_provider

    limits = {
        "max_tool_calls": 8 if args.max_tool_calls is None else args.max_tool_calls,
        "max_result_chars": 48000 if args.max_result_chars is None else args.max_result_chars,
    }
    if args.mode == "workflow":
        from filingqa import companies, retrieve_first

        helpers, options, retrieve = workflow
        per_call = 32000
        bounds = retrieve_first.Bounds(**options["bounds"])
        budget_table = table
        if not hasattr(table, "companies"):
            budget_table = companies.Table(
                companies=(), stored=frozenset(), sha256="",
                aliases={"names": {}, "ticker_words": (), "common_words": (), "sectors": {}},
            )
        derived = retrieve_first.workflow_budget(budget_table, question, tickers, bounds, per_call=per_call)
        for name in limits:
            typed = getattr(args, name)
            limits[name] = derived[name] if typed is None else min(typed, derived[name])
        budget = {**limits, "per_call": per_call, "derived": derived}

    resources = Path(__file__).with_name("resources")
    prices = json.loads((resources / "prices.json").read_text(encoding="utf-8"))
    metrics = list(json.loads((resources / "metrics.json").read_text(encoding="utf-8")))
    instructions = json.loads((resources / "instructions.json").read_text(encoding="utf-8"))
    suffix = "1r" if args.mode == "retrieve" else "1"
    if args.mode == "workflow":
        version = "s8-1w"
    elif f"s8-{suffix}" in instructions:
        version = f"s8-{suffix}"
    elif f"s4-{suffix}" in instructions:
        version = f"s4-{suffix}"
    else:
        version = f"s3-{suffix}"
    prompt = instructions[version]["text"].replace("{metrics}", ", ".join(metrics))
    prompt = prompt.replace("{max_tool_calls}", str(limits["max_tool_calls"]))
    settings = {
        "instructions": prompt,
        "instructions_version": version,
        "reply_schema": openai_provider.live_reply_schema(),
        "model": args.model,
        **limits,
        "key_ttl_seconds": 300,
        "scope_in_input": True,
        "fingerprint": store.cached_fingerprint,
    }
    extra = {"parallel_tool_calls": False, "reasoning": {"effort": "medium"}}
    if args.mode == "loop":
        extra["max_tool_calls"] = limits["max_tool_calls"] + 4
    if not args.no_output_cap:
        extra["max_output_tokens"] = 8000
    settings.update(ask_mode=args.mode, provider_extra=extra.copy(), retrieve=None)
    adapter = openai_provider.OpenAIProvider(
        api_key, args.model, prices=prices, timeout_seconds=args.timeout,
        transport=openai_provider.post_json, extra=extra,
    )
    provider = adapter
    if args.mode == "retrieve":
        from filingqa import retrieve_first

        retrieve = {"max_calls": min(8, limits["max_tool_calls"]), "all_words": args.all_words}
        settings["retrieve"] = retrieve
        provider = retrieve_first.RetrieveFirstProvider(provider, tickers, metrics, **retrieve)
    elif args.mode == "workflow":
        settings.update(per_call=per_call, retrieve=retrieve, budget=budget, quota=False)

        def latest(tickers, form):
            with closing(store.open_store(args.store)) as db:
                return search.latest_filing(db, list(tickers), form)

        def period(tickers, period):
            with closing(store.open_store(args.store)) as db:
                results = {}
                for ticker in tickers:
                    try:
                        results[ticker] = search.period_filings(db, ticker, period)
                    except ValueError:
                        results[ticker] = []
                return results

        provider = retrieve_first.WorkflowProvider(
            adapter, table, helpers, {**options, "budget": budget, "filings": {"latest": latest, "period": period}},
        )
    return provider, settings, adapter


def _workflow_error(detail: str | None, api_key: str) -> str | None:
    if not detail:
        return detail
    detail = detail.replace(api_key, "[key]")[:300]
    detail = re.sub(r"\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]", " ", detail)
    return detail.encode("utf-8", errors="replace").decode("utf-8")


def _log_workflow_stop(record: dict) -> None:
    if record["status"] != "ok":
        return
    stop = (record.get("workflow") or {}).get("stop")
    if isinstance(stop, dict):
        limits = stop["limits"]
        print(
            f"workflow stopped at {stop['step']}: {stop['cause']} "
            f"({stop['calls']} of {limits['max_tool_calls']} calls, "
            f"{stop['chars']} of {limits['max_result_chars']} characters)",
            file=sys.stderr,
        )


def _ask(args, *, helper_call=None) -> int:
    if (args.script is None) == (args.mode is None):
        print("give one of --script or --mode", file=sys.stderr)
        return 1

    live = args.mode is not None
    if live:
        for name in _ASK_REQUIRED:
            if getattr(args, name) is None:
                print(f"--{name.replace('_', '-')} is required with --mode", file=sys.stderr)
                return 1

        api_key = os.environ.get("OPENAI_API_KEY")
        if not api_key:
            print("OPENAI_API_KEY is required", file=sys.stderr)
            return 1

    token = os.environ.get("FILINGQA_TOKEN")
    if not token:
        print("FILINGQA_TOKEN is required", file=sys.stderr)
        return 1

    try:
        from filingqa import ask, standin
        from filingqa.ledger import Ledger
        from filingqa.tools import Scope

        tickers = tuple(args.tickers or (() if live else ("NVDA",)))
        forms = tuple(args.forms or (("10-K", "10-Q") if live else ("10-K",)))
        if args.mode == "workflow":
            table = _load_company_table(args)
            _warn_missing_helper_key(args)
            workflow = _workflow_options(args, helper_call)
            provider, settings, adapter = _live_ask_provider(
                args, api_key, args.question, tickers, table=table, workflow=workflow,
            )
            settings["companies"] = table
        elif live:
            from filingqa import companies

            provider, settings, adapter = _live_ask_provider(args, api_key, args.question, tickers)
            try:
                table = companies.load(
                    store_path=args.store,
                    companies_path=args.companies,
                    aliases_path=args.company_aliases,
                )
            except Exception as exc:
                if not tickers or any(
                    re.fullmatch(r"[A-Z][A-Z0-9.-]{0,11}", ticker) is None for ticker in tickers
                ):
                    print(f"company table not loaded: {exc}", file=sys.stderr)
                table = None
            settings["companies"] = table
        else:
            script = json.loads(args.script.read_text(encoding="utf-8"))
            provider = standin.ScriptedProvider(script)
            settings = {
                "max_tool_calls": 8,
                "max_result_chars": 24000,
                "key_ttl_seconds": 300,
                "model": "stand-in",
                "instructions_version": "s1-1",
                "ask_mode": "script",
                "provider_extra": None,
                "retrieve": None,
            }
        result = ask.ask(
            args.question,
            Scope(tickers, forms),
            args.submission_id if args.submission_id is not None else str(uuid4()),
            provider,
            args.store,
            Ledger(args.ledger),
            args.records,
            args.mcp_url,
            token,
            settings,
        )
        if result["status"] != "ok":
            failure = result.get("failure") or result["status"]
            if args.mode == "workflow" and result["status"] == "failed":
                detail = getattr(provider, "last_error", None)
                if detail is None and not hasattr(provider, "last_error"):
                    detail = adapter.last_error if failure == "provider_error" else None
                else:
                    detail = _workflow_error(detail, api_key)
            else:
                detail = adapter.last_error if live and failure == "provider_error" else None
            print(f"{failure}: {detail}" if detail else failure, file=sys.stderr)
            return 1
        if args.mode == "workflow":
            _log_workflow_stop(result)
        question_id = result["question_id"]
        report = {
            "question_id": question_id,
            "status": result["status"],
            "outcome": result["outcome"],
            "record": str(args.records / f"{question_id}.json"),
        }
        if live:
            report["tokens"] = result.get("tokens")
        print(canonical(report).decode("utf-8"))
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


def _probe_page_ledger(page_ledger, mcp_url, token) -> None:
    from httpx2 import ConnectError

    from filingqa import standin
    from filingqa.tools import Scope

    question_id = f"probe-{uuid4().hex}"
    key = secrets.token_hex(32)
    page_ledger.open_question(
        question_id, key, Scope((), ()), max_calls=1, max_chars=1,
        ttl_seconds=30, now=datetime.now(UTC),
    )
    try:
        standin.run_calls({
            "server_url": mcp_url,
            "server_label": "probe",
            "headers": {"Authorization": f"Bearer {token}", "X-Request-Key": key},
        }, [])
    except standin.ToolServerRefused as exc:
        messages = {
            "unknown_key": "The tool server does not know this page's ledger key. "
                           "Start the page and the tool server with the same --ledger file.",
            "closed": "The tool server's ledger has closed this page's key. "
                      "Start both with a fresh ledger file.",
            "expired": "This page's ledger key has expired on the tool server. "
                       "Start both with a fresh ledger file.",
            "http_401": f"token mismatch: the tool server at {mcp_url} refused the page's token; "
                        "check FILINGQA_TOKEN on both",
        }
        raise RuntimeError(messages.get(exc.reason, "The tool server refused the startup probe.")) from None
    except Exception as exc:
        connection_errors = (ConnectError, OSError)
        if isinstance(exc, connection_errors) or (
            isinstance(exc, ExceptionGroup) and exc.subgroup(connection_errors) is not None
        ):
            raise RuntimeError(f"tool server not reachable: {mcp_url}") from None
        raise RuntimeError(str(exc).replace(key, "[redacted]")) from None
    finally:
        page_ledger.close(question_id, now=datetime.now(UTC))


def _serve_page(args, *, helper_call=None) -> int:
    host = "127.0.0.1"
    app_options = {}
    if args.store is not None:
        app_options["store_path"] = args.store
    if args.mode is not None:
        for flag, value in (
            ("--store", args.store), ("--ledger", args.ledger), ("--mcp-url", args.mcp_url),
        ):
            if value is None:
                print(f"{flag} is required with --mode", file=sys.stderr)
                return 1
        api_key = os.environ.get("OPENAI_API_KEY")
        token = os.environ.get("FILINGQA_TOKEN")
        for name, value in (("OPENAI_API_KEY", api_key), ("FILINGQA_TOKEN", token)):
            if not value:
                print(f"{name} is required", file=sys.stderr)
                return 1

    try:
        import uvicorn

        from filingqa import server_http

        if args.mode is not None:
            from filingqa import ask, asker, ledger

            page_ledger = ledger.Ledger(args.ledger)
            _probe_page_ledger(page_ledger, args.mcp_url, token)
            table = _load_company_table(args)
            _warn_missing_helper_key(args)

            def run(question, scope, submission_id, rounds=None):
                workflow = None
                if args.mode == "workflow":
                    workflow = _workflow_options(args, helper_call, rounds=rounds)
                provider, settings, adapter = _live_ask_provider(
                    args, api_key, question, scope.tickers, table=table, workflow=workflow,
                )
                settings["companies"] = table
                record = ask.ask(
                    question, scope, submission_id, provider, args.store, page_ledger,
                    args.records, args.mcp_url, token, settings,
                )
                if args.mode == "workflow":
                    _log_workflow_stop(record)
                    detail = getattr(provider, "last_error", None)
                    if detail is not None or hasattr(provider, "last_error"):
                        return record, _workflow_error(detail, api_key)
                return record, adapter.last_error

            app_options.update(
                asker=asker.Asker(
                    run,
                    lookup=lambda submission_id: page_ledger.stored_record(submission_id),
                    reserved=lambda submission_id: page_ledger.is_reserved(submission_id),
                ),
                options={"mode": args.mode, "model": args.model},
            )

        app = server_http.build_app(args.records, args.web, **app_options)
        report = {"serving": "page", "host": host, "port": args.port}
        print(canonical(report).decode("utf-8"), flush=True)
        uvicorn.run(app, host=host, port=args.port, access_log=False)
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


def _search(args) -> int:
    from filingqa import embed, index

    if args.read_period and args.period is not None:
        print("use --period or --read-period, not both", file=sys.stderr)
        return 1
    for flag, value in (
        ("--depth", args.depth), ("--period-window", args.period_window), ("--rrf-k", args.rrf_k),
    ):
        if value is not None and value < 1:
            print(f"{flag} must be an integer of 1 or more", file=sys.stderr)
            return 1

    if (args.index is None) != (args.embedder is None):
        print("give --index and --embedder together", file=sys.stderr)
        return 1
    if args.mode in ("vector", "hybrid") and args.index is None:
        print(f"--mode {args.mode} requires --index and --embedder", file=sys.stderr)
        return 1

    path = Path(args.store)
    if not path.is_file():
        print(f"no store: {args.store}", file=sys.stderr)
        return 1
    index_path = Path(args.index) if args.index is not None else None
    if index_path is not None and not index_path.is_file():
        print(f"no index: {args.index}", file=sys.stderr)
        return 1

    try:
        options = {}
        if any(value is not None for value in (
            args.collapse, args.keep, args.drop_names, args.period,
            args.read_period, args.depth, args.period_window,
            args.index, args.rrf_k,
        )):
            options = {
                "collapse": args.collapse or "none",
                "keep": args.keep or "latest",
                "drop_names": bool(args.drop_names),
                "period": search.read_period(args.query) if args.read_period else args.period,
                "depth": args.depth or 100,
                "period_window": args.period_window or 50,
            }
        vector_options = {}
        if args.rrf_k is not None or index_path is not None:
            vector_options["rrf_k"] = args.rrf_k if args.rrf_k is not None else 10
        with ExitStack() as files:
            if index_path is not None:
                embedder = embed.load_embedder(args.embedder)
                opened_index = files.enter_context(closing(
                    index.open_index(index_path, store.fingerprint(path), embedder.name)
                ))
                vector_options.update(index=opened_index, embedder=embedder)
            db = files.enter_context(closing(store.open_store(path)))
            items = search.search_text(
                db, args.query, args.tickers, args.forms,
                k=args.k, snippet_chars=args.snippet_chars, mode=args.mode, **options, **vector_options,
            )
            if not args.text:
                words = search.query_words(args.query)
                if words and args.drop_names:
                    names = search.name_words(db, args.tickers)
                    words = [word for word in words if word not in names] or words
        if index_path is not None:
            options.update(index_sha256=opened_index.sha256, embedder=embedder.name,
                           rrf_k=vector_options["rrf_k"])
    except index.IndexMismatch as exc:
        print(f"index mismatch: {exc.reason}", file=sys.stderr)
        return 1
    except (sqlite3.Error, ValueError, OSError, embed.EmbedError) as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if args.text:
        if not items:
            print("no results")
        for rank, item in enumerate(items, start=1):
            snippet = re.sub(r"\s+", " ", item["text"])
            columns = [rank, item["ticker"], item["form"], item["filed"], item["handle"], snippet]
            repeats = item.get("repeats")
            matches = repeats if repeats is not None else item.get("similar")
            if matches is not None:
                count = matches["filings"]
                noun = "filing" if count == 1 else "filings"
                if repeats is not None:
                    columns.append(
                        f"same text in {count} {noun}, {repeats['first_filed']} to {repeats['last_filed']}"
                    )
                else:
                    columns.append(f"similar text in {count} {noun}")
            print(*columns, sep="\t")
        return 0

    report = {
        "query": args.query,
        "words": words,
        "mode": args.mode,
        "items": items,
    }
    if options:
        report["options"] = options
    print(canonical(report).decode("utf-8"))
    return 0


def _score_commit() -> str | None:
    try:
        git = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=Path(__file__).resolve().parent,
            capture_output=True,
            text=True,
        )
    except OSError:
        return None
    return (git.stdout.strip() or None) if git.returncode == 0 else None


def _score(args) -> int:
    from filingqa import embed, index, scorer

    if (args.index is None) != (args.embedder is None):
        print("give --index and --embedder together", file=sys.stderr)
        return 1
    if args.index is not None and not args.index.is_file():
        print(f"no index: {args.index}", file=sys.stderr)
        return 1

    try:
        index_options = {}
        if args.index is not None:
            index_options = {
                "index_path": args.index,
                "embedder": embed.load_embedder(args.embedder),
            }
        result = scorer.run(
            args.store, args.questions, cases_path=args.cases, gold_path=args.gold,
            aliases_path=args.aliases, ks=args.k, variants=args.variants, **index_options,
        )
        cases = result["cases"]
        gold = result["gold"]
        audit = {
            "when": datetime.now(UTC).isoformat(),
            "commit": _score_commit(),
            "store_sha256": result["store_sha256"],
            "questions_sha256": result["questions_sha256"],
            "cases_sha256": result["cases_sha256"],
            "gold_sha256": result["gold_sha256"],
            "scorer_version": result["scorer_version"],
            "mode": result["mode"],
            "ks": result["ks"],
            "total": result["summary"]["total"],
            "cases": {"pairs": cases["pairs"], "cases": cases["cases"]} if cases is not None else None,
            "gold": gold["entries"] if gold is not None else None,
            "out": args.out,
        }
        if args.index is not None:
            audit["index_sha256"] = result["index_sha256"]
            audit["embedder"] = result["embedder"]
        if args.variants is not None:
            audit["variants"] = {
                name: {
                    "by_style": variant["gold"]["by_style"],
                    "repetition": variant["repetition"],
                    "period": variant["period"],
                }
                for name, variant in result["variants"].items()
            }
        line = canonical(audit) + b"\n"
        Path(args.out).write_bytes(canonical(result) + b"\n")
        if args.audit is not None:
            args.audit.parent.mkdir(parents=True, exist_ok=True)
            with args.audit.open("ab") as audit_file:
                audit_file.write(line)
    except index.IndexMismatch as exc:
        print(f"index mismatch: {exc.reason}", file=sys.stderr)
        return 1
    except (FileNotFoundError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1

    sys.stdout.write(line.decode("utf-8"))
    return 0


def _verify_source(args) -> int:
    from filingqa import verify

    try:
        record = json.loads(args.record.read_text(encoding="utf-8"))
    except OSError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"could not parse record JSON: {exc}", file=sys.stderr)
        return 2

    if args.offline is not None:
        read = verify.local_reader(args.offline)
    else:
        contact = os.environ.get("SEC_CONTACT")
        if not contact:
            print("set SEC_CONTACT to a contact email; the SEC refuses undeclared clients", file=sys.stderr)
            return 2
        read = verify.sec_reader(contact)

    try:
        results = verify.verify(record, read)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    for line in verify.lines(results):
        print(line)
    return verify.exit_code(results)


def _add_live_options(parser):
    parser.add_argument("--mode", choices=("loop", "retrieve", "workflow"))
    parser.add_argument("--needs-model")
    parser.add_argument("--judge-model")
    parser.add_argument("--enough-model")
    parser.add_argument("--judge-candidates", type=int)
    parser.add_argument("--no-helpers", action="store_true")
    parser.add_argument("--helper-daily-limit", type=_helper_daily_limit)
    parser.add_argument("--model", default="gpt-6.2-sol")
    parser.add_argument("--timeout", type=float, default=180.0)
    parser.add_argument("--max-tool-calls", type=int)
    parser.add_argument("--max-result-chars", type=int)
    parser.add_argument("--no-output-cap", action="store_true")
    parser.add_argument("--all-words", action="store_true")


def main(argv=None, *, helper_call=None) -> int:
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
    index_command = commands.add_parser("index")
    index_command.add_argument("--store", required=True)
    index_command.add_argument("--out", type=Path, required=True)
    index_command.add_argument("--embedder", required=True)
    index_command.add_argument("--batch", type=int, default=256)
    index_command.add_argument("--progress", action="store_true")
    serve_mcp = commands.add_parser("serve-mcp")
    serve_mcp.add_argument("--store", type=Path, required=True)
    serve_mcp.add_argument("--ledger", type=Path, required=True)
    serve_mcp.add_argument("--port", type=int, required=True)
    serve_mcp.add_argument("--host", default="127.0.0.1")
    serve_mcp.add_argument("--index", type=Path)
    serve_mcp.add_argument("--embedder")
    serve_mcp.add_argument("--mode", choices=("all", "any", "vector", "hybrid"))
    serve_mcp.add_argument("--collapse", choices=("none", "exact", "near"))
    serve_mcp.add_argument("--keep", choices=("latest", "earliest"))
    serve_mcp.add_argument("--drop-names", action="store_true", default=None)
    serve_mcp.add_argument("--read-period", action="store_true", default=None)
    serve_mcp.add_argument("--companies", type=Path, metavar="FILE")
    serve_mcp.add_argument("--company-aliases", type=Path, metavar="FILE")
    ask = commands.add_parser("ask")
    ask.add_argument("--script", type=Path)
    _add_live_options(ask)
    ask.add_argument("--rounds", nargs="?", const="", metavar="1..5")
    ask.add_argument("--tickers", nargs="+")
    ask.add_argument("--companies", type=Path, metavar="FILE")
    ask.add_argument("--company-aliases", type=Path, metavar="FILE")
    ask.add_argument("--forms", nargs="+")
    ask_required = (
        ask.add_argument("--question"),
        ask.add_argument("--store", type=Path),
        ask.add_argument("--ledger", type=Path),
        ask.add_argument("--records", type=Path),
        ask.add_argument("--mcp-url"),
    )
    ask.add_argument("--submission-id")
    serve_page = commands.add_parser("serve-page")
    serve_page.add_argument("--records", type=Path, required=True)
    serve_page.add_argument("--port", type=int, required=True)
    serve_page.add_argument("--web", type=Path, default=Path(__file__).resolve().parents[1] / "web")
    serve_page.add_argument("--store", type=Path)
    serve_page.add_argument("--ledger", type=Path)
    serve_page.add_argument("--mcp-url")
    serve_page.add_argument("--companies", type=Path, metavar="FILE")
    serve_page.add_argument("--company-aliases", type=Path, metavar="FILE")
    _add_live_options(serve_page)
    search_command = commands.add_parser("search")
    search_command.add_argument("--store", required=True)
    search_command.add_argument("--query", required=True)
    search_command.add_argument("--tickers", nargs="+")
    search_command.add_argument("--forms", nargs="+")
    search_command.add_argument("--k", type=int, default=5, metavar="1..50")
    search_command.add_argument("--mode", choices=("all", "any", "vector", "hybrid"), default="all")
    search_command.add_argument("--index")
    search_command.add_argument("--embedder")
    search_command.add_argument("--rrf-k", type=int)
    search_command.add_argument("--snippet-chars", type=int, default=300)
    search_command.add_argument("--text", action="store_true")
    search_command.add_argument("--collapse", choices=("none", "exact", "near"))
    search_command.add_argument("--keep", choices=("latest", "earliest"))
    search_command.add_argument("--drop-names", action="store_true", default=None)
    search_command.add_argument("--period")
    search_command.add_argument("--read-period", action="store_true", default=None)
    search_command.add_argument("--depth", type=int)
    search_command.add_argument("--period-window", type=int)
    score = commands.add_parser("score")
    score.add_argument("--store", type=Path, required=True)
    score.add_argument("--questions", type=Path, required=True)
    score.add_argument("--out", required=True)
    score.add_argument("--cases", type=Path)
    score.add_argument("--gold", type=Path)
    score.add_argument("--aliases", type=Path)
    score.add_argument("--audit", type=Path)
    score.add_argument("--k", type=int, nargs="+", default=(5, 10))
    score.add_argument("--variants", nargs="+", metavar="NAME")
    score.add_argument("--index", type=Path)
    score.add_argument("--embedder")
    verify_source = commands.add_parser("verify-source")
    verify_source.add_argument("--record", type=Path, required=True)
    verify_source.add_argument("--offline", type=Path)
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(bool(exc.code))

    if args.command == "serve-mcp":
        return _serve_mcp(args)
    if args.command == "ask":
        rounds = None
        if args.rounds is not None:
            try:
                rounds = int(args.rounds)
            except ValueError:
                pass
            if rounds not in range(1, 6):
                print("--rounds must be an integer from 1 to 5", file=sys.stderr)
                return 1
        if args.script is not None and args.mode is None:
            # Only script mode uses argparse's required-option errors.
            for argument in ask_required:
                argument.required = True
            try:
                args = parser.parse_args(argv)
            except SystemExit as exc:
                return exc.code
        args.rounds = rounds
        return _ask(args, helper_call=helper_call)
    if args.command == "serve-page":
        return _serve_page(args, helper_call=helper_call)
    if args.command == "score":
        return _score(args)
    if args.command == "verify-source":
        return _verify_source(args)
    if args.command == "index":
        return _index(args)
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
