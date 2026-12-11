"""Check stored file references when handing off an existing roundtable board or plan."""

import hashlib
import os
import re
import stat
from pathlib import Path

EXTENSIONS = {".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".go", ".rs", ".java", ".c", ".cpp", ".h", ".md", ".mdx", ".rst"}
EXCLUDED = {"node_modules", "vendor", "dist", "build", "__pycache__", "tmp", "secrets", "credentials"}
SENSITIVE_NAME = re.compile(r"secret|credential|password|private.?key|token|config|setting", re.I)
SENSITIVE_TEXT = re.compile(
    r"-----BEGIN [^-\n]* PRIVATE KEY-----|(?:api[_-]?key|password|client[_-]?secret|access[_-]?token)\s*[:=]\s*['\"][^'\"\n]{8,}['\"]",
    re.I,
)
MAX_FILE = 256 * 1024


def _file(root, logical):
    path = Path(logical)
    if path.is_absolute() or not path.parts or any(
        part in {"..", "."} or part.startswith(".") or part.lower() in EXCLUDED for part in path.parts
    ):
        return None
    if path.suffix.lower() not in EXTENSIONS or SENSITIVE_NAME.search(path.name):
        return None
    try:
        if os.name == "posix":
            data = _read_posix(root, path)
        else:
            resolved = root.joinpath(path).resolve()
            if resolved != root / path or not resolved.is_file():
                return None
            with resolved.open("rb") as handle:
                data = handle.read(MAX_FILE + 1)
        if data is None or len(data) > MAX_FILE or b"\0" in data:
            return None
        content = data.decode()
    except (OSError, RuntimeError, UnicodeDecodeError):
        return None
    if SENSITIVE_TEXT.search(content):
        return None
    return content


def _read_posix(root, path):
    """Open each component without following symlinks, including the final file."""
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = os.open(root, directory_flags)
    try:
        for component in path.parts[:-1]:
            child = os.open(component, directory_flags, dir_fd=directory)
            os.close(directory)
            directory = child
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(path.name, flags, dir_fd=directory), "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return None
            return handle.read(MAX_FILE + 1)
    finally:
        os.close(directory)


def read_file(root, logical):
    return _file(Path(root).resolve(), logical)


def version(content):
    return hashlib.sha256(content.encode()).hexdigest()
