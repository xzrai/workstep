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
