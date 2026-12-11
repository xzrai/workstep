"""Project clone safety and API registration regressions."""
import asyncio
from pathlib import Path

import pytest
from tests.test_api_contracts import api_context


@pytest.mark.anyio
async def test_clone_into_selected_directory(api_context, monkeypatch):
    from services import project_clone
    client, root = api_context
    target = root / "selected"
    target.mkdir()
    async def clone(path, *args, **kwargs):
        destination = Path(args[-1])
        destination.mkdir(exist_ok=True)
        (destination / ".git").mkdir()
        (destination / "README.md").write_text("cloned")
        return b"", 0
    monkeypatch.setattr(project_clone.git_service, "command", clone)
    response = await client.post("/api/project/init", json={"path": str(target), "git_url": "https://example.com/repo.git"})
    assert response.status_code == 200, response.text
    assert response.json()["path"] == str(target)
    assert (target / "README.md").read_text() == "cloned"
    assert (target / ".workstep/project.json").exists()
    assert not (target / "repo").exists()


@pytest.mark.anyio
async def test_nonempty_target_is_preserved(api_context):
    client, root = api_context
    target = root / "occupied"
    target.mkdir()
    (target / "keep").write_text("original")
    response = await client.post("/api/project/init", json={"path": str(target), "git_url": "https://example.com/repo.git"})
    assert response.status_code == 409
    assert (target / "keep").read_text() == "original"
    assert not (target / ".workstep").exists()


@pytest.mark.anyio
async def test_failure_is_private_and_retryable(api_context, monkeypatch):
    from services import project_clone
    from services.git.command import GitError
    client, root = api_context
    target = root / "failed"
    target.mkdir()
    async def fail(*args, **kwargs):
        raise GitError("fatal https://user:secret@example.com/repo.git authentication failed")
    monkeypatch.setattr(project_clone.git_service, "command", fail)
    response = await client.post("/api/project/init", json={"path": str(target), "git_url": "https://example.com/repo.git"})
    assert response.status_code == 400
    assert "secret" not in response.text
    assert list(target.iterdir()) == []
    assert not list(root.glob(".workstep-clone-*"))
    response = await client.post("/api/project/init", json={"path": str(target)})
    assert response.status_code == 200


@pytest.mark.anyio
async def test_clone_keeps_health_responsive_and_rejects_duplicate(api_context, monkeypatch):
    from services import project_clone
    from services.git.command import GitError
    client, root = api_context
    target = root / "slow"
    target.mkdir()
    entered, release = asyncio.Event(), asyncio.Event()
    async def slow(*args, **kwargs):
        entered.set()
        await release.wait()
        raise GitError("network failed")
    monkeypatch.setattr(project_clone.git_service, "command", slow)
    payload = {"path": str(target), "git_url": "https://example.com/repo.git"}
    pending = asyncio.create_task(client.post("/api/project/init", json=payload))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert (await asyncio.wait_for(client.get("/api/health"), .5)).status_code == 200
        assert (await client.post("/api/project/init", json=payload)).status_code == 409
        assert (await client.post("/api/project/init", json={"path": str(target)})).status_code == 409
        assert (await client.post("/api/project/register", json={"path": str(target)})).status_code == 409
    finally:
        release.set()
        await pending
    assert list(target.iterdir()) == []


@pytest.mark.anyio
@pytest.mark.parametrize("url", ["--upload-pack=bad", "https://user:secret@example.com/repo", "ext::bad", "https://example.com/repo?token=secret", "nonsense", "git@example.com:repo?token=secret", "git@example.com:repo#secret"])
async def test_invalid_address_does_not_modify_target(api_context, url):
    client, root = api_context
    target = root / "invalid"
    target.mkdir()
    response = await client.post("/api/project/init", json={"path": str(target), "git_url": url})
    assert response.status_code == 400
    assert "secret" not in response.text
    assert list(target.iterdir()) == []


