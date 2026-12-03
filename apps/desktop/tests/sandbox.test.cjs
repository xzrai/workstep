const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs/promises')
const os = require('node:os')
const path = require('node:path')
const { SandboxManager, validateSettings, containerArgs, windowsPath } = require('../src/sandbox.cjs')
const { LOG_MAX_BYTES } = require('../src/diagnostics.cjs')

test('packaged preload exposes the configuration picker and forwards custom imports to matching IPC channels', async () => {
  const vm = require('node:vm')
  let bridge
  const calls = []
  const electron = {
    contextBridge: { exposeInMainWorld: (_name, value) => { bridge = value.sandbox } },
    ipcRenderer: { invoke: async (...args) => { calls.push(args) } },
  }
  vm.runInNewContext(await fs.readFile(path.join(__dirname, '../src/preload.cjs'), 'utf8'), { require: () => electron, process })
  await bridge.chooseConfigDirectory()
  await bridge.importConfig({ source: '/demo/.qoder' })
  assert.deepEqual(calls, [['workstep:sandbox:chooseConfigDirectory'], ['workstep:sandbox:importConfig', { source: '/demo/.qoder' }]])
})

test('sandbox lifecycle logs rotate and diagnostic snapshots remain bounded', async t => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'ws-sandbox-log-limit-'))
  t.after(() => fs.rm(root, { recursive: true, force: true }))
  await fs.mkdir(path.join(root, 'desktop'))
  const manager = new SandboxManager({ stateDir: root })
  manager.logFile = path.join(root, 'desktop/sandbox.log')
  await fs.writeFile(manager.logFile, Buffer.alloc(LOG_MAX_BYTES + 100))
  manager.update('starting')
  await manager.logWrite
  assert.ok((await fs.stat(manager.logFile)).size < LOG_MAX_BYTES)
  assert.equal((await fs.stat(manager.logFile + '.1')).size, LOG_MAX_BYTES)
  manager.activeConfig = { root, id: 'test' }
  manager.session = { command: async () => 'x'.repeat(LOG_MAX_BYTES + 100) }
  await manager.captureLogs()
  assert.equal((await fs.stat(path.join(root, 'desktop/daemon.log'))).size, LOG_MAX_BYTES)
})

test('mounts are limited to distinct project paths and never contain sandbox storage', async () => {
  const base = await fs.mkdtemp(path.join(os.tmpdir(), 'ws-sandbox-test-'))
  try {
    await fs.mkdir(path.join(base, 'project'))
    const config = { root: path.join(base, 'sandbox'), project: path.join(base, 'project'), mounts: [] }
    assert.equal((await validateSettings(config)).root, path.join(await fs.realpath(base), 'sandbox'))
    await assert.rejects(validateSettings({ ...config, project: base }), /cannot overlap/)
    await assert.rejects(validateSettings({ ...config, mounts: [{ source: config.project, target: '/root' }] }), /project path/)
    await assert.rejects(validateSettings({ ...config, mounts: [{ source: config.project, target: '/data/projects' }] }), /project path|duplicated/)
    const link = path.join(base, 'link'); await fs.symlink(base, link)
    await assert.rejects(validateSettings({ ...config, root: path.join(link, 'project/sandbox') }), /cannot overlap/)
  } finally { await fs.rm(base, { recursive: true, force: true }) }
})

test('container publishes the authenticated desktop port without exposing container-management sockets', () => {
  const args = containerArgs({ root: '/sandbox', project: '/project', mounts: [], id: 'abc', image: 'registry/image@sha256:' + 'a'.repeat(64) }, 'linux', 43210, 'secret', {})
  assert.equal(args[args.indexOf('--log-driver') + 1], 'k8s-file')
  assert.equal(args[args.indexOf('--log-opt') + 1], 'max-size=10mb')
  assert.ok(args.some(value => value.startsWith('WORKSTEP_DEVICE_NAME=') && value.endsWith('（沙箱）')))
  assert.ok(args.includes('0.0.0.0:43210:8765'))
  assert.ok(args.some(a => a.includes('source=/sandbox/home,target=/root')))
  assert.ok(args.some(a => a.includes('source=/project,target=/data/projects')))
  assert.ok(!args.includes('--privileged'))
  assert.ok(!args.join(' ').includes('docker.sock'))
  assert.ok(args.includes('WORKSTEP_DESKTOP_TOKEN=secret'))
  assert.ok(args.includes('WORKSTEP_PROJECTS_ROOT=/data/projects'))
  assert.equal(windowsPath('C:\\Users\\A B\\project'), '/mnt/c/Users/A B/project')
})

test('failed preparation never changes active settings and can be retried', async () => {
  const base = await fs.mkdtemp(path.join(os.tmpdir(), 'ws-sandbox-test-'))
  try {
    await fs.mkdir(path.join(base, 'project'))
    const manager = new SandboxManager({ stateDir: path.join(base, 'state'), platform: 'linux', arch: 'x64', image: 'ghcr.io/test/workstep@sha256:' + 'a'.repeat(64), install: async () => { throw new Error('download failed') } })
    await assert.rejects(manager.prepare({ root: path.join(base, 'sandbox'), project: path.join(base, 'project'), mounts: [] }), /download failed/)
    assert.equal((await manager.status()).settings.enabled, false)
    assert.equal((await manager.status()).phase, 'error')
  } finally { await fs.rm(base, { recursive: true, force: true }) }
})

