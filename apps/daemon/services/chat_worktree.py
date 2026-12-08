"""Git working directories owned by ordinary and roundtable conversations."""
import asyncio
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from models.base import db_proxy
from models.chat_session import ChatMessage, ChatSession
from services.git import GitError, git_service, identity, text
from services.git.task_workspace import WORKSPACE_ID
from services.project_storage import data_directory, identity_file

_busy: set[tuple[str, str]] = set()


def guard_worktree_change(project_id: str, session_id: str):
    if (project_id, session_id) in _busy:
        raise ValueError("The session Worktree is changing in another window.")


def relative_path_for(session_id: str) -> Path:
    return identity_file(Path()).parent / "conversation-worktrees" / session_id


def path_for(root: Path, session_id: str) -> Path:
    if not WORKSPACE_ID.fullmatch(session_id):
        raise GitError("Invalid session ID.")
    path = root / relative_path_for(session_id)
    parent = path.parent
    metadata = parent.parent
    if any(item.is_symlink() for item in (metadata, parent, path)):
        raise GitError("The Worktree path contains a symbolic link.", 409)
    return path


def session_row(project_id, session_id):
    row = ChatSession.get_or_none((ChatSession.id == session_id) & (ChatSession.project_id == project_id))
    if row is None:
        raise GitError("Chat session not found.", 404)
    return row


def guard_idle(row, module):
    from agent_assistants.roundtable_store import guard_lifecycle

    if module._digital_person_session_kind(row.project_id, row.id) in {"main", "reflection"}:
        raise GitError("This system session cannot use a Worktree.", 409)
    active = {"queued", "running", "stopping"}
    if any(item.get("project_id") == row.project_id and item.get("session_id") == row.id
           and item.get("status") in active for item in tuple(module._turn_states.values())):
        raise GitError("Chat session is running.", 409)
    if ChatMessage.select().where(ChatMessage.session == row, ChatMessage.status.in_(active)).exists():
        raise GitError("Chat session is running.", 409)
    guard_lifecycle(row)


async def read_binding(manager, project_id, session_id):
    def read(project):
        row = session_row(project_id, session_id)
        return project.path, json.loads(row.worktree_json) if row.worktree_json else None

    return await manager.run_db(project_id, read)


async def _save(manager, module, project_id, session_id, binding):
    def save(_project):
        with db_proxy.atomic():
            row = session_row(project_id, session_id)
            row.worktree_json = json.dumps(binding) if binding else None
            row.engine_session_id = None
            row.session_provider = None
            row.engine_state_json = None
            row.save(only=[ChatSession.worktree_json, ChatSession.engine_session_id,
                           ChatSession.session_provider, ChatSession.engine_state_json])
            if row.kind == "roundtable":
                from agent_assistants import roundtable_store
                _, record, state = roundtable_store.load(project_id, session_id)
                for member in state["members"].values():
                    roundtable_store.invalidate_member(member)
                roundtable_store.put(record, state)

    await manager.run_db(project_id, save)
    session = module._sessions.get(module._session_identity(project_id, session_id)[0])
    if session:
        session.resolved_session_id = None
        session.session_provider = None
        session.engine_state = None


async def _repo(root):
    top, code = await git_service.command(root, "rev-parse", "--show-toplevel", check=False)
    if code or await asyncio.to_thread(Path(text(top).strip()).resolve) != root:
        return None
    return await git_service.discover_repository(root)


async def _branches(root):
    raw, _ = await git_service.command(root, "for-each-ref", "--format=%(refname:short)", "refs/heads/")
    current, code = await git_service.command(root, "symbolic-ref", "--quiet", "--short", "HEAD", check=False)
    return text(raw).splitlines(), None if code else text(current).strip()


def _register(repo, project_id):
    for cached in git_service.snapshot["repositories"]:
        if cached["id"] == repo["id"]:
            cached["worktrees"] = repo["worktrees"]
    for tree in repo["worktrees"]:
        git_service.directories[tree["id"]] = {
            **tree, "repo_id": repo["id"], "common_dir": repo["common_dir"],
            "project_ids": list(set([*git_service.directories.get(tree["id"], {}).get("project_ids", []), project_id])),
        }