@pytest.mark.anyio
async def test_real_git_clone_uses_existing_host_credentials(tmp_path, monkeypatch):
    from services import project_clone
    from services.git.command import run_git
    source, target = tmp_path / "source", tmp_path / "target"
    source.mkdir()
    target.mkdir()
    await run_git(source, "init", "-b", "main")
    (source / "README.md").write_text("real repository")
    await run_git(source, "add", "README.md")
    await run_git(source, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test", "commit", "-m", "fixture")
    calls = []
    async def command(path, *args, **kwargs):
        calls.append((args, kwargs))
        # Exercise the actual clone process offline; address validation is tested separately.
        return await run_git(path, *args[:-2], str(source), args[-1], **kwargs)
    async def credentials():
        pass
    monkeypatch.setattr(project_clone.git_service, "load_credentials", credentials)
    monkeypatch.setattr(project_clone.git_service, "remote_credentials", {"example.com": {"username": "user", "token": "test-token"}})
    monkeypatch.setattr(project_clone.git_service, "command", command)
    await project_clone.clone_repository(target, "https://example.com/repo.git")
    assert (target / "README.md").read_text() == "real repository"
    assert (target / ".git").is_dir()
    assert calls[0][1]["auth"] == {"host": "example.com", "username": "user", "token": "test-token"}


@pytest.mark.anyio
async def test_cancellation_cleans_only_own_staging(tmp_path, monkeypatch):
    from services import project_clone
    target = tmp_path / "target"
    target.mkdir()
    entered = asyncio.Event()
    async def slow(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()
    monkeypatch.setattr(project_clone.git_service, "command", slow)
    async def create():
        async with project_clone.project_creation(str(target), "https://example.com/repo.git"):
            pytest.fail("Cancelled clone must not initialize")
    pending = asyncio.create_task(create())
    await asyncio.wait_for(entered.wait(), 2)
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert list(target.iterdir()) == []
    assert not list(tmp_path.glob(".workstep-clone-*"))
    async with project_clone.project_creation(str(target), None):
        pass


@pytest.mark.anyio
async def test_files_added_during_clone_are_preserved(tmp_path, monkeypatch):
    from services import project_clone
    from services.git.command import GitError
    target = tmp_path / "target"
    target.mkdir()
    async def clone(path, *args, **kwargs):
        (target / "new-file").write_text("keep")
        (Path(args[-1]) / "README").write_text("clone")
    monkeypatch.setattr(project_clone.git_service, "command", clone)
    with pytest.raises(GitError, match="destination changed"):
        await project_clone.clone_repository(target, "https://example.com/repo.git")
    assert (target / "new-file").read_text() == "keep"
    assert not (target / "README").exists()


@pytest.mark.anyio
@pytest.mark.parametrize("name", [".gitignore", ".dockerignore", ".workstep", ".workstep/workstep.db"])
async def test_repository_symlinks_cannot_modify_existing_files(tmp_path, monkeypatch, name):
    from services import project_clone
    from services.git.command import GitError
    target = tmp_path / "target"
    target.mkdir()
    outside = tmp_path / "keep"
    outside.write_text("original")
    async def clone(path, *args, **kwargs):
        link = Path(args[-1]) / name
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(outside)
    monkeypatch.setattr(project_clone.git_service, "command", clone)
    with pytest.raises(GitError, match="unsafe project metadata"):
        await project_clone.clone_repository(target, "https://example.com/repo.git")
    assert outside.read_text() == "original"
    assert list(target.iterdir()) == []


@pytest.mark.anyio
async def test_cancellation_during_preparation_waits_and_cleans(tmp_path, monkeypatch):
    import threading
    from services import project_clone
    target = tmp_path / "target"
    target.mkdir()
    entered, release = threading.Event(), threading.Event()
    original = project_clone.prepare
    def slow(path):
        result = original(path)
        entered.set()
        assert release.wait(3)
        return result
    monkeypatch.setattr(project_clone, "prepare", slow)
    pending = asyncio.create_task(project_clone.clone_repository(target, "https://example.com/repo.git"))
    assert await asyncio.to_thread(entered.wait, 2)
    pending.cancel()
    await asyncio.sleep(0)
    assert not pending.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert list(target.iterdir()) == []
    assert not list(tmp_path.glob(".workstep-clone-*"))


@pytest.mark.anyio
async def test_initialization_failure_rolls_back_registration(api_context, monkeypatch):
    import main
    from services import project_clone
    client, root = api_context
    target = root / "init-failed"
    target.mkdir()
    async def clone(path, *args, **kwargs):
        (Path(args[-1]) / "README.md").write_text("complete clone")
    monkeypatch.setattr(project_clone.git_service, "command", clone)
    original = main.project_manager._save_config
    attempts = 0
    def fail_once():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OSError("disk failed")
        return original()
    monkeypatch.setattr(main.project_manager, "_save_config", fail_once)
    response = await client.post("/api/project/init", json={"path": str(target), "git_url": "https://example.com/repo.git"})
    assert response.status_code == 400
    assert main.project_manager.get_project(target) is None
    assert (target / "README.md").read_text() == "complete clone"
    assert (await client.post("/api/project/init", json={"path": str(target)})).status_code == 200


def test_windows_failed_publish_restores_empty_selection(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from services import project_clone
    target, staging = tmp_path / "target", tmp_path / "staging"
    target.mkdir()
    staging.mkdir()
    stat = target.stat()
    monkeypatch.setattr(project_clone, "os", SimpleNamespace(name="nt"))
    def fail(*args):
        raise OSError("rename failed")
    monkeypatch.setattr(Path, "rename", fail)
    with pytest.raises(OSError, match="rename failed"):
        project_clone.publish(staging, target, (stat.st_dev, stat.st_ino))
    assert target.is_dir()
    assert list(target.iterdir()) == []
    assert staging.is_dir()


@pytest.mark.anyio
async def test_cancel_api_cleans_and_allows_retry(api_context, monkeypatch):
    import uuid
    import main
    from services import project_clone
    client, root = api_context
    target = root / "cancel-api"
    target.mkdir()
    entered, stopped = asyncio.Event(), asyncio.Event()
    calls = 0
    async def clone(path, *args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()
        else:
            (Path(args[-1]) / "README.md").write_text("complete")
    monkeypatch.setattr(project_clone.git_service, "command", clone)
    clone_id = str(uuid.uuid4())
    payload = {"path": str(target), "git_url": "https://example.com/repo.git", "clone_id": clone_id}
    pending = asyncio.create_task(client.post("/api/project/init", json=payload))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        cancelled = await client.post("/api/project/clone-cancel", json={"clone_id": clone_id})
        assert cancelled.status_code == 200
        assert cancelled.json() == {"cancelled": True}
        response = await asyncio.wait_for(pending, 2)
        assert response.status_code == 409
        assert response.json()["detail"] == "Git clone cancelled."
        # A retry arriving after cleanup must acknowledge the same cancellation.
        repeated = await client.post("/api/project/clone-cancel", json={"clone_id": clone_id})
        assert repeated.status_code == 200
        assert repeated.json() == {"cancelled": True}
        assert stopped.is_set()
        assert list(target.iterdir()) == []
        assert not list(root.glob(".workstep-clone-*"))
        assert main.project_manager.get_project(target) is None
        payload["clone_id"] = str(uuid.uuid4())
        retried = await client.post("/api/project/init", json=payload)
        assert retried.status_code == 200, retried.text
        assert (target / "README.md").read_text() == "complete"
    finally:
        if not pending.done():
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.anyio
async def test_cancel_can_arrive_before_init(api_context):
    import uuid
    client, root = api_context
    target = root / "cancel-before-init"
    target.mkdir()
    clone_id = str(uuid.uuid4())
    response = await client.post("/api/project/clone-cancel", json={"clone_id": clone_id})
    assert response.status_code == 200
    response = await client.post("/api/project/init", json={"path": str(target), "git_url": "https://example.com/repo.git", "clone_id": clone_id})
    assert response.status_code == 409
    assert list(target.iterdir()) == []


@pytest.mark.anyio
async def test_cancel_api_stops_real_git_process_and_retries(api_context, monkeypatch):
    import os
    import shutil
    import sys
    import uuid
    from services.git.command import run_git
    client, root = api_context
    if os.name != "posix":
        pytest.skip("POSIX process liveness assertion")
    source, target = root / "source", root / "process-target"
    source.mkdir()
    target.mkdir()
    await run_git(source, "init", "-b", "main")
    (source / "README.md").write_text("real clone retry")
    await run_git(source, "add", "README.md")
    await run_git(source, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test", "commit", "-m", "fixture")
    real_git = shutil.which("git")
    executable = root / "bin/git"
    executable.parent.mkdir()
    pidfile = root / "git.pid"
    # First Git invocation stalls like a slow network; subsequent clone runs real
    # Git against the offline fixture. The production process runner is unchanged.
    executable.write_text(f"#!{sys.executable}\n" + f"""import os, sys, time
from pathlib import Path
pidfile = Path({str(pidfile)!r})
if not pidfile.exists():
    pidfile.write_text(str(os.getpid()))
    while True:
        time.sleep(1)
args = [({str(source)!r} if arg == 'https://example.com/repo.git' else arg) for arg in sys.argv[1:]]
os.execv({real_git!r}, ['git', *args])
""")
    executable.chmod(0o700)
    monkeypatch.setenv("PATH", str(executable.parent) + os.pathsep + os.environ["PATH"])
    clone_id = str(uuid.uuid4())
    payload = {"path": str(target), "git_url": "https://example.com/repo.git", "clone_id": clone_id}
    pending = asyncio.create_task(client.post("/api/project/init", json=payload))
    try:
        async with asyncio.timeout(5):
            while not pidfile.exists():
                await asyncio.sleep(.01)
        pid = int(pidfile.read_text())
        response = await client.post("/api/project/clone-cancel", json={"clone_id": clone_id})
        assert response.json() == {"cancelled": True}
        assert (await pending).status_code == 409
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
        assert list(target.iterdir()) == []
        assert not list(root.glob(".workstep-clone-*"))
        payload["clone_id"] = str(uuid.uuid4())
        response = await client.post("/api/project/init", json=payload)
        assert response.status_code == 200, response.text
        assert (target / "README.md").read_text() == "real clone retry"
        assert (target / ".git").is_dir()
    finally:
        if not pending.done():
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.anyio
async def test_late_cancel_does_not_claim_success_or_interrupt_publish(api_context, monkeypatch):
    import threading
    import uuid
    from services import project_clone
    client, root = api_context
    target = root / "publishing"
    target.mkdir()
    entered, release = threading.Event(), threading.Event()
    original = project_clone.publish
    async def clone(path, *args, **kwargs):
        (Path(args[-1]) / "README.md").write_text("complete")
    def slow_publish(*args):
        entered.set()
        assert release.wait(3)
        return original(*args)
    monkeypatch.setattr(project_clone.git_service, "command", clone)
    monkeypatch.setattr(project_clone, "publish", slow_publish)
    clone_id = str(uuid.uuid4())
    pending = asyncio.create_task(client.post("/api/project/init", json={"path": str(target), "git_url": "https://example.com/repo.git", "clone_id": clone_id}))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        response = await client.post("/api/project/clone-cancel", json={"clone_id": clone_id})
        assert response.json() == {"cancelled": False}
        assert not pending.done()
    finally:
        release.set()
        response = await pending
    assert response.status_code == 200
    assert (target / "README.md").read_text() == "complete"
    repeated = await client.post("/api/project/clone-cancel", json={"clone_id": clone_id})
    assert repeated.json() == {"cancelled": False}


@pytest.mark.anyio
async def test_cancel_waits_for_cleanup_and_repeated_cancel_is_safe(api_context, monkeypatch):
    import threading
    import uuid
    from services import project_clone
    client, root = api_context
    target = root / "cleanup"
    target.mkdir()
    entered = asyncio.Event()
    cleaning, release = threading.Event(), threading.Event()
    original = project_clone.shutil.rmtree
    async def clone(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()
    def slow_cleanup(*args, **kwargs):
        cleaning.set()
        assert release.wait(3)
        return original(*args, **kwargs)
    monkeypatch.setattr(project_clone.git_service, "command", clone)
    monkeypatch.setattr(project_clone.shutil, "rmtree", slow_cleanup)
    clone_id = str(uuid.uuid4())
    pending = asyncio.create_task(client.post("/api/project/init", json={"path": str(target), "git_url": "https://example.com/repo.git", "clone_id": clone_id}))
    await asyncio.wait_for(entered.wait(), 2)
    first = asyncio.create_task(client.post("/api/project/clone-cancel", json={"clone_id": clone_id}))
    try:
        assert await asyncio.to_thread(cleaning.wait, 2)
        second = asyncio.create_task(client.post("/api/project/clone-cancel", json={"clone_id": clone_id}))
        assert (await asyncio.wait_for(client.get("/api/health"), .5)).status_code == 200
        assert not first.done()
        assert not second.done()
    finally:
        release.set()
        responses = await asyncio.gather(first, second)
        await pending
    assert [response.json() for response in responses] == [{"cancelled": True}, {"cancelled": True}]
    assert not list(root.glob(".workstep-clone-*"))


@pytest.mark.anyio
async def test_project_actor_cannot_cancel_host_clone(api_context):
    import uuid
    from services.remote_access import ActorSnapshot, actor_context
    client, _root = api_context
    actor = ActorSnapshot("user", "User", "device", "Device", "remote", project_id="limited-project")
    with actor_context(actor):
        response = await client.post("/api/project/clone-cancel", json={"clone_id": str(uuid.uuid4())})
    assert response.status_code == 403


@pytest.mark.anyio
async def test_cancel_reports_cleanup_failure_without_registering(api_context, monkeypatch):
    import uuid
    import main
    from services import project_clone
    client, root = api_context
    target = root / "cleanup-failed"
    target.mkdir()
    entered = asyncio.Event()
    original = project_clone.shutil.rmtree
    async def clone(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()
    def fail_cleanup(path, *args, **kwargs):
        if Path(path).name.startswith(".workstep-clone-"):
            raise PermissionError("private filesystem detail")
        return original(path, *args, **kwargs)
    monkeypatch.setattr(project_clone.git_service, "command", clone)
    monkeypatch.setattr(project_clone.shutil, "rmtree", fail_cleanup)
    clone_id = str(uuid.uuid4())
    pending = asyncio.create_task(client.post("/api/project/init", json={"path": str(target), "git_url": "https://example.com/repo.git", "clone_id": clone_id}))
    await asyncio.wait_for(entered.wait(), 2)
    response = await client.post("/api/project/clone-cancel", json={"clone_id": clone_id})
    assert response.status_code == 500
    assert "clean up clone files" in response.text
    assert "private filesystem detail" not in response.text
    assert (await pending).status_code == 500
    repeated = await client.post("/api/project/clone-cancel", json={"clone_id": clone_id})
    assert repeated.status_code == 500
    assert list(target.iterdir()) == []
    assert main.project_manager.get_project(target) is None
    assert len(list(root.glob(".workstep-clone-*"))) == 1
