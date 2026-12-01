import json
import sqlite3
from contextlib import closing
from pathlib import Path
from stat import S_ISREG

from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import FileResponse, Response
from starlette.routing import Route

from filingqa import canonical, store
from filingqa.facts import load_metrics


_RESOURCES = Path(__file__).with_name("resources")
_DEFAULT_FORMS = ("10-K", "10-Q")
_DEFAULT_LIMITS = {"max_tickers": 12, "max_question_chars": 500, "max_period_chars": 40}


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
        forms = list(_DEFAULT_FORMS) if companies is None else sorted({
            form for company in companies["companies"] for form in company["forms"]
        })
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
        Route("/api/records", list_records, methods=["GET"]),
        Route("/api/record/{id:path}", get_record, methods=["GET"]),
        Route("/{path:path}", serve_file, methods=["GET"]),
    ])
    app.state.records = records
    return app
