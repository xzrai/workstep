from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]


def test_start_script_does_not_kill_unrelated_port_owners():
    start = (ROOT / "start.sh").read_text()
    stop = (ROOT / "stop.sh").read_text()

    assert "kill $(lsof" not in start
    assert "kill $(lsof" not in stop
    assert 'stop_service "$PID_DIR/daemon.pid"' in start
    assert 'stop_service "$PID_DIR/daemon.pid"' in stop


def test_source_entrypoint_uses_project_package_manager():
    start = (ROOT / "start.sh").read_text()

    assert "command -v corepack" in start
    assert "command -v yarn" in start
    assert "YARN_COMMAND=(corepack yarn)" in start
    assert "YARN_COMMAND=(yarn)" in start
    assert "run_yarn install --frozen-lockfile" in start
    assert "run_yarn build" in start


def test_source_entrypoint_preserves_click_installed_engine_sdks():
    start = (ROOT / "start.sh").read_text()

    assert 'uv run --no-sync uvicorn main:app --log-config data/logging.json' in start


def test_release_workflow_builds_unsigned_without_signing_secrets():
    workflow = (ROOT / ".github" / "workflows" / "desktop-release.yml").read_text()

    for secret_name in (
        "MAC_CSC_LINK",
        "MAC_CSC_KEY_PASSWORD",
        "APPLE_ID",
        "APPLE_APP_SPECIFIC_PASSWORD",
        "APPLE_TEAM_ID",
        "WIN_CSC_LINK",
        "WIN_CSC_KEY_PASSWORD",
    ):
        assert secret_name not in workflow

    assert 'CSC_IDENTITY_AUTO_DISCOVERY: "false"' in workflow
    assert "--config.mac.identity=-" in workflow
    assert "--config.mac.notarize=false" in workflow
    assert "--config.win.forceCodeSigning=false" in workflow
    assert "Get-AuthenticodeSignature" not in workflow
    assert "actions/attest" not in workflow
    assert "attestations: write" not in workflow


def test_release_workflow_builds_supported_desktop_architectures_only():
    workflow = (ROOT / ".github" / "workflows" / "desktop-release.yml").read_text()
    backend_builder = (ROOT / "apps" / "desktop" / "build-backend.ps1").read_text()

    macos_job, windows_and_later = workflow.split("  windows:\n", 1)
    windows_job = windows_and_later.split("  linux:\n", 1)[0]

    assert "runs-on: ${{ matrix.runner }}" in macos_job
    assert "runner: macos-15" in macos_job
    assert "runner: macos-15-intel" in macos_job
    assert "arch: arm64" in macos_job and "arch: x64" in macos_job
    assert '--${{ matrix.arch }}' in macos_job
    assert "--config.electronFuses.enableCookieEncryption=false" in macos_job
    assert "enableCookieEncryption" not in windows_and_later
    assert "desktop-macos-${{ matrix.arch }}" in macos_job
    assert 'macos-desktop-acceptance.cjs' in macos_job
    assert 'lipo -archs' in macos_job

    assert "runs-on: windows-2025" in windows_job
    assert "WORKSTEP_WINDOWS_PYTHON_ARCH: x86_64" in windows_job
    assert "--x64" in windows_job
    assert "desktop-windows-x64" in windows_job
    assert '"dist/WorkStep-windows-x64.exe"' in windows_job
    assert "ia32" not in workflow
    assert "$env:WORKSTEP_WINDOWS_PYTHON_ARCH" in backend_builder
    assert '"cpython-$PythonVersion-windows-$PythonArch-none"' in backend_builder


def test_release_publish_job_checks_out_tag_before_verification():
    workflow = (ROOT / ".github" / "workflows" / "desktop-release.yml").read_text()
    publish_job = workflow.split("  publish-draft:\n", 1)[1]

    assert "actions/checkout@" in publish_job
    assert 'ref: "${{ inputs.tag || github.ref }}"' in publish_job
    assert "gh release create" in publish_job
    assert "--verify-tag" in publish_job


def test_macos_release_budget_includes_installer_acceptance_upload_and_cache_cleanup():
    import re
    workflow = (ROOT / ".github/workflows/desktop-release.yml").read_text()
    job = workflow.split("  macos:\n", 1)[1].split("  windows:\n", 1)[0]
    # v1.0.25 completed its Intel installer and acceptance, then hit the
    # 25-minute job limit while saving cache. Keep a bounded cleanup margin.
    assert 35 <= int(re.search(r"timeout-minutes: (\d+)", job).group(1)) <= 45


