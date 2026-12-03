import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from stat import S_ISREG
from uuid import uuid4

from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import FileResponse, Response
from starlette.routing import Route

from filingqa import canonical, store
from filingqa.asker import Busy
from filingqa.facts import load_metrics
from filingqa.lineage_graph import render_graph
from filingqa.tools import Scope


_RESOURCES = Path(__file__).with_name("resources")
_DEFAULT_FORMS = ("10-K", "10-Q")
_DEFAULT_LIMITS = {"max_tickers": 12, "max_question_chars": 500, "max_period_chars": 40}
_ASK_BODY_LIMIT = 16_384
_LINEAGE_BODY_LIMIT = 2_097_152
_ASK_FIELDS = {"question", "tickers", "forms", "period", "submission_id", "rounds"}
_SURROGATE = re.compile(r"[\ud800-\udfff]")


def _reject_json_constant(value: str) -> None:
    raise ValueError("Invalid JSON constant")


class _TooLongInteger:
    """Stands in for a JSON integer past int()'s digit limit; no field check accepts it."""


def _parse_int(text: str):
    # The body is valid JSON, so it is judged on its fields rather than refused as bad_json.
    try:
        return int(text)
    except ValueError:
        return _TooLongInteger()


def _available_forms(companies: dict) -> set[str]:
    return {form for company in companies["companies"] for form in company["forms"]}


def _read_companies(path: Path) -> dict:
    with closing(store.open_store(path)) as db:
        db.execute("BEGIN")
        tables = {name for (name,) in db.execute(
            "SELECT name FROM sqlite_schema WHERE type = 'table' AND name IN ('filing', 'company')"
        )}
        if "filing" not in tables:
            raise sqlite3.OperationalError("missing filing table")
        named = "company" in tables
        names = dict(db.execute("SELECT ticker, MIN(name) FROM company GROUP BY ticker")) if named else {}
        companies = {}
        for ticker, form, count, first, last in db.execute(
            """SELECT ticker, form, COUNT(*), MIN(filed), MAX(filed)
               FROM filing GROUP BY ticker, form ORDER BY ticker"""
        ):
            entry = companies.get(ticker)
            if entry is None:
                entry = companies[ticker] = {
                    "ticker": ticker, "name": names.get(ticker, ticker), "forms": {},
                    "first_filed": first, "last_filed": last,
                }
            form = form.removesuffix("/A")
            entry["forms"][form] = entry["forms"].get(form, 0) + count
            entry["first_filed"] = min(entry["first_filed"], first)
            entry["last_filed"] = max(entry["last_filed"], last)
    return {"companies": list(companies.values()), "named": named}


def _store_stamp(path: Path) -> tuple[int, int, int]:
    info = path.stat()
    if not S_ISREG(info.st_mode):
        raise OSError("store path is not a regular file")
    return info.st_size, info.st_mtime_ns, info.st_ino


