"""Clone before project initialization; never expose raw Git diagnostics."""
import asyncio
from contextlib import asynccontextmanager
import os
from pathlib import Path
import re
import shutil
import tempfile
from urllib.parse import urlsplit

from services.git import git_service
from services.git.command import GitError

_active_paths: set[Path] = set()


def validate_url(value: str) -> str:
    url = value.strip()
    try:
        parsed = urlsplit(url)
        valid = (parsed.scheme in {"https", "http", "ssh", "git"}
                 and parsed.hostname and parsed.path not in {"", "/"}
                 and not parsed.password and not parsed.query and not parsed.fragment
                 and (parsed.scheme == "ssh" or not parsed.username))
        if parsed.port is not None and not 0 < parsed.port < 65536:
            valid = False
        scp = re.fullmatch(r"(?:[\w.-]+@)?[\w.-]+:[^\s:]+", url)
        if "?" in url or "#" in url or (not valid and not (scp and "://" not in url)) or any(c.isspace() or ord(c) < 32 for c in url):
            raise ValueError()
    except ValueError:
        raise GitError("Invalid Git repository address. Use HTTPS or SSH without embedded credentials or query parameters.") from None
    return url


def prepare(target: Path):
    if target.is_symlink() or not target.is_dir():
        raise GitError("Select an existing empty directory for cloning.")
    if any(target.iterdir()):
        raise GitError("The clone destination is not empty. Select an empty directory.", 409)
    stat = target.stat()
    staging = Path(tempfile.mkdtemp(prefix=".workstep-clone-", dir=target.parent))
    return staging, (stat.st_dev, stat.st_ino)


def publish(staging: Path, target: Path, identity):
    if (staging / ".workstep").exists() or (staging / ".workstep").is_symlink():
        raise GitError("The repository contains unsafe project metadata or ignore files.")
    for name in (".gitignore", ".dockerignore"):
        entry = staging / name
        if entry.is_symlink() or (entry.exists() and not entry.is_file()):
            raise GitError("The repository contains unsafe project metadata or ignore files.")
    stat = target.stat()
    if target.is_symlink() or (stat.st_dev, stat.st_ino) != identity or any(target.iterdir()):
        raise GitError("The clone destination changed. Select an empty directory and retry.", 409)
    # POSIX rename replaces an empty directory atomically and rejects nonempty ones.
    if os.name == "nt":
        target.rmdir()
        try:
            staging.rename(target)
        except OSError:
            # Restore the user's empty selection without replacing concurrent files.
            target.mkdir(exist_ok=True)
            raise
    else:
        staging.rename(target)


async def clone_repository(target: Path, url: str):
    staging = None
    try:
        url = validate_url(url)
        preparation = asyncio.create_task(asyncio.to_thread(prepare, target))
        try:
            staging, identity = await asyncio.shield(preparation)
        except asyncio.CancelledError:
            staging, identity = await preparation
            raise
        await git_service.load_credentials()
        host = git_service.credential_host(url)
        saved = git_service.remote_credentials.get(host)
        auth = {**saved, "host": host} if saved else None
        parsed = urlsplit(url)
        if auth and parsed.scheme == "http" and parsed.port in {None, 80}:
            auth.update(upgrade_from=f"http://{parsed.netloc}/", upgrade_to=f"https://{host}/")
        try:
            await git_service.command(target.parent, "clone", "--", url, str(staging), auth=auth, timeout=300)
        except GitError as exc:
            message = str(exc).lower()
            if exc.status == 504:
                raise GitError("Git clone timed out. Check the network and retry.", 504) from None
            if exc.status == 503:
                raise GitError("Git not found. Please install Git on your local machine and try again.", 503) from None
            if any(word in message for word in ("authentication", "permission denied", "could not read username", "需要登录")):
                raise GitError("Git authentication failed. Check the host credentials in Git settings or SSH access and retry.") from None
            raise GitError("Git clone failed. Check the repository address, access permissions and network, then retry.") from None
        publication = asyncio.create_task(asyncio.to_thread(publish, staging, target, identity))
        try:
            await asyncio.shield(publication)
        except asyncio.CancelledError:
            await publication
            raise
    except OSError:
        raise GitError("Unable to clone into this directory. Check directory permissions and free disk space.") from None
    finally:
        if staging is not None:
            await asyncio.to_thread(shutil.rmtree, staging, True)


@asynccontextmanager
async def project_creation(path: str, git_url: str | None):
    target = await asyncio.to_thread(Path(path).expanduser().resolve)
    if target in _active_paths:
        raise GitError("This project directory is being added. Wait for the current operation to finish.", 409)
    _active_paths.add(target)
    try:
        if git_url and git_url.strip():
            await clone_repository(target, git_url)
        yield target
    finally:
        _active_paths.discard(target)


def initialize_cloned_project(manager, target, *, name, follow_project):
    """Rollback registration on initialization failure; keep the complete clone."""
    try:
        return manager.init_project(target, name=name, follow_project=follow_project)
    except Exception:
        project = manager.get_project(target)
        if project is not None:
            manager.unregister(project.id)
        raise GitError("Repository cloned, but project initialization failed. Clear the Git address and add this directory again.") from None