test('startup can disable sandbox immediately while the manager is busy', async () => {
  const base = await fs.mkdtemp(path.join(os.tmpdir(), 'ws-sandbox-switch-'))
  try {
    const manager = new SandboxManager({ stateDir: path.join(base, 'state') })
    await manager.save({ enabled: true, prepared: true, root: path.join(base, 'sandbox'), project: path.join(base, 'project'), mounts: [] })
    manager.busy = true
    await manager.disableForRestart()
    assert.equal((await manager.settings()).enabled, false)
    assert.equal(manager.busy, true)
  } finally { await fs.rm(base, { recursive: true, force: true }) }
})

test('startup queues an image switch without leaving sandbox mode for the user', async () => {
  const base = await fs.mkdtemp(path.join(os.tmpdir(), 'ws-sandbox-image-switch-'))
  try {
    const manager = new SandboxManager({ stateDir: path.join(base, 'state') })
    await manager.save({ enabled: true, prepared: true, root: path.join(base, 'sandbox'), project: path.join(base, 'project'), mounts: [] })
    manager.busy = true
    const image = 'sha256:' + 'a'.repeat(64)
    await manager.queueImageSwitch(image, 'workstep:latest')
    const settings = await manager.settings()
    assert.equal(settings.enabled, false)
    assert.equal(settings.pendingDockerImage, image)
    assert.equal(settings.pendingDockerImageTag, 'workstep:latest')
    assert.equal(manager.busy, true)
  } finally { await fs.rm(base, { recursive: true, force: true }) }
})

test('image switch cancels startup and stops the current container before it is queued', async () => {
  const base = await fs.mkdtemp(path.join(os.tmpdir(), 'ws-sandbox-switch-order-'))
  const manager = new SandboxManager({ stateDir: path.join(base, 'state') })
  const image = 'sha256:' + 'd'.repeat(64)
  const calls = []
  manager.stop = async () => calls.push('stop')
  const originalSave = manager.save.bind(manager)
  manager.save = async settings => { calls.push('save'); await originalSave(settings) }
  manager.startGeneration = 4

  try {
    await manager.save({ enabled: true, prepared: true, root: base, project: base, mounts: [] })
    calls.length = 0
    await manager.queueImageSwitch(image, 'workstep:latest')
    assert.deepEqual(calls, ['stop', 'save'])
    assert.equal(manager.startGeneration, 5)
  } finally { await fs.rm(base, { recursive: true, force: true }) }
})

test('preparation reuses an already imported Podman image for the same Docker ID', async () => {
  const base = await fs.mkdtemp(path.join(os.tmpdir(), 'ws-sandbox-reuse-image-'))
  const root = path.join(base, 'sandbox'), project = path.join(base, 'project')
  const dockerImage = 'sha256:' + 'd'.repeat(64)
  const podmanImage = 'sha256:' + 'e'.repeat(64)
  await fs.mkdir(project)
  await fs.mkdir(root)
  const canonicalRoot = await fs.realpath(root)
  const canonicalProject = await fs.realpath(project)
  const manager = new SandboxManager({ stateDir: path.join(base, 'state'), platform: 'linux', arch: 'x64' })
  const calls = []
  manager.setup = async () => ({
    command: async args => { calls.push(args); return '{}' },
    podman: async args => { calls.push(args); return '' }, machine: 'test',
  })
  manager.inspectImage = async (_command, image) => {
    calls.push(['inspect', image])
    if (image !== podmanImage) throw new Error('unexpected image')
    return podmanImage
  }
  try {
    await manager.save({ enabled: false, prepared: true, root: canonicalRoot, project: canonicalProject, mounts: [], dockerImage, image: podmanImage })
    const status = await manager.prepare({ root: canonicalRoot, project: canonicalProject, mounts: [], dockerImage })
    assert.equal(status.settings.image, podmanImage)
    assert.deepEqual(calls, [['inspect', podmanImage]])
  } finally { await fs.rm(base, { recursive: true, force: true }) }
})

test('Compose Home survives failed preparation, retry and sandbox removal', async () => {
  const base = await fs.mkdtemp(path.join(os.tmpdir(), 'ws-compose-home-'))
  try {
    const root = path.join(base, 'data'), project = path.join(base, 'projects')
    await fs.mkdir(path.join(root, 'home/.workstep'), { recursive: true }); await fs.mkdir(project)
    await fs.writeFile(path.join(root, 'home/.workstep/config.json'), 'existing')
    await fs.writeFile(path.join(root, '.DS_Store'), 'finder')
    const manager = new SandboxManager({ stateDir: path.join(base, 'state'), image: 'ghcr.io/test/workstep@sha256:' + 'a'.repeat(64), install: async () => { throw new Error('download failed') } })
    await assert.rejects(manager.prepare({ root, project, mounts: [] }), /download failed/)
    await manager.claimRoot(await validateSettings({ root, project, mounts: [] }))
    assert.equal(JSON.parse(await fs.readFile(path.join(root, 'desktop/owner.json'), 'utf8')).preserveHome, true)
    await manager.remove()
    assert.equal(await fs.readFile(path.join(root, 'home/.workstep/config.json'), 'utf8'), 'existing')
    assert.equal(await fs.readFile(path.join(root, '.DS_Store'), 'utf8'), 'finder')
    await assert.rejects(fs.stat(path.join(root, 'podman'))); await assert.rejects(fs.stat(path.join(root, 'desktop')))
    assert.ok((await fs.stat(project)).isDirectory())
  } finally { await fs.rm(base, { recursive: true, force: true }) }
})