def build_app(records: Path, web: Path, asker=None, store_path=None, options=None) -> Starlette:
    root = web.resolve()
    records_root = records.resolve()
    if store_path is not None:
        store_path = Path(store_path)
    options = {} if options is None else options
    limits = options.get("limits", _DEFAULT_LIMITS)
    companies_cache = None
    media_types = {
        ".html": "text/html",
        ".js": "text/javascript",
        ".mjs": "text/javascript",
        ".css": "text/css",
    }

    async def serve_file(request: Request) -> FileResponse:
        path = request.path_params["path"]
        relative = Path(path or "index.html")
        if path.endswith("/") or relative.is_absolute() or ".." in relative.parts:
            raise HTTPException(404)

        try:
            target = (root / relative).resolve(strict=True)
        except (OSError, ValueError):
            raise HTTPException(404) from None

        if not target.is_relative_to(root) or not target.is_file():
            raise HTTPException(404)
        return FileResponse(target, media_type=media_types.get(relative.suffix.lower()))

    def json_response(value: object, status_code: int = 200) -> Response:
        return Response(canonical(value), status_code=status_code, media_type="application/json")

    def company_list() -> dict | None:
        nonlocal companies_cache
        if store_path is None:
            return None
        try:
            stamp = _store_stamp(store_path)
            if companies_cache is not None and companies_cache[0] == stamp:
                return companies_cache[1]
            companies_cache = None
            value = _read_companies(store_path)
            if _store_stamp(store_path) == stamp:
                companies_cache = (stamp, value)
            return value
        except (OSError, sqlite3.Error, ValueError):
            companies_cache = None
            return None

    async def list_companies(request: Request) -> Response:
        if request.method != "GET":
            raise HTTPException(405, headers={"Allow": "GET"})
        value = company_list()
        if value is None:
            return json_response({"error": "no_store", "message": "The filing store is unavailable."}, 503)
        return json_response(value)

    async def get_options(request: Request) -> Response:
        if request.method != "GET":
            raise HTTPException(405, headers={"Allow": "GET"})
        companies = company_list()
        forms = list(_DEFAULT_FORMS) if companies is None else sorted(_available_forms(companies))
        asking = asker is not None
        return json_response({
            "asking": asking,
            "mode": options.get("mode") if asking else None,
            "model": options.get("model") if asking else None,
            "limits": limits,
            "forms": forms,
            "metrics": list(load_metrics(_RESOURCES / "metrics.json")),
            "examples": json.loads((_RESOURCES / "examples.json").read_text(encoding="utf-8")),
        })

    def error(code: str, message: str, status: int = 400, **details) -> Response:
        return json_response({"error": code, "message": message, **details}, status)

    async def post_lineage_graph(request: Request) -> Response:
        if request.method != "POST":
            response = error("method_not_allowed", "Use POST to download a lineage graph.", 405)
            response.headers["Allow"] = "POST"
            return response

        media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
        if media_type != "text/csv":
            return error("bad_content_type", "Send the lineage CSV as text/csv.", 415)

        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > _LINEAGE_BODY_LIMIT:
                return error("too_large", "The request body exceeds 2,097,152 bytes.", 413)
            body.extend(chunk)
        try:
            page = render_graph(body.decode("utf-8"))
        except ValueError as exc:
            return error("bad_lineage", str(exc))

        return Response(page, media_type="text/html", headers={
            "Content-Disposition": 'attachment; filename="lineage-graph.html"',
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'",
        })

    async def post_ask(request: Request) -> Response:
        if request.method != "POST":
            raise HTTPException(405, headers={"Allow": "POST"})
        if asker is None:
            return error("not_configured", "Asking is switched off on this server.", 503)

        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > _ASK_BODY_LIMIT:
                return error("too_large", "The request body exceeds 16,384 bytes.", 413)
            body.extend(chunk)
        try:
            value = json.loads(body.decode("utf-8"), parse_constant=_reject_json_constant,
                               parse_int=_parse_int)
        except (ValueError, RecursionError):
            return error("bad_json", "Send a JSON object with only the supported fields.")
        if not isinstance(value, dict) or value.keys() - _ASK_FIELDS:
            return error("bad_json", "Send a JSON object with only the supported fields.")

        question = value.get("question")
        question = question.strip() if isinstance(question, str) else ""
        if not 1 <= len(question) <= limits["max_question_chars"] or _SURROGATE.search(question):
            return error("bad_question", "Enter a question within the character limit.")

        tickers = value.get("tickers")
        if tickers is None:
            tickers = []
        if (
            not isinstance(tickers, list)
            or len(tickers) > limits["max_tickers"]
            or any(not isinstance(ticker, str) or _SURROGATE.search(ticker) for ticker in tickers)
            or len(set(tickers)) != len(tickers)
        ):
            return error("bad_tickers", "Choose distinct companies within the company limit.")

        companies = company_list()
        if companies is None:
            return error("no_store", "The filing store is unavailable.", 503)
        known_tickers = {company["ticker"] for company in companies["companies"]}
        for ticker in tickers:
            if ticker not in known_tickers:
                return error("unknown_ticker", "Choose companies from the filing store.", ticker=ticker)

        forms = value.get("forms")
        known_forms = _available_forms(companies)
        if (
            not isinstance(forms, list)
            or not forms
            or any(not isinstance(form, str) or form not in known_forms for form in forms)
            or len(set(forms)) != len(forms)
        ):
            return error("bad_forms", "Choose one or more distinct filing forms from the available options.")

        period = value.get("period")
        if period is None:
            period = ""
        if isinstance(period, str):
            period = period.strip()
        if (
            not isinstance(period, str)
            or len(period) > limits["max_period_chars"]
            or not re.fullmatch(r"[A-Za-z0-9 ,/-]*", period)
        ):
            return error("bad_period", "Use letters, digits, spaces, commas, slashes or hyphens within the period limit.")
        if period:
            question += f" Period: {period}."

        submission_id = value.get("submission_id")
        if submission_id is None:
            submission_id = str(uuid4())
        elif not isinstance(submission_id, str) or not re.fullmatch(r"[A-Za-z0-9-]{8,64}", submission_id):
            return error("bad_submission_id", "Use 8 to 64 letters, digits or hyphens for the submission ID.")

        rounds = value.get("rounds")
        if rounds is not None and (type(rounds) is not int or not 1 <= rounds <= 5):
            return error("bad_rounds", "Choose from 1 to 5 rounds.")

        scope = Scope(tuple(tickers), tuple(forms))
        try:
            if rounds is None:
                asker.start(question, scope, submission_id)
            else:
                asker.start(question, scope, submission_id, rounds=rounds)
        except ValueError:
            return error("submission_reused", "This submission ID already belongs to another question or scope.", 409)
        except Busy:
            return error("busy", "Another question is running.", 429)
        return json_response({"submission_id": submission_id, "status": "pending"}, 202)

    async def get_ask_state(request: Request) -> Response:
        if request.method != "GET":
            raise HTTPException(405, headers={"Allow": "GET"})
        if asker is None:
            return error("not_configured", "Asking is switched off on this server.", 503)

        submission_id = request.path_params["submission_id"]
        state = asker.state(submission_id)
        if state is None:
            return error("unknown_submission", "This submission ID is unknown.", 404)
        return json_response(dict(state, submission_id=submission_id))

    async def list_records(request: Request) -> Response:
        if request.method != "GET":
            raise HTTPException(405, headers={"Allow": "GET"})
        summaries = []
        for path in sorted(records_root.glob("*.json")):
            if not path.resolve().is_relative_to(records_root) or not path.is_file():
                continue
            record = json.loads(path.read_text(encoding="utf-8"))
            summaries.append({
                "id": path.stem,
                "question": record["question"],
                "status": record["status"],
                "outcome": record.get("outcome"),
                "created": record["created"],
            })
        summaries.sort(key=lambda item: item["created"], reverse=True)
        return json_response(summaries)

    async def get_record(request: Request) -> Response:
        if request.method != "GET":
            raise HTTPException(405, headers={"Allow": "GET"})
        record_id = request.path_params["id"]
        if record_id in {"", ".", ".."} or any(char in record_id for char in "/\\\x00"):
            raise HTTPException(404)
        try:
            path = (records_root / f"{record_id}.json").resolve(strict=True)
            if not path.is_relative_to(records_root) or not path.is_file():
                raise HTTPException(404)
            body = path.read_text(encoding="utf-8")
        except (OSError, ValueError):
            raise HTTPException(404) from None
        return json_response(json.loads(body))

    app = Starlette(routes=[
        Route("/api/companies", list_companies, methods=["GET"]),
        Route("/api/options", get_options, methods=["GET"]),
        Route("/api/ask", post_ask, methods=["GET", "POST"]),
        Route("/api/ask/{submission_id}", get_ask_state, methods=["GET"]),
        Route("/api/records", list_records, methods=["GET"]),
        Route("/api/record/{id:path}", get_record, methods=["GET"]),
        Route("/api/lineage-graph", post_lineage_graph, methods=["GET", "POST"]),
        Route("/{path:path}", serve_file, methods=["GET"]),
    ])
    app.state.records = records
    return app
