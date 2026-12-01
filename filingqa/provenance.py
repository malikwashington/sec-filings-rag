from hashlib import sha256
from pathlib import Path
from threading import Lock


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
