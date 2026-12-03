// Install and exercise original AppImages only on disposable native Linux runners.
const assert = require('node:assert/strict')
const fs = require('node:fs/promises')
const { createReadStream } = require('node:fs')
const path = require('node:path')
const net = require('node:net')
const { spawn, execFileSync } = require('node:child_process')
const { createHash } = require('node:crypto')
const { parseArgs } = require('node:util')
const { validateVersion, validateRuntime, validatePersistence, openSettings,
  waitFor, closeDesktop, cleanupBrowser, installCompletionGuard, execute } = require('./windows-desktop-acceptance.cjs')
const { stopChild } = require('./macos-desktop-acceptance.cjs')

function validateOptions(input, platform = process.platform, arch = process.arch, env = process.env) {
  assert(platform === 'linux' && env.GITHUB_ACTIONS === 'true' && env.RUNNER_TEMP,
    'Acceptance requires a disposable GitHub Linux runner')
  assert.equal(arch, 'x64', 'Linux acceptance requires native x64')
  assert(input.installer?.endsWith('.AppImage'), 'Original AppImage required')
  assert(input.checksums, 'Original checksum manifest required')
  assert(input['previous-installer']?.endsWith('.AppImage') && input['previous-checksums'], 'Original upgrade baseline required')
  return { ...input, version: validateVersion(input.version), 'previous-version': validateVersion(input['previous-version']) }
}
function verifyChecksum(digest, text) {
  const entries = text.split(/\r?\n/).map(line => line.match(/^([a-f0-9]{64})\s+\*?WorkStep-linux-x64\.AppImage$/)).filter(Boolean)
  assert.equal(entries.length, 1, 'Expected one Linux installer checksum')
  assert.equal(digest, entries[0][1], 'Installer checksum mismatch')
}
async function sha256(file) {
  const hash = createHash('sha256')
  for await (const chunk of createReadStream(file)) hash.update(chunk)
  return hash.digest('hex')
}
async function freePort() {
  const server = net.createServer()
  await new Promise((resolve, reject) => { server.once('error', reject); server.listen(0, '127.0.0.1', resolve) })
  const port = server.address().port
  await new Promise(resolve => server.close(resolve))
  return port
}
async function pageApi(page, endpoint, method = 'GET', body) {
  const result = await page.evaluate(async ({ endpoint, method, body }) => {
    const response = await fetch(endpoint, { method, headers: { 'Content-Type': 'application/json' },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }) })
    return { status: response.status, text: await response.text() }
  }, { endpoint, method, body })
  assert(result.status >= 200 && result.status < 300, `${endpoint}: HTTP ${result.status}`)
  return JSON.parse(result.text)
}
async function followDeepLink(page, origin, invoke) {
  // AppImage waits for its wrapper cleanup; the SPA can redirect before it exits.
  const navigation = page.waitForURL(`${origin}/`, { waitUntil: 'commit' })
  await Promise.all([navigation, Promise.resolve().then(invoke)])
}
async function runAcceptance(input) {
  const options = validateOptions(input)
  const root = await fs.mkdtemp(path.join(process.env.RUNNER_TEMP, 'workstep-linux-'))
  const reportDir = path.join(process.env.RUNNER_TEMP, 'linux-acceptance-report')
  await fs.mkdir(reportDir, { recursive: true })
  const report = { version: options.version, previousVersion: options['previous-version'], checks: [], success: false,
    gaps: ['Physical desktop, distribution-specific integration and GPU drivers', 'Tray, native notifications and external browser handoff',
      'Real authenticated LLM execution and Podman sandbox', 'Online update download (deterministic release cache used)'] }
  const record = name => { report.checks.push({ name }); console.log(`PASS ${name}`) }
  const { chromium } = require('playwright-core')
  async function fixture(name) {
    const home = path.join(root, name, 'home')
    const value = { home, config: path.join(home, '.workstep'), profile: path.join(home, '.config/WorkStep'),
      executable: path.join(home, 'Applications/WorkStep.AppImage'), project: path.join(home, 'projects/中文项目 with spaces') }
    await fs.mkdir(value.project, { recursive: true })
    await fs.mkdir(path.dirname(value.executable), { recursive: true })
    return value
  }
  async function install(source, current) {
    await fs.copyFile(source, current.executable)
    await fs.chmod(current.executable, 0o755)
    assert.equal(await sha256(current.executable), await sha256(source), 'Installed AppImage differs from original')
    assert.match(execFileSync('file', ['-b', current.executable], { encoding: 'utf8' }), /x86-64/, 'Native x64 AppImage required')
  }
  async function session(current, label, version, seed) {
    await fs.mkdir(current.profile, { recursive: true })
    await fs.writeFile(path.join(current.profile, 'desktop-update.json'), JSON.stringify({
      currentVersion: version, latestVersion: version, updateAvailable: false,
      releaseUrl: `https://github.com/xzregg/workstep/releases/tag/v${version}`, checkedAt: Date.now(),
    }))
    const port = await freePort()
    const log = await fs.open(path.join(reportDir, `${label}.log`), 'w')
    const runtimeEnv = { ...process.env, HOME: current.home, XDG_CONFIG_HOME: path.join(current.home, '.config'),
      XDG_CACHE_HOME: path.join(current.home, '.cache'), XDG_DATA_HOME: path.join(current.home, '.local/share'),
      WORKSTEP_ENV: 'production', WORKSTEP_CONFIG_DIR: current.config,
      WORKSTEP_ENGINE_PACKAGE_DIR: path.join(current.config, 'runtime/python-packages') }
    const child = spawn(current.executable, [`--remote-debugging-port=${port}`, '--remote-debugging-address=127.0.0.1',
      `--user-data-dir=${current.profile}`, '--backend-port=0', '--lang=zh-CN'], {
      env: runtimeEnv,
      stdio: ['ignore', log.fd, log.fd],
    })
    let browser, page, launchError
    child.once('error', error => { launchError = error })
    const pageErrors = []
    try {
      await waitFor(async () => {
        if (launchError) throw launchError
        assert(child.exitCode === null, `Desktop exited ${child.exitCode}`)
        return fetch(`http://127.0.0.1:${port}/json/version`, { signal: AbortSignal.timeout(1000) }).then(r => r.ok, () => false)
      }, 'Original AppImage did not start')
      browser = await chromium.connectOverCDP(`http://127.0.0.1:${port}`)
      page = await waitFor(() => browser.contexts().flatMap(c => c.pages()).find(p => p.url().startsWith('http://127.0.0.1:')),
        'Desktop did not load bundled frontend')
      page.on('pageerror', error => pageErrors.push(error.message))
      page.setDefaultTimeout(30000)
      await page.locator('#root .app-shell').waitFor({ state: 'visible' })
      const origin = new URL(page.url()).origin
      validateRuntime(page.url(), await pageApi(page, '/api/health'),
        await page.evaluate(() => window.workstepDesktop.updates.status()), version)
      const denied = await fetch(origin + '/api/project/list', { signal: AbortSignal.timeout(3000) })
      assert([401, 403].includes(denied.status), 'Desktop business API must require authentication')
      record(`${label}: original AppImage, Electron window, bundled daemon version and authentication`)
      await page.evaluate(() => localStorage.setItem('workstep.locale', JSON.stringify({ state: { locale: 'zh-CN' }, version: 0 })))
      if (seed) {
        await pageApi(page, '/api/system-settings', 'PUT', { user_name: 'Linux验收用户' })
        const project = await pageApi(page, '/api/project/init', 'POST', { name: 'Linux验收项目', path: current.project })
        const query = `?project_id=${encodeURIComponent(project.id)}`
        const workflow = await pageApi(page, `/api/workflow/create${query}`, 'POST', { name: '验收流程' })
        const task = await pageApi(page, `/api/task/create${query}`, 'POST', { title: '验收任务', auto_start: false, workflow_id: workflow.id })
        const memory = '# Linux记忆\n\n重启与升级后保留。\n'
        await pageApi(page, `/api/fs/memory${query}`, 'PUT', { content: memory })
        current.saved = { projectId: project.id, projectName: project.name, workflowId: workflow.id, taskId: task.id, title: task.title, memory }
      }
      assert.equal((await pageApi(page, '/api/system-settings')).user_name, 'Linux验收用户')
      const saved = current.saved, query = `?project_id=${encodeURIComponent(saved.projectId)}`
      validatePersistence(saved, await pageApi(page, '/api/project/list'), await pageApi(page, `/api/task/${saved.taskId}${query}`),
        await pageApi(page, `/api/fs/memory${query}`))
      await page.goto(`${origin}/tasks?project=${encodeURIComponent(saved.projectName)}&workflow=${encodeURIComponent(saved.workflowId)}`)
      await page.getByText(saved.title, { exact: true }).first().waitFor({ state: 'visible' })
      await page.screenshot({ path: path.join(reportDir, `${label}-tasks.png`) })
      await openSettings(page)
      await page.locator('.desktop-update-version').filter({ hasText: version }).waitFor({ state: 'visible' })
      await page.screenshot({ path: path.join(reportDir, `${label}-settings.png`) })
      assert.deepEqual(pageErrors, [], 'Renderer errors')
      record(`${label}: UTF-8 settings, project/task/memory persistence and actual task/settings UI`)
      await followDeepLink(page, origin, () => execute(current.executable, [`--user-data-dir=${current.profile}`, 'workstep://open'],
        { env: runtimeEnv, timeout: 30000 }))
      record(`${label}: deep link reaches the existing desktop instance`)
      await closeDesktop(browser)
      await waitFor(() => child.exitCode !== null, 'AppImage did not quit', 15000)
      await waitFor(() => fetch(origin + '/api/health', { signal: AbortSignal.timeout(500) }).then(() => false, () => true),
        'Bundled daemon survived desktop quit', 15000)
      record(`${label}: desktop quit stops bundled daemon`)
    } catch (error) {
      if (page) {
        report.failedPath = new URL(page.url()).pathname
        await page.screenshot({ path: path.join(reportDir, `${label}-failure.png`) }).catch(() => {})
      }
      throw error
    } finally {
      await cleanupBrowser(browser)
      await stopChild(child)
      await log.close()
    }
  }
  async function uninstall(current, label) {
    const memoryFile = path.join(current.project, '.workstep/MEMORY.md')
    const before = await fs.readFile(memoryFile)
    await fs.unlink(current.executable)
    assert.deepEqual(await fs.readFile(memoryFile), before, 'Uninstall changed project memory')
    await fs.access(path.join(current.config, 'config.json'))
    record(`${label}: removing portable application preserves configuration and project data`)
  }
  try {
    report.installerSha256 = await sha256(options.installer)
    report.previousInstallerSha256 = await sha256(options['previous-installer'])
    verifyChecksum(report.installerSha256, await fs.readFile(options.checksums, 'utf8'))
    verifyChecksum(report.previousInstallerSha256, await fs.readFile(options['previous-checksums'], 'utf8'))
    record('Original current and baseline AppImages match release checksums')
    const fresh = await fixture('fresh')
    await install(options.installer, fresh)
    await session(fresh, 'first-launch', options.version, true)
    await session(fresh, 'restart', options.version, false)
    await uninstall(fresh, 'fresh')
    const upgrade = await fixture('upgrade')
    await install(options['previous-installer'], upgrade)
    await session(upgrade, 'upgrade-baseline', options['previous-version'], true)
    await install(options.installer, upgrade)
    record('Original new AppImage replaces baseline executable without modifying user data')
    await session(upgrade, 'upgrade-target', options.version, false)
    await session(upgrade, 'upgrade-restart', options.version, false)
    await uninstall(upgrade, 'upgrade')
    report.success = true
  } catch (error) { report.error = error.stack; throw error }
  finally { await fs.writeFile(path.join(reportDir, 'report.json'), JSON.stringify(report, null, 2) + '\n') }
}
if (require.main === module) {
  const names = ['installer', 'version', 'checksums', 'previous-installer', 'previous-version', 'previous-checksums']
  const { values } = parseArgs({ options: Object.fromEntries(names.map(name => [name, { type: 'string' }])) })
  const completed = installCompletionGuard()
  runAcceptance(values).then(completed, error => { completed(); console.error(error); process.exitCode = 1 })
}
module.exports = { validateOptions, verifyChecksum, followDeepLink }
