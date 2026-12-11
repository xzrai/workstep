"""Shared-image build contracts; runtime smoke checks live in verify_shared_image.py."""

from pathlib import Path
import json
import os
import re
import shutil
import subprocess
import tempfile
import tomllib
import unittest
import importlib.util
from unittest.mock import Mock


ROOT = Path(__file__).resolve().parents[2]


class SharedImageTests(unittest.TestCase):
    def image_checker(self):
        spec = importlib.util.spec_from_file_location('image_checker', ROOT / 'scripts/verify-shared-image.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_p2p_bootstrap_requires_and_fetches_actual_connection_assets(self):
        fetch = Mock(return_value='/* connection asset */')
        page = '<link href="/p2p-bootstrap/style.css"><script src="/p2p-bootstrap/bootstrap.js"></script>'
        self.image_checker().verify_p2p_bootstrap(page, fetch)
        self.assertEqual(set(call.args[0] for call in fetch.call_args_list), {
            '/p2p-bootstrap/style.css', '/p2p-bootstrap/bootstrap.js', '/p2p/rtc-worker.js'})

    def test_p2p_bootstrap_fetches_cache_versioned_asset_urls(self):
        fetch = Mock(return_value='/* connection asset */')
        page = ('<link href="/p2p-bootstrap/style.css?v=abc123">'
                '<script src="/p2p-bootstrap/bootstrap.js?v=def456"></script>')
        self.image_checker().verify_p2p_bootstrap(page, fetch)
        self.assertEqual(set(call.args[0] for call in fetch.call_args_list), {
            '/p2p-bootstrap/style.css?v=abc123', '/p2p-bootstrap/bootstrap.js?v=def456',
            '/p2p/rtc-worker.js'})

    def test_p2p_bootstrap_rejects_missing_assets_and_workbench_fallback(self):
        check = self.image_checker().verify_p2p_bootstrap
        page = '<link href="/p2p-bootstrap/style.css"><script src="/p2p-bootstrap/bootstrap.js"></script>'
        for invalid in ('', page.replace('/p2p-bootstrap/style.css', '/missing.css'),
                        page + '<script src="/workspace-assets/index.js"></script>'):
            with self.subTest(page=invalid), self.assertRaises(AssertionError):
                check(invalid, Mock(return_value='asset'))
        for body in ('', '<!doctype html><div id="root"></div>'):
            with self.subTest(body=body), self.assertRaises(AssertionError):
                check(page, Mock(return_value=body))
        with self.assertRaises(FileNotFoundError):
            check(page, Mock(side_effect=FileNotFoundError('asset missing')))

    def test_default_build_includes_browser_without_external_runtime(self):
        dockerfile = (ROOT / "Dockerfile").read_text()
        stages = re.split(r"(?m)^FROM ", dockerfile)[1:]
        browser = next((stage for stage in stages if stage.splitlines()[0].endswith(" AS browser-runtime")), None)
        self.assertIsNotNone(browser, "Default image must build its own browser runtime")
        self.assertEqual(stages[-1].splitlines()[0], "browser-runtime")
        self.assertIn("playwright install --with-deps chromium", browser)
        self.assertIn("PLAYWRIGHT_BROWSERS_PATH=/opt/workstep-browser/browsers", browser)
        self.assertNotRegex(browser, r"(?m)^(?:COPY|ADD)\s", "Application files must not invalidate browser installation")
        self.assertNotIn("WORKSTEP_RUNTIME_IMAGE", dockerfile)
        self.assertFalse((ROOT / "Dockerfile.browser-runtime").exists())

    def test_release_build_restores_and_exports_all_intermediate_layers(self):
        workflow = (ROOT / ".github/workflows/desktop-release.yml").read_text()
        build = workflow.split("docker buildx build", 1)[1].split("digest=", 1)[0]
        self.assertIn('--cache-from "type=registry,ref=$repository:buildcache"', build)
        self.assertIn('--cache-to "type=registry,ref=$repository:buildcache,mode=max"', build)

    def test_image_only_dispatch_skips_desktop_and_validates_before_latest(self):
        workflow = (ROOT / ".github/workflows/desktop-release.yml").read_text()
        self.assertIn("image_only:\n", workflow)
        for name in ("macos", "windows", "linux", "publish-draft"):
            job = workflow.split(f"\n  {name}:\n", 1)[1].split("\n  ", 1)[0]
            self.assertIn("if: ${{ !inputs.image_only }}", job)
        self.assertIn('build_tag="build-${GITHUB_SHA}"', workflow)
        self.assertIn('sudo python3 "$RUNNER_TEMP/verify-shared-image.py" "$repository@$digest"', workflow)
        smoke = workflow.index('python3 "$RUNNER_TEMP/verify-shared-image.py" "$repository@$digest"')
        promote = workflow.index('docker buildx imagetools create --tag "$repository:latest" "$repository@$digest"')
        self.assertLess(smoke, promote)

    def test_tagged_images_also_run_isolated_runtime_acceptance(self):
        workflow = (ROOT / ".github/workflows/desktop-release.yml").read_text()
        self.assertIn('\n          sudo python3 "$RUNNER_TEMP/verify-shared-image.py" "$repository@$digest"\n', workflow)
        self.assertIn('WORKFLOW_SHA: ${{ github.workflow_sha }}', workflow)
        self.assertIn('git show "$WORKFLOW_SHA:scripts/verify-shared-image.py"', workflow)

    def test_system_git_points_to_image_managed_git(self):
        self.assertIn("RUN ln -sf /root/.workstep/runtime/base/git/bin/git /usr/bin/git",
                      (ROOT / "Dockerfile").read_text())

    def test_web_build_includes_shared_skin_json_before_compilation(self):
        stage = (ROOT / "Dockerfile").read_text().split("WORKDIR /app/apps/gateway-web", 1)[0]
        copy = "COPY apps/daemon/data/skins /app/apps/daemon/data/skins"
        self.assertIn(copy, stage)
        self.assertLess(stage.index(copy), stage.index("RUN yarn build"))
        # Both imported files must be available at the same relative paths as on disk.
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / "apps/daemon/data/skins"
            shutil.copytree(ROOT / "apps/daemon/data/skins", target)
            imports = []
            for path in (ROOT / "apps/web/src").rglob("*"):
                if path.suffix in {".ts", ".tsx"}:
                    for value in re.findall(r"from ['\"]([^'\"]*daemon/data/skins/[^'\"]+\.json)['\"]", path.read_text()):
                        resolved = ((Path(temporary) / path.relative_to(ROOT)).parent / value).resolve()
                        self.assertIsInstance(json.loads(resolved.read_text()), dict)
                        imports.append(value)
            self.assertGreaterEqual(len(imports), 2)

    def test_web_build_includes_desktop_diagnostic_dependencies(self):
        stage = (ROOT / "Dockerfile").read_text().split("RUN yarn build", 1)[0]
        files = (
            "package.json",
            "src/diagnostic-privacy.mjs",
            "src/diagnostic-privacy.d.mts",
            "src/feedback-summary.mjs",
            "src/feedback-summary.d.mts",
            "src/runtime-diagnostics.js",
            "src/runtime-diagnostics-view.js",
            "src/runtime-diagnostics.css",
        )
        for relative in files:
            source = f"apps/desktop/{relative}"
            with self.subTest(source=source):
                self.assertTrue((ROOT / source).is_file())
                self.assertIn(f"COPY {source} /app/{source}", stage)

    def test_frontend_install_uses_mirror_for_registry_and_locked_tarballs(self):
        dockerfile = (ROOT / "Dockerfile").read_text().split(" AS git-build", 1)[0]
        self.assertIn("ARG NPM_REGISTRY=https://registry.npmmirror.com", dockerfile)
        self.assertIn("COREPACK_NPM_REGISTRY=${NPM_REGISTRY}", dockerfile)
        self.assertIn('npm config set registry "$NPM_REGISTRY"', dockerfile)
        self.assertIn('yarn config set registry "$NPM_REGISTRY"', dockerfile)
        installs = [run for run in re.findall(r"(?m)^RUN (.*)", dockerfile.replace("\\\n", ""))
                    if "yarn install" in run]
        self.assertEqual(len(installs), 3)
        for app, run in zip(("web", "gateway-web", "landing"), installs):
            with self.subTest(app=app), tempfile.TemporaryDirectory() as temporary:
                self.assertIn("--frozen-lockfile", run)
                rewrite = re.search(r"sed [^\n]+? yarn\.lock(?=\s|$)", run)
                self.assertIsNotNone(rewrite)
                self.assertLess(run.index(rewrite.group()), run.index("yarn install"))
                original = (ROOT / "apps" / app / "yarn.lock").read_text()
                lock = Path(temporary) / "yarn.lock"
                for registry in ("https://registry.npmmirror.com", "https://registry.npmjs.org"):
                    lock.write_text(original)
                    subprocess.run(["sh", "-c", rewrite.group()], cwd=temporary, check=True,
                                   env={**os.environ, "NPM_REGISTRY": registry})
                    expected = re.sub(r"https://registry\.(?:yarnpkg\.com|npmjs\.org)/",
                                      registry + "/", original)
                    self.assertEqual(lock.read_text(), expected)

    def test_legacy_docker_syntax(self):
        compose = (ROOT / "docker-compose.yaml").read_text()
        self.assertTrue(compose.startswith('version: "3.7"\n'))
        dockerfile = (ROOT / "Dockerfile").read_text()
        self.assertNotIn("$BUILDPLATFORM", dockerfile)
        self.assertNotRegex(dockerfile, r"(?m)^COPY\s+--chmod")
        self.assertNotRegex(dockerfile, r"(?m)^RUN\s+--mount")

    @unittest.skipUnless(shutil.which("docker"), "Docker Compose is required")
    def test_compose_services_share_image_but_have_independent_commands_and_home(self):
        result = subprocess.run(
            ["docker", "compose", "config", "--format", "json"], cwd=ROOT,
            capture_output=True, text=True, check=True,
        )
        self.assertEqual(set(json.loads(result.stdout)["services"]), {"workstep"})
        compose = (ROOT / "docker-compose.yaml").read_text()
        enabled = "\n".join(line[2:] if line.startswith("# ") else line for line in compose.splitlines())
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "docker-compose.yaml"
            path.write_text(enabled)
            result = subprocess.run(
                ["docker", "compose", "--project-directory", str(ROOT), "-f", str(path), "config", "--format", "json"],
                capture_output=True, text=True, check=True,
            )
        services = json.loads(result.stdout)["services"]
        workstep, gateway = services["workstep"], services["gateway"]
        self.assertEqual(workstep["image"], gateway["image"])
        self.assertEqual(workstep["build"], gateway["build"])
        self.assertIn("main:app", workstep["command"])
        self.assertIn("gateway.app:app", gateway["command"])
        homes = [next(mount["source"] for mount in service["volumes"] if mount["target"] == "/root")
                 for service in (workstep, gateway)]
        self.assertNotEqual(*homes)
        self.assertNotIn("depends_on", gateway)

    def test_apps_do_not_import_each_others_frontend_source(self):
        for app, other in (("web", "gateway-web"), ("gateway-web", "web")):
            for path in (ROOT / "apps" / app / "src").rglob("*"):
                if path.suffix not in {".ts", ".tsx", ".css"}:
                    continue
                self.assertIsNone(
                    re.search(r"(?:from\s*|import\s*|@import\s*)['\"][^'\"]*/" + other + r"/src/", path.read_text()),
                    str(path.relative_to(ROOT)),
                )

    def test_image_contains_both_apps_and_gateway_workspace(self):
        dockerfile = (ROOT / "Dockerfile").read_text()
        self.assertIn("COPY apps/gateway /app/apps/gateway", dockerfile)
        self.assertIn("COPY packages/webrtc-signal /app/packages/webrtc-signal", dockerfile)
        self.assertIn("/app/packages/webrtc-signal", dockerfile)
        self.assertIn("EXPOSE 8765 3478/udp", dockerfile)
        self.assertIn("/app/apps/gateway-web/dist", dockerfile)
        self.assertIn("/app/apps/web/dist-gateway-share", dockerfile)
        self.assertIn("yarn build:gateway-share", dockerfile)

    def test_gateway_additions_preserve_shared_daemon_versions(self):
        lock = tomllib.loads((ROOT / "apps/daemon/uv.lock").read_text())
        versions = {}
        for package in lock["package"]:
            versions.setdefault(package["name"], set()).add(package["version"])
        for line in (ROOT / "scripts/container-gateway-requirements.txt").read_text().splitlines():
            if not line or line.startswith("#"):
                continue
            name, version = line.split("==", 1)
            if name in versions:
                self.assertIn(version, versions[name], f"Regenerate shared-image lock: {name}")


if __name__ == "__main__":
    unittest.main()
