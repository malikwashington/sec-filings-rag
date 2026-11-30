import json
from pathlib import Path

from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import FileResponse, Response
from starlette.routing import Route


def build_app(records: Path, web: Path) -> Starlette:
    root = web.resolve()
    records_root = records.resolve()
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

    def json_response(value: object) -> Response:
        body = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return Response(body.encode("utf-8"), media_type="application/json")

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
        except (FileNotFoundError, NotADirectoryError):
            raise HTTPException(404) from None
        return json_response(json.loads(body))

    app = Starlette(routes=[
        Route("/api/records", list_records, methods=["GET"]),
        Route("/api/record/{id:path}", get_record, methods=["GET"]),
        Route("/{path:path}", serve_file, methods=["GET"]),
    ])
    app.state.records = records
    return app
