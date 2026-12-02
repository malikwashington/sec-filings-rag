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


def asker_parts(settings, request, store_sha256, source_digests=None) -> dict:
    parts = {
        "ask_mode": settings.get("ask_mode"),
        "instructions_version": settings.get("instructions_version"),
        "instructions_sha256": None,
        "reply_schema_sha256": None,
        "model": None,
        "provider_extra": settings.get("provider_extra"),
        "max_tool_calls": settings.get("max_tool_calls", 8),
        "max_result_chars": settings.get("max_result_chars", 24000),
        "scope_in_input": settings.get("scope_in_input") is True,
        "retrieve": settings.get("retrieve"),
        "store_sha256": store_sha256,
        "code_sha256": code_digest(),
        "source_digests_sha256": None,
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

    if source_digests is not None:
        reason = source_digests["reason"]
        if reason is None:
            parts["source_digests_sha256"] = source_digests["sha256"]
        elif reason != "no source digests file beside the store":
            errors["source_digests_sha256"] = reason

    return {"parts": parts, "errors": errors}


def setup(asker, server_setups) -> dict:
    parts = asker["parts"].copy()
    errors = asker["errors"].copy()
    server_parts = (
        ("code_sha256", "server_code_sha256"),
        ("metrics_sha256", "metrics_sha256"),
        ("search", "search"),
        ("embedder", "embedder"),
        ("index_sha256", "index_sha256"),
    )

    ledger_error = None
    if server_setups is None:
        ledger_error = "the ledger could not be read"
    elif not server_setups:
        ledger_error = "no tool call was made"

    for key, part in server_parts:
        parts[part] = None
        if ledger_error is not None:
            errors[part] = ledger_error
            continue

        for server in server_setups:
            if server is None:
                errors[part] = "a tool call carried no server setup"
                break
            server_errors = server["errors"]
            if key in server_errors:
                errors[part] = server_errors[key]
                break
            if key not in server:
                errors[part] = f"no {key} in a server setup"
                break
        else:
            value = server_setups[0][key]
            if any(server[key] != value for server in server_setups[1:]):
                errors[part] = "tool calls disagree"
            else:
                parts[part] = value

    fingerprint = None if errors else sha256(canonical({"v": 1, "parts": parts})).hexdigest()
    return {"fingerprint": fingerprint, "parts": parts, "errors": errors}


def sources(db, sections, fetch_times, source_digests=None) -> list:
    if db is None:
        return []

    from .record import _sec_url

    accessions = set()
    for section in sections:
        for block in section["blocks"]:
            for part in block["parts"]:
                rendered = part.get("rendered")
                if rendered is None:
                    continue
                accessions.add(rendered["accession"])
                if rendered["kind"] == "calc":
                    for entry in rendered["inputs"]:
                        if entry["rendered"] is not None:
                            accessions.add(entry["rendered"]["accession"])

    fields = ("sec_url", "document_sha256", "extraction_sha256")
    result = []
    for accession in sorted(accessions):
        row = db.execute(
            "SELECT sec_url, page_sha256, extraction_sha256 FROM filing WHERE accession = ?",
            (accession,),
        ).fetchone()
        values = dict.fromkeys(fields)
        errors = {}
        if row is None:
            errors.update(dict.fromkeys(fields, "not in the store"))
        else:
            for field, value in zip(fields, row):
                if value is None or value == "":
                    errors[field] = "not in the store"
                elif field == "sec_url" and _sec_url(value) is None:
                    errors[field] = "the stored URL is not an SEC HTTPS address"
                else:
                    values[field] = value
        canonical_field = "document_canonical_sha256"
        canonical_sha256 = None
        document_sha256 = values["document_sha256"]
        if source_digests is None:
            errors[canonical_field] = "no source digests given"
        elif source_digests["reason"] is not None:
            errors[canonical_field] = source_digests["reason"]
        elif (entry := source_digests["filings"].get(accession)) is None:
            errors[canonical_field] = "not in the source digests file"
        elif document_sha256 is None or document_sha256 != entry["document_sha256"]:
            errors[canonical_field] = "the source digests file names another document"
        else:
            canonical_sha256 = entry["canonical_sha256"]

        errors["fetched_at"] = "fetch time was not recorded when this corpus was fetched"
        result.append({
            "accession": accession,
            "sec_url": values["sec_url"],
            "document_sha256": document_sha256,
            canonical_field: canonical_sha256,
            "extraction_sha256": values["extraction_sha256"],
            "fetched_at": None,
            "fetched_at_basis": None,
            "errors": errors,
        })
    return result