test('adoption refuses unrelated contents and external Home links', async () => {
  const base = await fs.mkdtemp(path.join(os.tmpdir(), 'ws-compose-reject-'))
  try {
    const root = path.join(base, 'data'), project = path.join(base, 'projects')
    await fs.mkdir(root); await fs.mkdir(project)
    const config = await validateSettings({ root, project, mounts: [] })
    const manager = new SandboxManager({ stateDir: path.join(base, 'state') })
    await fs.writeFile(path.join(root, 'important'), 'keep')
    await assert.rejects(manager.claimRoot(config), /empty directory|home/)
    assert.equal(await fs.readFile(path.join(root, 'important'), 'utf8'), 'keep')
    await fs.rm(path.join(root, 'important')); await fs.symlink(project, path.join(root, 'home'))
    await assert.rejects(manager.claimRoot(config), /Home|home|external location/)
    await assert.rejects(fs.stat(path.join(root, 'desktop')))
  } finally { await fs.rm(base, { recursive: true, force: true }) }
})

for (const running of [false, true]) test(`Codex import only replaces allowed config and keeps sandbox sessions (running=${running})`, async () => {
  const base = await fs.mkdtemp(path.join(os.tmpdir(), 'ws-sandbox-test-'))
  try {
    const root = path.join(await fs.realpath(base), 'sandbox'), host = path.join(base, 'host')
    await fs.mkdir(path.join(root, 'home/.codex'), { recursive: true }); await fs.mkdir(path.join(host, '.codex'), { recursive: true })
    await fs.writeFile(path.join(root, 'home/.codex/auth.json'), 'old')
    await fs.writeFile(path.join(host, '.codex/auth.json'), 'new')
    await fs.writeFile(path.join(host, '.codex/config.toml'), 'approval_policy = "on-request"')
    await fs.mkdir(path.join(host, '.codex/rules'))
    await fs.writeFile(path.join(host, '.codex/rules/default.rules'), 'rules')
    await fs.mkdir(path.join(host, '.codex/skills/example'), { recursive: true })
    await fs.writeFile(path.join(host, '.codex/skills/example/SKILL.md'), 'skill')
    await fs.writeFile(path.join(base, 'outside'), 'private'); await fs.symlink(path.join(base, 'outside'), path.join(host, '.codex/skills/escape'))
    for (const directory of ['sessions', 'archived_sessions', 'plugins']) {
      await fs.mkdir(path.join(host, '.codex', directory))
      await fs.writeFile(path.join(host, '.codex', directory, 'host-data'), 'private')
    }
    for (const file of ['history.jsonl', 'session_index.jsonl', 'state_5.sqlite', 'state_5.sqlite-wal']) {
      await fs.writeFile(path.join(host, '.codex', file), 'private')
    }
    await fs.mkdir(path.join(root, 'home/.codex/sessions'))
    await fs.writeFile(path.join(root, 'home/.codex/sessions/sandbox-data'), 'keep')
    const manager = new SandboxManager({ stateDir: path.join(base, 'state'), hostHome: host })
    await manager.save({ enabled: running, root, project: path.join(base, 'project'), mounts: [], id: 'test' })
    manager.running = running
    await fs.mkdir(path.join(root, 'desktop'), { recursive: true })
    await fs.writeFile(path.join(root, 'desktop/owner.json'), JSON.stringify({ id: 'test' }))
    await manager.importConfig('codex')
    assert.equal((await manager.status()).configSyncVersion, 1)
    assert.equal(await fs.readFile(path.join(root, 'home/.codex/auth.json'), 'utf8'), 'new')
    assert.equal(await fs.readFile(path.join(root, 'home/.codex/config.toml'), 'utf8'), 'approval_policy = "on-request"')
    assert.equal(await fs.readFile(path.join(root, 'home/.codex/rules/default.rules'), 'utf8'), 'rules')
    assert.equal(await fs.readFile(path.join(root, 'home/.codex/skills/example/SKILL.md'), 'utf8'), 'skill')
    assert.equal(await fs.readFile(path.join(root, 'home/.codex/sessions/sandbox-data'), 'utf8'), 'keep')
    for (const file of ['sessions/host-data', 'archived_sessions', 'plugins', 'history.jsonl', 'session_index.jsonl', 'state_5.sqlite', 'state_5.sqlite-wal', 'skills/escape']) {
      await assert.rejects(fs.lstat(path.join(root, 'home/.codex', file)), { code: 'ENOENT' })
    }
    const backups = await fs.readdir(path.join(root, 'desktop/backups'))
    assert.equal(await fs.readFile(path.join(root, 'desktop/backups', backups[0], '.codex/auth.json'), 'utf8'), 'old')
    await assert.rejects(fs.lstat(path.join(root, 'desktop/backups', backups[0], '.codex/sessions')), { code: 'ENOENT' })
    assert.equal(manager.running, running)
    assert.equal((await manager.settings()).enabled, running)
  } finally { await fs.rm(base, { recursive: true, force: true }) }
})

