from hashlib import sha256
from pathlib import Path
from threading import Lock

from . import canonical, tools


_code_digests: dict[Path, str] = {}
_code_digest_lock = Lock()


def code_digest(package=None) -> str:
    root = (Path(__file__).parent if package is None else Path(package)).resolve()
    with _code_digest_lock:
        if root in _code_digests:
            return _code_digests[root]

        paths = [*root.rglob("*.py"), *(root / "resources").glob("*.json")]
        names = sorted(path.relative_to(root).as_posix() for path in paths if path.is_file())
        digest = sha256()
        for name in names:
            try:
                data = (root / name).read_bytes()
            except OSError:
                data = b""
            digest.update(name.encode("utf-8") + b"\0")
            digest.update(data)
            digest.update(b"\0")

        _code_digests[root] = digest.hexdigest()
        return _code_digests[root]


def server_setup(settings, index_sha256, metrics_path=None) -> dict:
    if settings is None:
        settings = tools.SearchSettings()
    if metrics_path is None:
        metrics_path = Path(__file__).with_name("resources") / "metrics.json"

    errors = {}
    try:
        metrics_sha256 = sha256(Path(metrics_path).read_bytes()).hexdigest()
    except OSError as exc:
        metrics_sha256 = None
        errors["metrics_sha256"] = str(exc)

    search_fields = (
        "mode", "collapse", "keep", "drop_names", "read_period", "depth",
        "period_window", "near_share", "rrf_k",
    )
    return {
        "code_sha256": code_digest(),
        "metrics_sha256": metrics_sha256,
        "search": {field: getattr(settings, field) for field in search_fields},
        "embedder": settings.embedder.name if settings.embedder is not None else None,
        "index_sha256": index_sha256,
        "errors": errors,
    }


def asker_parts(settings, request, store_sha256) -> dict:
    parts = {
        "ask_mode": settings.get("ask_mode"),
        "instructions_version": settings.get("instructions_version"),
        "instructions_sha256": None,
        "reply_schema_sha256": None,
        "model": None,
        "provider_extra": settings.get("provider_extra"),
        "max_tool_calls": settings.get("max_tool_calls", 8),
        "max_result_chars": settings.get("max_result_chars", 24000),
        "scope_in_input": settings.get("scope_in_input", True) is True,
        "retrieve": settings.get("retrieve"),
        "store_sha256": store_sha256,
        "code_sha256": code_digest(),
    }
    errors = {}
    for part in ("ask_mode", "instructions_version"):
        if parts[part] is None:
            errors[part] = "not given to ask"
    for part in ("provider_extra", "retrieve"):
        if part not in settings:
            errors[part] = "not given to ask"

    if request is None:
        for part in ("instructions_sha256", "reply_schema_sha256", "model"):
            errors[part] = "no request was built"
    else:
        instructions = request.get("instructions")
        if instructions is None:
            errors["instructions_sha256"] = "no instructions in the request"
        else:
            parts["instructions_sha256"] = sha256(instructions.encode("utf-8")).hexdigest()

        text = request.get("text") or {}
        reply_format = text.get("format") or {}
        schema = reply_format.get("schema")
        if schema is None:
            errors["reply_schema_sha256"] = "no reply schema in the request"
        else:
            parts["reply_schema_sha256"] = sha256(canonical(schema)).hexdigest()

        parts["model"] = request.get("model")
        if parts["model"] is None:
            errors["model"] = "no model in the request"

    if store_sha256 is None:
        errors["store_sha256"] = "the store could not be fingerprinted"

    return {"parts": parts, "errors": errors}