def _tree(repo, path, binding):
    if binding["repository_id"] != repo["id"]:
        raise GitError("The original repository has changed.", 409)
    found = next((item for item in repo["worktrees"] if item["id"] == identity(str(path))), None)
    if not found or found["main"] or not found["available"] or found["branch"] != binding["branch"] or found["locked"]:
        raise GitError("The session Worktree has changed or is unavailable.", 409)
    return found


async def _snapshot(path, head):
    from services.git.query import file_digest

    status, _ = await git_service.command(path, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    staged, _ = await git_service.command(path, "diff", "--cached", "--binary", "--")
    unstaged, _ = await git_service.command(path, "diff", "--binary", "--")
    untracked = [text(item[3:]) for item in status.split(b"\0") if item.startswith(b"?? ")]
    digests = await asyncio.to_thread(lambda: [file_digest(str(path), name) for name in untracked])
    return hashlib.sha256(b"\0".join([head.encode(), status, staged, unstaged, json.dumps(digests).encode()])).hexdigest(), bool(status)


async def status(manager, project_id, session_id):
    root, binding = await read_binding(manager, project_id, session_id)
    repo = await _repo(root)
    branches, current = await _branches(root) if repo else ([], None)
    result = {"branches": branches, "base_branch": current, "worktree": None}
    if binding:
        path = await asyncio.to_thread(path_for, root, session_id)
        if not repo:
            raise GitError("The original repository is unavailable.", 409)
        tree = _tree(repo, path, binding)
        snapshot, dirty = await _snapshot(path, tree["head"])
        result["worktree"] = {"branch": binding["branch"], "base_branch": binding["base_branch"],
                              "id": tree["id"], "relative_path": path.relative_to(root).as_posix(),
                              "snapshot": snapshot, "dirty": dirty}
    return result


async def create(manager, module, project_id, session_id, branch_name, base_branch):
    root, binding = await read_binding(manager, project_id, session_id)
    guard_worktree_change(project_id, session_id)
    key = (project_id, session_id)
    _busy.add(key)
    try:
        await manager.run_db(project_id, lambda _: guard_idle(session_row(*key), module))
        if binding:
            return await status(manager, *key)
        repo = await _repo(root)
        if not repo:
            raise GitError("The project root is not a Git working tree.", 409)
        path = await asyncio.to_thread(path_for, root, session_id)
        async with git_service.locks.setdefault(repo["common_dir"], asyncio.Lock()):
            names, current = await _branches(root)
            base = base_branch or current
            if base not in names:
                raise GitError("Choose an existing local base branch.", 409)
            branch = branch_name or session_id
            if not branch_name:
                number = 2
                while branch in names:
                    branch = f"{session_id}-{number}"
                    number += 1
            if branch in names:
                raise GitError("The branch name already exists.", 409)
            _, invalid = await git_service.command(root, "check-ref-format", "refs/heads/" + branch, check=False)
            if invalid or branch.startswith("-"):
                raise GitError("Invalid branch name.")
            _, included = await git_service.command(root, "--no-literal-pathspecs", "check-ignore", "-q", "--", path.relative_to(root).as_posix() + "/", check=False)
            if included:
                raise GitError("The project Worktree directory must be ignored by Git.", 409)
            await asyncio.to_thread(path.parent.mkdir, parents=True, exist_ok=True)
            await git_service.command(root, "worktree", "add", "--relative-paths", "-b", branch, str(path), f"refs/heads/{base}", timeout=120)
            binding = {"branch": branch, "base_branch": base, "repository_id": repo["id"]}
            try:
                await _save(manager, module, *key, binding)
            except Exception:
                await git_service.command(root, "worktree", "remove", "--", str(path))
                await git_service.command(root, "branch", "-D", "--", branch)
                raise
            _register(await git_service.discover_repository(root), project_id)
        return await status(manager, *key)
    finally:
        _busy.discard(key)


async def _merge(root, repo, branch, head):
    branches, _ = await _branches(root)
    if branch not in branches:
        raise GitError("Choose an existing local merge target.", 409)
    target = next((item for item in repo["worktrees"] if item["branch"] == branch), None)
    if target:
        if not target["available"] or target["locked"]:
            raise GitError("The target Worktree is unavailable.", 409)
        await git_service.merge_commit(target["path"], head)
        return
    ref = "refs/heads/" + branch
    before = await git_service.revision(root, branch)
    temporary = await asyncio.to_thread(TemporaryDirectory, prefix="workstep-chat-merge-")
    try:
        await git_service.command(root, "worktree", "add", "--detach", temporary.name, before, timeout=120)
        try:
            await git_service.merge_commit(temporary.name, head)
            after = await git_service.revision(temporary.name)
            await git_service.command(root, "update-ref", ref, after, before)
        finally:
            await git_service.command(root, "worktree", "remove", "--", temporary.name)
    finally:
        await asyncio.to_thread(temporary.cleanup)


async def remove(manager, module, project_id, session_id, mode, snapshot, target=None, finalize=None):
    root, binding = await read_binding(manager, project_id, session_id)
    guard_worktree_change(project_id, session_id)
    key = (project_id, session_id)
    _busy.add(key)
    try:
        await manager.run_db(project_id, lambda _: guard_idle(session_row(*key), module))
        if binding:
            if mode not in {"keep", "merge", "force"} or not snapshot:
                raise GitError("Review the Worktree before deleting the session.", 409)
            path = await asyncio.to_thread(path_for, root, session_id)
            repo = await _repo(root)
            if not repo:
                raise GitError("The original repository is unavailable.", 409)
            async with git_service.locks.setdefault(repo["common_dir"], asyncio.Lock()):
                repo = await git_service.discover_repository(root)
                tree = _tree(repo, path, binding)
                actual, dirty = await _snapshot(path, tree["head"])
                if actual != snapshot:
                    raise GitError("The Worktree changed. Review it again.", 409)
                if dirty and mode != "force":
                    raise GitError("The Worktree has uncommitted changes.", 409)
                branch = binding["branch"]
                if any(item["id"] != tree["id"] and item["branch"] == branch for item in repo["worktrees"]):
                    raise GitError("The branch is in use by another Worktree.", 409)
                await git_service.protect_branch(root, branch)
                if mode == "merge":
                    destination = target or binding["base_branch"]
                    if destination == branch:
                        raise GitError("Choose another branch to merge into.", 409)
                    await _merge(root, repo, destination, tree["head"])
                retained, _ = await git_service.command(root, "for-each-ref", "--contains", tree["head"],
                                                        "--format=%(refname:short)", "refs/heads/")
                delete_branch = mode in {"merge", "force"} or any(name != branch for name in text(retained).splitlines())
                await git_service.command(root, "worktree", "remove", *(["--force"] if mode == "force" else []),
                                          "--", str(path), timeout=120)
                if delete_branch:
                    await git_service.command(root, "update-ref", "-d", "refs/heads/" + branch, tree["head"])
                _register(await git_service.discover_repository(root), project_id)
                git_service.directories.pop(tree["id"], None)
            await _save(manager, module, *key, None)
        if finalize:
            return await manager.run_db(project_id, lambda _: finalize())
        return None
    finally:
        _busy.discard(key)


async def prepare_execution(manager, session, public_session_id=None):
    root, binding = await read_binding(manager, session.project_id, public_session_id or session.session_id)
    previous = session.extra.pop("worktree_context", None)
    if not binding:
        if previous is not None:
            session.resolved_session_id = None
            session.engine_state = None
        return
    path = await asyncio.to_thread(path_for, root, public_session_id or session.session_id)
    repo = await _repo(root)
    if not repo:
        raise GitError("The original repository is unavailable.", 409)
    _tree(repo, path, binding)
    data_root = await asyncio.to_thread(data_directory, root)
    if previous and previous[0] != path:
        session.resolved_session_id = None
        session.engine_state = None
    session.extra["worktree_context"] = (path, root, data_root)