test('Claude import excludes host projects and history and preserves existing sandbox state', async t => {
  const base = await fs.mkdtemp(path.join(os.tmpdir(), 'ws-claude-config-'))
  t.after(() => fs.rm(base, { recursive: true, force: true }))
  const root = path.join(await fs.realpath(base), 'sandbox'), host = path.join(base, 'host')
  const manager = new SandboxManager({ stateDir: path.join(base, 'state'), hostHome: host })
  await manager.save({ root, project: path.join(base, 'project'), mounts: [], id: 'test' })
  await manager.claimRoot(await manager.settings())
  await fs.mkdir(path.join(host, '.claude/skills/example'), { recursive: true })
  for (const [file, value] of Object.entries({ 'settings.json': '{"permissions":{}}', 'settings.local.json': '{"permissions":{"allow":[]}}', '.credentials.json': '{"token":"demo"}', 'skills/example/SKILL.md': 'skill', 'history.jsonl': 'private' })) {
    await fs.writeFile(path.join(host, '.claude', file), value)
  }
  await fs.mkdir(path.join(host, '.claude/projects'))
  await fs.writeFile(path.join(host, '.claude.json'), JSON.stringify({ oauthAccount: { accountUuid: 'demo' }, primaryApiKey: 'demo', numStartups: 42, projects: { '/host': { history: ['private'] } } }))
  await fs.writeFile(path.join(root, 'home/.claude.json'), JSON.stringify({ numStartups: 7, projects: { '/sandbox': { history: ['keep'] } } }))
  await manager.importConfig('claude')
  assert.deepEqual(JSON.parse(await fs.readFile(path.join(root, 'home/.claude.json'), 'utf8')), {
    oauthAccount: { accountUuid: 'demo' }, primaryApiKey: 'demo', numStartups: 7, projects: { '/sandbox': { history: ['keep'] } },
  })
  assert.deepEqual((await fs.readdir(path.join(root, 'home/.claude'))).sort(), ['.credentials.json', 'settings.json', 'settings.local.json', 'skills'])
  assert.equal(await fs.readFile(path.join(root, 'home/.claude/skills/example/SKILL.md'), 'utf8'), 'skill')
  await fs.writeFile(path.join(host, '.claude/.credentials.json'), '{"token":"updated"}')
  await fs.writeFile(path.join(host, '.claude.json'), 'invalid-demo-secret')
  await assert.rejects(manager.importConfig('claude'), { message: 'Invalid Claude account configuration' })
  assert.equal(await fs.readFile(path.join(root, 'home/.claude/.credentials.json'), 'utf8'), '{"token":"demo"}')
})

test('engine import refuses symlinked source and target engine directories', async t => {
  const base = await fs.mkdtemp(path.join(os.tmpdir(), 'ws-config-symlink-'))
  t.after(() => fs.rm(base, { recursive: true, force: true }))
  const root = path.join(await fs.realpath(base), 'sandbox'), host = path.join(base, 'host')
  const outside = path.join(base, 'outside')
  await fs.mkdir(host); await fs.mkdir(outside)
  await fs.writeFile(path.join(outside, 'auth.json'), 'outside')
  const manager = new SandboxManager({ stateDir: path.join(base, 'state'), hostHome: host })
  await manager.save({ root, project: path.join(base, 'project'), mounts: [], id: 'test' })
  await manager.claimRoot(await manager.settings())
  await fs.symlink(outside, path.join(host, '.codex'), 'dir')
  await assert.rejects(manager.importConfig('codex'), /symbolic link/)
  await fs.unlink(path.join(host, '.codex'))
  await fs.mkdir(path.join(host, '.codex'))
  await fs.writeFile(path.join(host, '.codex/auth.json'), 'new')
  await fs.symlink(outside, path.join(root, 'home/.codex'), 'dir')
  await assert.rejects(manager.importConfig('codex'), /symbolic link/)
  assert.equal(await fs.readFile(path.join(outside, 'auth.json'), 'utf8'), 'outside')
})

test('custom configuration directory imports preserve its name, back up targets, and reject unsafe sources', async t => {
  const base = await fs.mkdtemp(path.join(os.tmpdir(), 'ws-custom-config-'))
  t.after(() => fs.rm(base, { recursive: true, force: true }))
  const root = path.join(await fs.realpath(base), 'sandbox'), host = path.join(base, 'host')
  const source = path.join(host, '.qoder')
  await fs.mkdir(source, { recursive: true })
  await fs.writeFile(path.join(source, 'config.json'), 'new')
  const manager = new SandboxManager({ stateDir: path.join(base, 'state'), hostHome: host })
  await manager.save({ enabled: true, root, project: path.join(base, 'project'), mounts: [], id: 'test' })
  await manager.claimRoot(await manager.settings())
  await fs.mkdir(path.join(root, 'home/.qoder'))
  await fs.writeFile(path.join(root, 'home/.qoder/config.json'), 'old')
  manager.running = true
  await manager.importConfig({ source })
  assert.equal(await fs.readFile(path.join(root, 'home/.qoder/config.json'), 'utf8'), 'new')
  const backups = await fs.readdir(path.join(root, 'desktop/backups'))
  assert.equal(await fs.readFile(path.join(root, 'desktop/backups', backups[0], '.qoder/config.json'), 'utf8'), 'old')
  assert.equal(manager.running, true)
  await assert.rejects(manager.importConfig({ source: host }), /Home/)
  await assert.rejects(manager.importConfig({ source: root }), /cannot overlap with the sandbox directory/)
  await assert.rejects(manager.importConfig({ source: path.join(root, 'home/.qoder') }), /cannot overlap with the sandbox directory/)
  await fs.mkdir(path.join(host, '.workstep'))
  await assert.rejects(manager.importConfig({ source: path.join(host, '.workstep') }), /WorkStep/)
  await fs.mkdir(path.join(host, '.codex'))
  await assert.rejects(manager.importConfig({ source: path.join(host, '.codex') }), /engine configuration import/)
  await fs.symlink(source, path.join(host, '.linked'))
  await assert.rejects(manager.importConfig({ source: path.join(host, '.linked') }), /cannot be a symbolic link/)
  await assert.rejects(manager.importConfig({ source: path.join(source, 'config.json') }), /must be a directory/)
  await assert.rejects(manager.importConfig({ source: '../relative' }), /absolute path/)
})

