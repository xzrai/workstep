"""Versioned runtime installation, with measured primary-package downloads.

Dependency resolution belongs to npm/uv/pip. Its bytes are deliberately not
mixed into the primary archive's download percentage.
"""
import asyncio
import importlib.metadata
import hashlib
import base64
import uuid
from datetime import datetime, timezone
from dataclasses import replace
from contextlib import asynccontextmanager
from tempfile import TemporaryDirectory
import json
import os
import shutil
import re
import sys
from pathlib import Path
from urllib.parse import quote

import httpx
from packaging.specifiers import SpecifierSet
from packaging.tags import sys_tags
from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import InvalidVersion, Version

from engines.core.packages import NativeRuntimeHandler, RuntimePackage
from engines.core.base import _has_pip, install_python_package, install_with_command
from engines.core.registry import list_all_engines
from services.config import CONFIG_DIR, config_store
from services.engine_packages import managed_package_version
from services.resource_download import ResourceDownload
from engines.core.process_cleanup import finish_cleanup


@asynccontextmanager
async def _temporary_directory(**kwargs):
    temporary = await asyncio.to_thread(TemporaryDirectory, **kwargs)
    try:
        yield Path(temporary.name)
    finally:
        await asyncio.to_thread(temporary.cleanup)


class EngineRuntimeManager:
    def __init__(self, directory: Path, *, transport=None):
        self.directory = directory
        self.transport = transport
        self._task: asyncio.Task | None = None
        self._busy = False
        self._states: dict[str, dict] = {}

    def package(self, engine_id: str) -> RuntimePackage:
        engine = list_all_engines().get(engine_id)
        if engine is None:
            raise ValueError("Unknown engine")
        if engine.RUNTIME_PACKAGE is None:
            raise ValueError("The engine version is managed by external installation or project dependency management")
        return engine.RUNTIME_PACKAGE

    def _engine_for_package(self, spec: RuntimePackage) -> tuple[str, type] | None:
        for engine_id, cls in list_all_engines().items():
            pkg = cls.RUNTIME_PACKAGE
            if pkg is not None and pkg.name == spec.name and pkg.kind == spec.kind:
                return engine_id, cls
        return None

    def _native_handler(self, spec: RuntimePackage) -> tuple[str, NativeRuntimeHandler]:
        found = self._engine_for_package(spec)
        if found is None:
            raise ValueError("Unknown native runtime")
        engine_id, cls = found
        handler = cls.native_runtime_handler()
        if handler is None:
            raise ValueError("Unknown native runtime")
        return engine_id, handler

    def installed_version(self, spec: RuntimePackage) -> str | None:
        if spec.kind == "native":
            _, handler = self._native_handler(spec)
            return handler.installed_version()
        if spec.kind == "pypi":
            try:
                return managed_package_version(spec.name)
            except importlib.metadata.PackageNotFoundError:
                # Builtin adapters may adopt an existing user-installed SDK in place.
                found = self._engine_for_package(spec)
                cls = found[1] if found else None
                return cls.get_version() if cls else None
        found = self._engine_for_package(spec)
        if found is None:
            return None
        cls = found[1]
        raw = cls.get_version() or ""
        match = re.search(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?", raw)
        return match.group() if match else None

    async def releases(self, spec: RuntimePackage) -> tuple[list[dict], str | None]:
        if spec.kind == "native":
            engine_id, handler = self._native_handler(spec)
            latest = await handler.latest_release(transport=self.transport)
            record = await asyncio.to_thread(self._read, engine_id)
            saved = record.get("native_releases", {})
            entries = {version: handler.validate_release(entry)
                       for version, entry in saved.items() if entry.get("platform") == latest["platform"]}
            entries[latest["version"]] = latest
            return sorted((entry for entry in entries.values() if Version(entry["version"]) >= Version(spec.minimum)),
                          key=lambda entry: Version(entry["version"]), reverse=True), latest["version"]
        url = (f"https://pypi.org/pypi/{quote(spec.name, safe='')}/json" if spec.kind == "pypi"
               else f"https://registry.npmjs.org/{quote(spec.name, safe='')}")
        async with httpx.AsyncClient(transport=self.transport, timeout=30) as client:
            response = await client.get(url)
            response.raise_for_status()
            data = response.json()
        entries = []
        tags = list(sys_tags())
        tag_rank = {tag: i for i, tag in enumerate(tags)}
        for version, value in data.get("releases" if spec.kind == "pypi" else "versions", {}).items():
            try:
                parsed = Version(version)
                if parsed < Version(spec.minimum):
                    continue
            except InvalidVersion:
                continue
            if spec.kind == "pypi":
                candidates = []
                for file in value:
                    if file.get("yanked") or not file.get("url"):
                        continue
                    requires = file.get("requires_python")
                    if requires and not SpecifierSet(requires).contains(".".join(map(str, sys.version_info[:3]))):
                        continue
                    filename = file["filename"]
                    # Wheels only: no arbitrary source builds or ambiguous size estimates.
                    try:
                        _, _, _, wheel_tags = parse_wheel_filename(filename)
                    except ValueError:
                        continue
                    rank = min((tag_rank[t] for t in wheel_tags if t in tag_rank), default=None)
                    if rank is not None:
                        candidates.append((rank, file))
                if not candidates:
                    continue
                file = min(candidates, key=lambda item: item[0])[1]
                entry = {"url": file["url"], "filename": file["filename"],
                         "size_bytes": file.get("size"), "sha256": file.get("digests", {}).get("sha256")}
            else:
                dist = value.get("dist", {})
                if not dist.get("tarball"):
                    continue
                entry = {"url": dist["tarball"], "filename": "package.tgz",
                         "size_bytes": None, "integrity": dist.get("integrity"), "shasum": dist.get("shasum")}
            entries.append({"version": version, "prerelease": parsed.is_prerelease, **entry})
        entries.sort(key=lambda e: Version(e["version"]), reverse=True)
        latest = data.get("info", {}).get("version") if spec.kind == "pypi" else data.get("dist-tags", {}).get("latest")
        versions = {e["version"] for e in entries}
        default = spec.default_version if spec.default_version in versions else latest
        if default not in versions:
            default = next((e["version"] for e in entries if not e["prerelease"]), None)
        return entries, default

    async def catalog(self, engine_id: str) -> dict:
        spec = self.package(engine_id)
        current = await asyncio.to_thread(self.installed_version, spec)
        error = None
        try:
            entries, default = await self.releases(spec)
        except (httpx.HTTPError, ValueError) as exc:
            entries, default = [], None
            error = f"Failed to read version list, please retry: {exc}"
        record = await asyncio.to_thread(self._read, engine_id)
        cls = list_all_engines()[engine_id]
        override = await asyncio.to_thread(cls.get_binary_override)
        return {"engine_id": engine_id, "current_version": current,
                "rollback_version": record.get("rollback_version"), "history": record.get("history", []),
                "requires_terms": cls.requires_third_party_terms_acceptance(),
                "terms_url": cls.third_party_terms_url(), "configured_path": override,
                "default_version": default, "minimum_version": spec.minimum,
                "requires_restart": spec.kind == "pypi",
                "size_scope": "primary_package", "versions": [
                    {k: e[k] for k in ("version", "prerelease", "size_bytes")} for e in entries
                ], "error": error}


    def _read(self, engine_id: str) -> dict:
        path = self.directory / f"{engine_id}.json"
        if not path.exists():
            return {}
        return json.loads(path.read_text())

    def _save(self, engine_id: str, record: dict):
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / f"{engine_id}.json"
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(record, ensure_ascii=False, indent=2))
        temporary.replace(path)

    async def operation(self, engine_id: str) -> dict | None:
        self.package(engine_id)
        if engine_id in self._states:
            return dict(self._states[engine_id])
        record = await asyncio.to_thread(self._read, engine_id)
        state = record.get("operation")
        if state and state["status"] in ("queued", "running"):
            state.update(status="failed", stage="failed", interrupted=True,
                         message="A backend restart interrupted installation. Retry or roll back.")
            await asyncio.to_thread(self._save, engine_id, record)
        return state

    async def recover_managed(self, engine_id: str, command_scope: dict) -> dict | None:
        """Resume only an already journaled managed operation, at its original target."""
        spec = self.package(engine_id)
        state = self._states.get(engine_id)
        if state is not None:
            return dict(state) if state.get("managed_command") == command_scope else None
        if self._busy:
            raise RuntimeError("An engine installation task is already in progress. Please wait for it to complete.")
        self._busy = True
        try:
            record = await asyncio.to_thread(self._read, engine_id)
            state = record.get("operation")
            if not state or state.get("managed_command") != command_scope:
                self._busy = False
                return None
            expected_action = "rollback" if command_scope.get("action") == "rollback" else "install"
            target = state.get("target_version")
            if (state.get("engine_id") != engine_id or state.get("action") != expected_action
                    or not isinstance(target, str)
                    or not re.fullmatch(r"[0-9][0-9A-Za-z.+-]{0,99}", target)
                    or (expected_action == "install" and target != command_scope.get("version"))):
                raise ValueError("Invalid managed recovery target")
            if state.get("status") in ("succeeded", "failed") and not state.get("interrupted"):
                self._busy = False
                return dict(state)
            if state.get("status") not in ("queued", "running", "failed"):
                raise ValueError("Invalid recovery operation status")
            # Keep the original operation ID, rollback target and previous version.
            # start(rollback=True) would resolve a possibly changed rollback target.
            cls = list_all_engines()[engine_id]
            if (cls.requires_third_party_terms_acceptance()
                    and not command_scope.get("accept_third_party_terms")):
                raise ValueError("Please read and accept the third-party service terms")
            if await asyncio.to_thread(cls.get_binary_override):
                raise ValueError("A custom executable path is currently in use. Please clear the path configuration before managing versions:")
            state.pop("interrupted", None)
            state.update(status="queued", stage="preparing", message="",
                         downloaded_bytes=0, total_bytes=None)
            await asyncio.to_thread(self._save, engine_id, record)
            self._states[engine_id] = state
            self._task = asyncio.create_task(self._run(engine_id, spec, state, record))
            return dict(state)
        except BaseException:
            self._busy = False
            raise

    async def start(self, engine_id: str, version: str | None, *, rollback=False, accept_terms=False,
                    managed_command: dict | None = None) -> dict:
        spec = self.package(engine_id)
        if self._busy:
            raise RuntimeError("An engine installation task is already in progress. Please wait for it to complete.")
        self._busy = True
        try:
            cls = list_all_engines()[engine_id]
            if cls.requires_third_party_terms_acceptance() and not accept_terms:
                raise ValueError("Please read and accept the third-party service terms")
            if await asyncio.to_thread(cls.get_binary_override):
                raise ValueError("A custom executable path is currently in use. Please clear the path configuration before managing versions:")
            record = await asyncio.to_thread(self._read, engine_id)
            if rollback:
                version = record.get("rollback_version")
                if not version:
                    raise ValueError("No rollback version available")
            if not version or not re.fullmatch(r"[0-9][0-9A-Za-z.+-]{0,99}", version):
                raise ValueError("Please select the exact version number")
            previous = await asyncio.to_thread(self.installed_version, spec)
            state = {"id": uuid.uuid4().hex, "engine_id": engine_id,
                     "action": "rollback" if rollback else "install", "target_version": version,
                     "previous_version": previous, "status": "queued", "stage": "preparing",
                     "downloaded_bytes": 0, "total_bytes": None, "size_scope": "primary_package",
                     "message": "", "started_at": datetime.now(timezone.utc).isoformat()}
            if managed_command is not None:
                state["managed_command"] = dict(managed_command)
            # Save the recovery target BEFORE changing anything in the environment.
            # A retry must not overwrite recovery with a partially installed version.
            failed = record.get("operation", {}).get("status") in ("failed", "running", "queued")
            can_restore = spec.kind != "native" or previous in record.get("native_releases", {})
            if previous and previous != version and can_restore and not (failed and record.get("rollback_version")):
                record["rollback_version"] = previous
            record["operation"] = state
            await asyncio.to_thread(self._save, engine_id, record)
            self._states[engine_id] = state
            self._task = asyncio.create_task(self._run(engine_id, spec, state, record))
            return dict(state)
        except BaseException:
            self._busy = False
            raise

    async def _download(
        self,
        entry: dict,
        destination: Path,
        state: dict,
        *,
        native_handler: NativeRuntimeHandler | None = None,
    ):
        if native_handler is not None or entry.get("sha512"):
            handler = native_handler
            if handler is None:
                last_error: Exception | None = None
                for cls in list_all_engines().values():
                    candidate = cls.native_runtime_handler()
                    if candidate is None:
                        continue
                    try:
                        candidate.validate_release(entry)
                        handler = candidate
                        break
                    except ValueError as exc:
                        last_error = exc
                if handler is None:
                    raise last_error or ValueError("Unknown native runtime")
            else:
                handler.validate_release(entry)
            cache = ResourceDownload(self.directory, handler.cache_key)
            state.update(stage="downloading", total_bytes=entry["size_bytes"])
            async with httpx.AsyncClient(transport=self.transport, timeout=60) as client:
                await cache.fetch(client, entry["url"], destination, entry["size_bytes"], entry["sha512"], state, kind="sha512")
            return
        url = httpx.URL(entry["url"])
        if url.scheme != "https" or url.host not in {"files.pythonhosted.org", "registry.npmjs.org"}:
            raise ValueError("The installation package address does not belong to the official package repository")
        expected = entry.get("sha256")
        algorithm = "sha256"
        if not expected and entry.get("integrity"):
            integrity = next((v for v in entry["integrity"].split() if v.startswith("sha512-")), "")
            if integrity:
                algorithm = "sha512"
                expected = base64.b64decode(integrity.split("-", 1)[1]).hex()
        if not expected and entry.get("shasum"):
            algorithm, expected = "sha1", entry["shasum"]
        if not expected:
            raise ValueError("Package repository did not provide checksums; unable to verify the installation package")
        digest = hashlib.new(algorithm)
        state.update(stage="downloading", total_bytes=entry.get("size_bytes"))
        async with httpx.AsyncClient(transport=self.transport, timeout=60, headers={"Accept-Encoding": "identity"}) as client:
            async with client.stream("GET", str(url)) as response:
                response.raise_for_status()
                length = response.headers.get("content-length")
                if length and length.isdigit():
                    state["total_bytes"] = int(length)
                file = await asyncio.to_thread(destination.open, "wb")
                try:
                    async for chunk in response.aiter_bytes(256 * 1024):
                        await asyncio.to_thread(file.write, chunk)
                        digest.update(chunk)
                        state["downloaded_bytes"] += len(chunk)
                finally:
                    await asyncio.to_thread(file.close)
        if state["total_bytes"] is not None and state["total_bytes"] != state["downloaded_bytes"]:
            raise ValueError("Installation package download incomplete, please retry")
        if digest.hexdigest() != expected:
            raise ValueError("Installation package verification failed, please try again")
        state["total_bytes"] = state["downloaded_bytes"]

    async def _install_python_archive(self, spec: RuntimePackage, archive: Path, version: str):
        package_dir = os.environ.get("WORKSTEP_ENGINE_PACKAGE_DIR", "").strip()
        if not package_dir:
            return await install_python_package(str(archive), upgrade=True)
        target = await asyncio.to_thread(lambda: Path(package_dir).expanduser().resolve())
        await asyncio.to_thread(target.parent.mkdir, parents=True, exist_ok=True)
        # pip --target does not remove older dist-info. Stage the shared site,
        # then remove only metadata superseded by the installer report.
        async with _temporary_directory(prefix=".workstep-packages-", dir=target.parent, ignore_cleanup_errors=True) as temporary:
            stage = temporary / "packages"
            report = temporary / "install-report.json"
            if await asyncio.to_thread(target.exists):
                await asyncio.to_thread(shutil.copytree, target, stage)
            else:
                await asyncio.to_thread(stage.mkdir)
            if await asyncio.to_thread(_has_pip):
                command = [
                    sys.executable, "-m", "pip", "install", "--upgrade", "--target", str(stage),
                    "--report", str(report), str(archive),
                ]
            elif await asyncio.to_thread(shutil.which, "uv"):
                command = ["uv", "pip", "install", "--upgrade", "--target", str(stage), str(archive)]
            else:
                raise ValueError("uv or pip not found, unable to install Python SDK package")
            result = await install_with_command(command, display=spec.name)
            if not result.success:
                return result

            def validate_and_switch():
                installed = (
                    {
                        canonicalize_name(item["metadata"]["name"]): item["metadata"]["version"]
                        for item in json.loads(report.read_text())["install"]
                    }
                    if report.exists() else {canonicalize_name(spec.name): version}
                )
                for info in stage.glob("*.dist-info"):
                    distribution = importlib.metadata.PathDistribution(info)
                    name = canonicalize_name(distribution.metadata.get("Name", ""))
                    if name in installed and distribution.version != installed[name]:
                        shutil.rmtree(info)
                current = next((d.version for d in importlib.metadata.distributions(path=[str(stage)])
                                if canonicalize_name(d.metadata.get("Name", "")) == canonicalize_name(spec.name)), None)
                if current != version:
                    raise ValueError("Temporary installation directory version check failed, original installation remains unchanged")
                backup = temporary / "previous"
                had_target = target.exists()
                if had_target:
                    target.rename(backup)
                try:
                    stage.rename(target)
                except BaseException:
                    if had_target:
                        backup.rename(target)
                    raise
            await asyncio.to_thread(validate_and_switch)
            return result

    async def _run(self, engine_id: str, spec: RuntimePackage, state: dict, record: dict):
        terminal = {}
        try:
            state["status"] = "running"
            async with asyncio.timeout(900):
                release_spec = replace(spec, minimum="0") if state["action"] == "rollback" else spec
                entries, _ = await self.releases(release_spec)
                entry = next((e for e in entries if e["version"] == state["target_version"]), None)
                if entry is None:
                    raise ValueError("This version is unavailable or does not meet the current platform and minimum version requirements. Please refresh the version list:")
                if spec.kind == "native":
                    record.setdefault("native_releases", {})[entry["version"]] = entry
                    await asyncio.to_thread(self._save, engine_id, record)
                native_handler = self._native_handler(spec)[1] if spec.kind == "native" else None
                async with _temporary_directory(prefix="workstep-engine-") as directory:
                    destination = directory / entry["filename"]
                    if destination.parent != directory:
                        raise ValueError("Invalid installer file name")
                    await self._download(entry, destination, state, native_handler=native_handler)
                    state["stage"] = "installing"
                    await asyncio.to_thread(self._save, engine_id, record)
                    if spec.kind == "pypi":
                        result = await self._install_python_archive(spec, destination, state["target_version"])
                    elif spec.kind == "npm":
                        result = await install_with_command(["npm", "install", "-g", str(destination)], display=spec.name)
                    else:
                        await finish_cleanup(asyncio.to_thread(native_handler.install_archive, destination, state["target_version"]))
                        result = None
                    if result is not None and not result.success:
                        raise ValueError(result.message)
                    state["stage"] = "verifying"
                    current = await asyncio.to_thread(self.installed_version, spec)
                    if current != state["target_version"]:
                        raise ValueError(f"Post-installation version check failed: expected {state['target_version']}, actual {current or 'not found'}; retry or rollback")
            await asyncio.to_thread(config_store.set_engine_verified, engine_id, False)
            from engines.core.registry import refresh_registry
            await asyncio.to_thread(refresh_registry)
            record.setdefault("history", []).append({"from_version": state["previous_version"],
                "to_version": state["target_version"], "action": state["action"], "at": state["started_at"]})
            record["history"] = record["history"][-20:]
            if state["action"] == "rollback":
                previous = state["previous_version"]
                record["rollback_version"] = previous if previous != state["target_version"] else None
            terminal = dict(status="succeeded", stage="completed", message=(
                "版本切换完成，请重启后台服务后重新扫描和测试引擎" if spec.kind == "pypi"
                else "版本切换完成，请重新测试引擎"))
        except asyncio.CancelledError:
            terminal = dict(status="failed", stage="failed", message="Installation was interrupted. Retry or roll back.")
            raise
        except Exception as exc:
            terminal = dict(status="failed", stage="failed", message=str(exc) or "Installation failed or timed out. Retry or roll back.")
        finally:
            # Publish completion only after the recovery record is durable.
            record["operation"] = {**state, **terminal}
            try:
                await asyncio.to_thread(self._save, engine_id, record)
            except Exception as exc:
                state.update(status="failed", stage="failed", message=f"Could not save the installation result. Check the disk and scan again: {exc}")
            else:
                state.update(terminal)
            finally:
                self._busy = False

    @asynccontextmanager
    async def legacy_operation(self):
        if self._busy:
            raise RuntimeError("An engine installation task is already in progress. Please wait for it to complete.")
        self._busy = True
        try:
            yield
        finally:
            self._busy = False

    async def shutdown(self):
        if self._task and not self._task.done():
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)


runtime_manager = EngineRuntimeManager(CONFIG_DIR / "engine-runtimes")
