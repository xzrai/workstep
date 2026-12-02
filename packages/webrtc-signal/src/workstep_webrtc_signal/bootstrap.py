"""Only the connection bootstrap is served by signaling; the host owns the UI."""
from pathlib import Path
import asyncio
import hashlib
import re

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, Response

_IMMUTABLE_CACHE = 'public, max-age=31536000, immutable'
_REVALIDATE_CACHE = 'public, no-cache'


def _etag_matches(header_value: str | None, etag: str) -> bool:
    if not header_value:
        return False
    for raw in header_value.split(','):
        token = raw.strip()
        if token == '*' or token == etag or (token.startswith('W/') and token[2:] == etag):
            return True
    return False


def install_bootstrap_routes(app, web_dist: Path | None):
    root = web_dist / 'rtc-bootstrap' if web_dist else None
    version_cache: dict[Path, tuple[int, int, str]] = {}

    def _file_version(path: Path) -> str | None:
        try:
            stat = path.stat()
        except OSError:
            return None
        if not path.is_file():
            return None
        cached = version_cache.get(path)
        if cached and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
            return cached[2]
        digest = hashlib.sha256(path.read_bytes()).hexdigest()[:12]
        version_cache[path] = (stat.st_mtime_ns, stat.st_size, digest)
        return digest

    async def response(filename: str, *, cache_control: str = 'no-store'):
        if root is None or not await asyncio.to_thread((root / filename).is_file):
            raise HTTPException(503, 'WebRTC connection page is unavailable')
        # Fixed filenames only; never expose the workbench tree via this route.
        return FileResponse(root / filename, headers={'Cache-Control': cache_control})

    @app.get('/p2p/rtc-worker.js', include_in_schema=False)
    async def worker():
        return await response('worker.js')

    @app.get('/p2p-bootstrap/{filename}', include_in_schema=False)
    async def asset(filename: str, request: Request, v: str | None = None):
        if filename not in {'bootstrap.js', 'style.css'}:
            raise HTTPException(404)
        if root is None:
            raise HTTPException(503, 'WebRTC connection page is unavailable')
        target = root / filename
        current = await asyncio.to_thread(_file_version, target)
        if current is None:
            raise HTTPException(503, 'WebRTC connection page is unavailable')
        etag = f'"{current}"'
        cache_control = _IMMUTABLE_CACHE if v and v == current else _REVALIDATE_CACHE
        if _etag_matches(request.headers.get('if-none-match'), etag):
            return Response(status_code=304, headers={'ETag': etag, 'Cache-Control': cache_control})
        return FileResponse(target, headers={'ETag': etag, 'Cache-Control': cache_control})

    @app.get('/p2p/{device_id}', include_in_schema=False)
    @app.get('/p2p/{device_id}/{fullpath:path}', include_in_schema=False)
    async def entry(device_id: str, fullpath: str = ''):
        if not re.fullmatch(r'[A-Za-z0-9._-]{1,128}', device_id) or fullpath.startswith(('__host/', 'assets/', 'api/', 'workspace-assets/')):
            raise HTTPException(404)
        return await response('index.html')