test('runtime downloads are checked before committing archives', async () => {
  const { download, validateArchiveEntries } = require('../src/sandbox-runtime.cjs')
  const { createHash } = require('node:crypto')
  const base = await fs.mkdtemp(path.join(os.tmpdir(), 'ws-download-'))
  try {
    const destination = path.join(base, 'runtime.tar')
    const data = Buffer.from('known runtime archive')
    const asset = { url: 'https://example.test/runtime', sha256: createHash('sha256').update(data).digest('hex') }
    let progress
    await download(asset, destination, value => { progress = value }, async () => new Response(data))
    assert.equal(await fs.readFile(destination, 'utf8'), String(data))
    assert.equal(progress.received, data.length)
    await assert.rejects(download({ ...asset, sha256: '0'.repeat(64) }, destination, null, async () => new Response(data)), /Resource download verification failed/)
    assert.equal(await fs.readFile(destination, 'utf8'), String(data))
    assert.deepEqual(await fs.readdir(base), ['runtime.tar'])
    assert.throws(() => validateArchiveEntries('bin/podman\n../escape'), { message: 'Runtime archive contains out-of-bounds path' })
    assert.throws(() => validateArchiveEntries('C:\\escape'), { message: 'Runtime archive contains out-of-bounds path' })
  } finally { await fs.rm(base, { recursive: true, force: true }) }
})

test('privileged IPC refuses foreign frames, active work, and unchosen host paths', async () => {
  const { registerSandboxIpc } = require('../src/sandbox-ipc.cjs')
  const handlers = new Map(), webContents = {}, window = { webContents }
  let active = false
  const manager = { settings: async () => ({ root: '', project: '', mounts: [] }), status: async () => ({ phase: 'idle', settings: { root: '', project: '', mounts: [] } }), prepare: async () => 'prepared' }
  registerSandboxIpc({ ipcMain: { removeHandler() {}, handle: (name, handler) => handlers.set(name, handler) },
    dialog: { showOpenDialog: async () => ({ canceled: false, filePaths: ['/chosen'] }) }, shell: {}, manager,
    window: () => window, rootUrl: () => 'http://127.0.0.1:12345', hasActiveWork: async () => active, restart() {} })
  const event = { sender: webContents, senderFrame: { url: 'http://127.0.0.1:12345/' } }
  await assert.rejects(handlers.get('workstep:sandbox:status')({ ...event, senderFrame: { url: 'https://evil.test' } }), /Invalid sandbox operation source/)
  await assert.rejects(handlers.get('workstep:sandbox:prepare')(event, { root: '/unapproved', project: '/chosen' }), /Please authorize .* via the directory selection button/)
  await handlers.get('workstep:sandbox:chooseDirectory')(event)
  assert.equal(await handlers.get('workstep:sandbox:prepare')(event, { root: '/chosen', project: '/chosen' }), 'prepared')
  active = true
  await assert.rejects(handlers.get('workstep:sandbox:prepare')(event, { root: '/chosen', project: '/chosen' }), /A task or session is currently running/)
})

test('running sandbox imports require a trusted idle client and reject busy or unknown work state', async () => {
  const { registerSandboxIpc } = require('../src/sandbox-ipc.cjs')
  const handlers = new Map(), webContents = {}, window = { webContents }
  let active = false, checkFails = false, imports = 0
  const manager = { running: true, busy: false, importConfig: async kind => { imports++; return kind } }
  registerSandboxIpc({ ipcMain: { removeHandler() {}, handle: (name, handler) => handlers.set(name, handler) },
    manager, window: () => window, rootUrl: () => 'http://127.0.0.1:12345',
    hasActiveWork: async () => { if (checkFails) throw new Error('状态读取失败'); return active } })
  const event = { sender: webContents, senderFrame: { url: 'http://127.0.0.1:12345/' } }
  const importConfig = (input = event) => handlers.get('workstep:sandbox:importConfig')(input, 'codex')
  await assert.rejects(importConfig({ ...event, senderFrame: { url: 'https://evil.test' } }), /Invalid sandbox operation source/)
  active = true
  await assert.rejects(importConfig(), /A task or session is currently running/)
  active = false; checkFails = true
  await assert.rejects(importConfig(), /状态读取失败/)
  checkFails = false; manager.busy = true
  await assert.rejects(importConfig(), /A task or session is currently running/)
  assert.equal(imports, 0)
  manager.busy = false
  assert.equal(await importConfig(), 'codex')
  assert.equal(imports, 1)
  assert.equal(manager.running, true)
})

