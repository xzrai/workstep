const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { spawnSync } = require('node:child_process')
const test = require('node:test')

for (const newline of ['\n', '\r\n']) {
  test(`syncs application versions with ${newline === '\n' ? 'LF' : 'CRLF'} files`, () => {
    const temporary = path.resolve(__dirname, '../../tmp/release-tests')
    fs.mkdirSync(temporary, { recursive: true })
    const root = fs.mkdtempSync(path.join(temporary, 'version-'))
    try {
      for (const name of ['scripts', 'apps/desktop', 'apps/daemon']) fs.mkdirSync(path.join(root, name), { recursive: true })
      fs.copyFileSync(path.join(__dirname, '../sync-app-version.cjs'), path.join(root, 'scripts/sync-app-version.cjs'))
      fs.writeFileSync(path.join(root, 'apps/desktop/package.json'), JSON.stringify({ version: '1.2.3' }))
      fs.writeFileSync(path.join(root, 'apps/daemon/pyproject.toml'), `[project]${newline}version = "1.0.0"${newline}`)
      fs.writeFileSync(path.join(root, 'apps/daemon/uv.lock'), `[[package]]${newline}name = "workstep-daemon"${newline}version = "1.0.0"${newline}`)
      const result = spawnSync(process.execPath, [path.join(root, 'scripts/sync-app-version.cjs')], { encoding: 'utf8' })
      assert.equal(result.status, 0, result.stderr)
      for (const file of ['pyproject.toml', 'uv.lock']) {
        const data = fs.readFileSync(path.join(root, 'apps/daemon', file), 'utf8')
        assert.match(data, /version = "1\.2\.3"/)
        assert.equal(data.includes('\r\n'), newline === '\r\n')
      }
      for (const app of ['web', 'gateway-web', 'landing']) {
        fs.mkdirSync(path.join(root, 'apps', app), { recursive: true })
        fs.writeFileSync(path.join(root, 'apps', app, 'package.json'), '{"version":"0.1.0","private":true}\n')
      }
      for (const [app, name] of [['gateway', 'workstep-gateway'], ['webrtc-signal', 'workstep-webrtc-signal-server']]) {
        fs.mkdirSync(path.join(root, 'apps', app), { recursive: true })
        fs.writeFileSync(path.join(root, 'apps', app, 'pyproject.toml'), `[project]${newline}version = "0.1.0"${newline}`)
        fs.writeFileSync(path.join(root, 'apps', app, 'uv.lock'), `[[package]]${newline}name = "${name}"${newline}version = "0.1.0"${newline}[[package]]${newline}name = "shared-library"${newline}version = "0.1.0"${newline}`)
      }
      const all = spawnSync(process.execPath, [path.join(root, 'scripts/sync-app-version.cjs'), '--all-apps'], { encoding: 'utf8' })
      assert.equal(all.status, 0, all.stderr)
      for (const app of ['web', 'gateway-web', 'landing']) {
        assert.equal(JSON.parse(fs.readFileSync(path.join(root, 'apps', app, 'package.json'), 'utf8')).version, '1.2.3')
      }
      for (const app of ['gateway', 'webrtc-signal']) {
        const data = fs.readFileSync(path.join(root, 'apps', app, 'uv.lock'), 'utf8')
        assert.match(data, /version = "1\.2\.3"/)
        assert.match(data, /name = "shared-library"\r?\nversion = "0\.1\.0"/)
      }
    } finally { fs.rmSync(root, { recursive: true, force: true }) }
  })
}
