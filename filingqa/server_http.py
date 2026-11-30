from pathlib import Path

from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import FileResponse
from starlette.routing import Route


def build_app(records: Path, web: Path) -> Starlette:
    root = web.resolve()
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

    app = Starlette(routes=[Route("/{path:path}", serve_file, methods=["GET"])])
    app.state.records = records
    return app