test('custom configuration IPC requires its own native directory grant and supports hidden directories and cancellation', async () => {
  const { registerSandboxIpc } = require('../src/sandbox-ipc.cjs')
  let canceled = true, imports = 0
  const manager = { running: true, busy: false, importConfig: async input => { imports++; return input } }
  const handlers = registerSandboxIpc({ ipcMain: { removeHandler() {}, handle() {} }, manager,
    window: () => null, rootUrl: () => '', hasActiveWork: async () => false,
    dialog: { showOpenDialog: async (_window, options) => {
      assert.ok(options.properties.includes('showHiddenFiles'))
      return { canceled, filePaths: canceled ? [] : ['/home/demo/.qoder'] }
    } } })
  await assert.rejects(handlers.importConfig({ source: '/home/demo/.qoder' }), /Please authorize .* via the directory selection button/)
  assert.equal(await handlers.chooseConfigDirectory(), null)
  await assert.rejects(handlers.importConfig({ source: '/home/demo/.qoder' }), /Please authorize .* via the directory selection button/)
  canceled = false
  assert.deepEqual(await handlers.chooseConfigDirectory(), { source: '/home/demo/.qoder', name: '.qoder' })
  await assert.rejects(handlers.importConfig({ source: '/home/demo/.ssh' }), /Please authorize .* via the directory selection button/)
  assert.deepEqual(await handlers.importConfig({ source: '/home/demo/.qoder' }), { source: '/home/demo/.qoder' })
  assert.equal(imports, 1)
})

test('running sandbox can queue a scanned Docker image and restart without querying active work', async () => {
  const { registerSandboxIpc } = require('../src/sandbox-ipc.cjs')
  const image = 'sha256:' + 'c'.repeat(64)
  const calls = []
  const manager = {
    busy: false, running: true,
    dockerImages: async () => ({ images: [{ id: image, tags: ['workstep:latest'], size: 1 }], error: null }),
    queueImageSwitch: async (value, tag) => calls.push(['queue', value, tag]),
  }
  const handlers = registerSandboxIpc({ ipcMain: { removeHandler() {}, handle() {} }, manager,
    window: () => null, rootUrl: () => '', hasActiveWork: async () => assert.fail('image switching must skip the active work check'),
    restart: async () => calls.push(['restart']) })

  await handlers.switchImage(image)

  assert.deepEqual(calls, [['queue', image, 'workstep:latest'], ['restart']])
})

test('preparation, restart, container health and cleanup preserve project and HOME data', async () => {
  const base = await fs.mkdtemp(path.join(os.tmpdir(), 'ws-lifecycle-'))
  const originalFetch = globalThis.fetch
  try {
    await fs.mkdir(path.join(base, 'project'))
    await fs.writeFile(path.join(base, 'project/source.txt'), 'keep project')
    const calls = []; let running = false, exists = false
    const manager = new SandboxManager({ stateDir: path.join(base, 'state'), platform: 'linux', arch: 'x64', image: 'ghcr.io/test/workstep@sha256:' + 'a'.repeat(64),
      install: async () => ({ executable: '/managed/podman', helpers: [] }), execute: async (_file, args) => {
        calls.push(args)
        if (args.includes('image') && args.includes('inspect')) return releaseImageInspection()
        if (args.includes('ps')) return exists ? '[{"Id":"owned"}]' : '[]'
        if (args.includes('run')) { running = true; exists = true }
        if (args.includes('stop')) running = false
        if (args.includes('rm')) exists = false
        if (args.includes('port')) return '0.0.0.0:45678'
        return '{}'
      } })
    const status = await manager.prepare({ root: path.join(base, 'sandbox'), project: path.join(base, 'project'), mounts: [] })
    assert.equal(status.settings.enabled, false)
    assert.equal(status.settings.prepared, true)
    await fs.writeFile(path.join(status.settings.root, 'home/engine-data'), 'preserved')
    await manager.setEnabled(true)
    globalThis.fetch = async () => Response.json({ status: 'ok' })
    assert.equal(await manager.start(0, 'token'), 'http://127.0.0.1:45678')
    assert.deepEqual({ health: (await manager.status()).health, hostPort: (await manager.status()).hostPort }, { health: 'healthy', hostPort: 45678 })
    assert.equal(running, true)
    await manager.stop()
    assert.equal((await manager.status()).health, 'stopped')
    assert.equal(running, false)
    await manager.start(0, 'new-token')
    assert.equal(await fs.readFile(path.join(status.settings.root, 'home/engine-data'), 'utf8'), 'preserved')
    await manager.stop()
    await manager.setEnabled(false)
    await manager.remove()
    assert.equal(await fs.readFile(path.join(base, 'project/source.txt'), 'utf8'), 'keep project')
    await assert.rejects(fs.stat(status.settings.root))
    assert.ok(calls.some(args => args.includes('pull')))
    assert.ok(calls.some(args => args.includes('rm') && args.includes('owned')))
  } finally { globalThis.fetch = originalFetch; await fs.rm(base, { recursive: true, force: true }) }
})

