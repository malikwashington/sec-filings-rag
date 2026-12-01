from hashlib import sha256
from pathlib import Path
from threading import Lock

from . import tools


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