def test_release_publish_job_refreshes_an_existing_draft_only():
    workflow = (ROOT / ".github" / "workflows" / "desktop-release.yml").read_text()
    publish_job = workflow.split("  publish-draft:\n", 1)[1]

    assert 'gh release view "$RELEASE_TAG" --json isDraft --jq .isDraft' in publish_job
    assert 'existing_release="$(gh release view' in publish_job
    assert 'if [ "$existing_release" = "true" ]; then' in publish_job
    assert 'gh release upload "$RELEASE_TAG" release/* --clobber' in publish_job
    assert 'gh release delete-asset "$RELEASE_TAG" builder-debug.yml --yes' in publish_job
    draft_branch, published_branch = publish_job.split(
        'elif [ "$existing_release" = "false" ]; then', 1
    )
    published_branch = published_branch.split("\n          else", 1)[0]
    assert 'gh release edit "$RELEASE_TAG" --notes-file "$RUNNER_TEMP/release-notes.md"' in draft_branch
    assert "gh release edit" not in published_branch
    assert "gh release upload" not in published_branch
    assert "gh release delete" not in published_branch
    assert "--draft=false" not in publish_job
    assert '--target "$GITHUB_SHA"' not in publish_job
    assert 'elif [ "$existing_release" = "false" ]; then' in publish_job
    assert 'exit 1' in publish_job


def test_ci_runs_health_canaries_in_isolation_sensitive_stage():
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    daemon_stage, isolation_stage = workflow.split(
        "      - name: Isolation-sensitive daemon contracts\n", 1
    )

    assert "-k 'not does_not_block_health'" in daemon_stage
    assert "pytest -k does_not_block_health" in isolation_stage


def test_release_artifacts_exclude_electron_builder_debug_metadata():
    workflow = (ROOT / ".github" / "workflows" / "desktop-release.yml").read_text()

    assert "apps/desktop/dist/*.yml" not in workflow
    assert "apps/desktop/dist/latest-*-mac.yml" in workflow
    assert "apps/desktop/dist/latest-x64.yml" in workflow
    assert "apps/desktop/dist/latest-linux.yml" in workflow


def test_windows_acceptance_is_a_release_gate_and_supports_published_package_retests():
    release = (ROOT / ".github/workflows/desktop-release.yml").read_text()
    windows = release.split("  windows:\n", 1)[1].split("  linux:\n", 1)[0]
    assert "windows-desktop-acceptance.cjs" in windows
    assert windows.index("windows-desktop-acceptance.cjs") < windows.index("name: desktop-windows-x64")
    assert "if: always()" in windows
    assert "continue-on-error" not in windows
    assert 'report.success -ne $true' in windows
    smoke = (ROOT / ".github/workflows/desktop-package-smoke.yml").read_text()
    assert "acceptance_tag:" in smoke and "previous_tag:" in smoke
    assert "windows-acceptance:" in smoke
    assert "SHA256SUMS.txt" in smoke
    assert "windows-desktop-acceptance.cjs" in smoke
    assert "--previous-installer" in smoke
    assert smoke.count('report.success -ne $true') == 2
    assert "gh release edit" not in smoke and "gh release upload" not in smoke


def test_windows_smoke_build_can_verify_fixes_without_publishing_a_release():
    smoke = (ROOT / ".github/workflows/desktop-package-smoke.yml").read_text()
    windows = smoke.split("  windows:\n", 1)[1].split("  linux:\n", 1)[0]
    assert "windows_only:" in smoke
    assert "windows-desktop-acceptance.cjs" in windows
    assert windows.index("windows-desktop-acceptance.cjs") < windows.index("name: desktop-smoke-windows-x64")
    assert "--previous-installer" in windows
    assert "WORKSTEP_BUILD_VERSION: smoke-" not in windows


def test_windows_sandbox_acceptance_uses_real_release_and_never_publishes():
    smoke = (ROOT / ".github/workflows/desktop-package-smoke.yml").read_text()
    sandbox = smoke.split("  windows-sandbox:\n", 1)[1].split("  windows-acceptance:\n", 1)[0]
    assert "sandbox_tag:" in smoke
    assert "runs-on: windows-2025" in sandbox
    assert "windows-sandbox-acceptance.cjs" in sandbox
    assert "SHA256SUMS.txt" in sandbox
    assert "sandboxReport.success -ne $true" in sandbox
    assert "if: always()" in sandbox
    assert "continue-on-error" not in sandbox
    assert "gh release edit" not in smoke and "gh release upload" not in smoke


def test_repository_readmes_present_the_product_and_current_desktop_support():
    readmes = {
        "README.md": (
            "## What can you do with it?",
            "docs/README.md",
            "#docs",
        ),
        "README.zh-CN.md": (
            "## 用它完成什么？",
            "docs/README.md",
            "#docs",
        ),
    }

    for filename, required_copy in readmes.items():
        content = (ROOT / filename).read_text()

        assert '<div align="center">' in content
        assert all(copy in content for copy in required_copy)
        assert "macOS Apple Silicon" in content
        assert "Windows x64" in content
        assert "Linux x64" in content
        assert "macOS Intel" in content
        assert "Windows x86" not in content