test('Windows cold bootstrap can finish after 90 seconds but startup remains bounded', async () => {
  const originalFetch = globalThis.fetch, originalNow = Date.now
  try {
    // Only health polling is exercised; no VM, server, or filesystem is used.
    const manager = new SandboxManager({ stateDir: '/unused', report: () => {} })
    for (const [platform, advance, shouldPass] of [['win32', 100000, true], ['win32', 300001, false], ['linux', 100000, false]]) {
      manager.platform = platform
      let now = 0, requests = 0
      Date.now = () => now
      globalThis.fetch = async () => {
        if (++requests === 1) { now += advance; throw new Error('runtime seed still extracting') }
        return Response.json({ status: 'ok' })
      }
      if (shouldPass) {
        await manager.waitForHealth('http://127.0.0.1:45678', 'token', manager.startGeneration)
        assert.equal(requests, 2)
      } else {
        await assert.rejects(manager.waitForHealth('http://127.0.0.1:45678', 'token', manager.startGeneration), /Sandbox backend health check timed out/)
        assert.equal(requests, 1)
        assert.equal(manager.running, false)
      }
    }
  } finally {
    globalThis.fetch = originalFetch; Date.now = originalNow
  }
})

test('failed image preparation stops only the dedicated VM and remains removable', async () => {
  const base = await fs.mkdtemp(path.join(os.tmpdir(), 'ws-vm-test-'))
  try {
    await fs.mkdir(path.join(base, 'project'))
    let exists = false, running = false
    const calls = []
    const manager = new SandboxManager({ stateDir: path.join(base, 'state'), platform: 'darwin', arch: 'arm64', image: 'ghcr.io/test/workstep@sha256:' + 'a'.repeat(64),
      install: async () => ({ executable: '/managed/podman', helpers: [] }), execute: async (_file, args) => {
        calls.push(args)
        if (args[0] === 'machine' && ['init', 'start'].includes(args[1])) {
          assert.ok(!args.includes('--update-connection=false'), 'Podman 5.6.2 has no update-connection flag')
          assert.ok(!args.includes('--provider=applehv'), 'Podman 5.6.2 selects provider via configuration')
        }
        if (args[0] === 'machine' && args[1] === 'init') exists = true
        if (args[0] === 'machine' && args[1] === 'start') running = true
        if (args[0] === 'machine' && args[1] === 'stop') running = false
        if (args[0] === 'machine' && args[1] === 'list') {
          const settings = (await manager.status()).settings
          return JSON.stringify([{ Name: 'user-existing-machine', Running: true }, ...(exists ? [{ Name: `workstep-${settings.id}`, Running: running }] : [])])
        }
        if (args.includes('pull')) throw new Error('image unavailable')
        if (args.includes('df')) return `Size\n${63 * 2 ** 30}`
        return '{}'
      } })
    await assert.rejects(manager.prepare({ root: path.join(base, 'sandbox'), project: path.join(base, 'project'), mounts: [] }), /image unavailable/)
    assert.equal(running, false)
    assert.equal((await manager.status()).settings.enabled, false)
    assert.ok((await manager.status()).settings.root)
    assert.ok(calls.some(args => args.includes('init')))
    const init = calls.find(args => args[0] === 'machine' && args[1] === 'init')
    assert.ok(init.some(arg => arg.endsWith(':/var/mnt/workstep-projects')))
    assert.ok(init.some(arg => arg.endsWith(':/var/mnt/workstep-home')))
    assert.ok(!calls.some(args => args.includes('user-existing-machine')))
  } finally { await fs.rm(base, { recursive: true, force: true }) }
})


test('release manifest refuses floating image tags', () => {
  const { validateImage } = require('../scripts/write-sandbox-release.cjs')
  assert.throws(() => validateImage('ghcr.io/xzregg/workstep:latest'), /immutable/)
  assert.throws(() => validateImage('file:///tmp/image'), /immutable/)
  assert.equal(validateImage('ghcr.io/xzregg/workstep@sha256:' + 'a'.repeat(64)), 'ghcr.io/xzregg/workstep@sha256:' + 'a'.repeat(64))
})

test('desktop packaging rejects a missing sandbox release image', () => {
  const { validateRelease } = require('../scripts/validate-sandbox-release.cjs')
  assert.throws(() => validateRelease({ image: null }), /Missing sandbox image release manifest/)
  assert.doesNotThrow(() => validateRelease({ image: null, localDocker: true }))
  assert.throws(() => validateRelease({ image: 'ghcr.io/xzregg/workstep:latest' }), /immutable/)
  assert.doesNotThrow(() => validateRelease({ image: 'ghcr.io/xzregg/workstep@sha256:' + 'a'.repeat(64) }))
})

test('container diagnostic logs redact the desktop token', async () => {
  const base = await fs.mkdtemp(path.join(os.tmpdir(), 'ws-log-test-'))
  try {
    await fs.mkdir(path.join(base, 'desktop'))
    const manager = new SandboxManager({ stateDir: path.join(base, 'state') })
    manager.activeConfig = { root: base, id: 'owned' }
    manager.redactions = ['runtime-secret']
    manager.session = { command: async args => { assert.ok(args.includes('workstep-owned')); return 'startup runtime-secret failed' } }
    await manager.captureLogs()
    const logs = await fs.readFile(path.join(base, 'desktop/daemon.log'), 'utf8')
    assert.ok(!logs.includes('runtime-secret'))
    assert.match(logs, /\[redacted\]/)
    const diagnostic = await manager.readLogs()
    assert.match(diagnostic, /容器日志/)
    assert.match(diagnostic, /startup \[redacted\] failed/)
  } finally { await fs.rm(base, { recursive: true, force: true }) }
})

test('managed gateway uses guest paths on virtualized platforms', () => {
  const managed = { WORKSTEP_MANAGED_BUNDLE_DIR: '/usr/local/share/workstep-managed' }
  for (const [platform, root, source] of [
    ['darwin', '/sandbox', '/var/mnt/workstep-managed'],
    ['win32', 'C:\\sandbox', '/mnt/c/sandbox/desktop/managed-gateway'],
    ['linux', '/sandbox', '/sandbox/desktop/managed-gateway'],
  ]) {
    const args = containerArgs({ root, project: root, mounts: [], id: 'test', image: 'test' }, platform, 0, 'token', managed)
    assert.ok(args.includes(`type=bind,source=${source},target=/usr/local/share/workstep-managed,readonly`))
  }
})


function releaseImageInspection(architecture = 'amd64') {
  return JSON.stringify([{ Os: 'linux', Architecture: architecture, Id: 'a'.repeat(64),
    Config: { Entrypoint: ['/usr/local/bin/workstep-entrypoint'] } }])
}

test('release image acquisition reuses validated layers and rejects an incompatible pull', async () => {
  const manager = new SandboxManager({ stateDir: os.tmpdir(), platform: 'linux', arch: 'x64' })
  const calls = []
  const command = async args => {
    calls.push(args[0])
    return releaseImageInspection(args.at(-1) === 'incompatible' ? 'arm64' : 'amd64')
  }
  assert.equal(await manager.acquireReleaseImage(command, 'cached', true), 'sha256:' + 'a'.repeat(64))
  assert.deepEqual(calls, ['image'])
  await assert.rejects(manager.acquireReleaseImage(command, 'incompatible'), /Image architecture mismatch/)
  assert.deepEqual(calls, ['image', 'pull', 'image'])
})

for (const conflict of [false, true]) {
  test(`sandbox prefers fixed port and retries only a bind conflict: ${conflict}`, async () => {
    const base = await fs.mkdtemp(path.join(os.tmpdir(), 'ws-port-'))
    const originalFetch = globalThis.fetch
    const calls = []
    try {
      await fs.mkdir(path.join(base, 'project'))
      const manager = new SandboxManager({ stateDir: path.join(base, 'state'), platform: 'linux', arch: 'x64', image: 'ghcr.io/test/workstep@sha256:' + 'a'.repeat(64),
        install: async () => ({ executable: '/managed/podman', helpers: [] }), execute: async (_file, args) => {
          calls.push(args)
          if (args.includes('image') && args.includes('inspect')) return releaseImageInspection()
          if (args.includes('ps')) return '[]'
          if (args.includes('run') && conflict && args.includes('0.0.0.0:8766:8765')) throw new Error('bind: address already in use')
          if (args.includes('port')) return conflict ? '[::]:45678' : '0.0.0.0:8766'
          return '{}'
        } })
      await manager.prepare({ root: path.join(base, 'sandbox'), project: path.join(base, 'project'), mounts: [] })
      await manager.setEnabled(true)
      globalThis.fetch = async () => Response.json({ status: 'ok' })
      assert.equal(await manager.start(8766, 'token'), conflict ? 'http://127.0.0.1:45678' : 'http://127.0.0.1:8766')
      const runs = calls.filter(args => args.includes('run'))
      assert.equal(runs.length, conflict ? 2 : 1)
      assert.ok(runs[0].includes('0.0.0.0:8766:8765'))
      if (conflict) assert.ok(runs[1].includes('0.0.0.0::8765'))
      await manager.stop()
    } finally { globalThis.fetch = originalFetch; await fs.rm(base, { recursive: true, force: true }) }
  })
}

test('staging software and images does not require host work to stop but protects a running sandbox', async () => {
  const { registerSandboxIpc } = require('../src/sandbox-ipc.cjs')
  const manager = { status: async () => ({ settings: { root: '/chosen', mounts: [] } }), prepareRuntime: async () => 'runtime', prepareImage: async () => 'image' }
  let checks = 0
  const handlers = registerSandboxIpc({ ipcMain: { removeHandler() {}, handle() {} }, manager, window: () => null, rootUrl: () => '', hasActiveWork: async () => { checks++; return true } })
  assert.equal(await handlers.prepareRuntime({ root: '/chosen' }), 'runtime')
  assert.equal(await handlers.prepareImage({ root: '/chosen' }), 'image')
  assert.equal(checks, 0)
  await assert.rejects(handlers.prepareImage({ root: '/other' }), /Please authorize .* via the directory selection button/)
  manager.busy = true
  await assert.rejects(handlers.prepareImage({ root: '/chosen' }), /Sandbox operation in progress/)
  manager.busy = false
  manager.running = true
  await assert.rejects(handlers.prepareImage({ root: '/chosen' }), /Please close the sandbox and restart/)
})


test('sandbox diagnostics retain gateway failures before a busy request tail', async t => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'ws-gateway-log-'))
  t.after(() => fs.rm(root, { recursive: true, force: true }))
  await fs.mkdir(path.join(root, 'desktop'))
  const manager = new SandboxManager({ stateDir: root })
  manager.activeConfig = { root, id: 'test' }
  const auth = 'WARNING GATEWAY_AUTH failed {"reason":"callback_origin_mismatch"}'
  manager.session = { command: async args => {
    assert.ok(args.includes('--tail=5000'))
    assert.ok(args.includes('--timestamps'))
    return auth + '\n' + ('GET routine-request '.repeat(40) + '\n').repeat(1000)
  } }
  const report = await manager.readLogs()
  assert.ok(report.includes(auth))
  assert.ok(report.length < 400000)
})
