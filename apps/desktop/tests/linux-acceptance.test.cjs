const test = require('node:test')
const assert = require('node:assert/strict')
const { createHash } = require('node:crypto')
const { validateOptions, verifyChecksum, followDeepLink } = require('../../../scripts/linux-desktop-acceptance.cjs')

const options = { installer: 'WorkStep-linux-x64.AppImage', version: 'v1.0.28', checksums: 'SHA256SUMS.txt',
  'previous-installer': 'previous/WorkStep-linux-x64.AppImage', 'previous-version': 'v1.0.27',
  'previous-checksums': 'previous/SHA256SUMS.txt' }
const runner = { GITHUB_ACTIONS: 'true', RUNNER_TEMP: '/tmp/acceptance' }

test('Linux acceptance requires a disposable native x64 runner and both original packages', () => {
  assert.equal(validateOptions(options, 'linux', 'x64', runner).version, '1.0.28')
  assert.throws(() => validateOptions(options, 'darwin', 'x64', runner), /disposable/)
  assert.throws(() => validateOptions(options, 'linux', 'arm64', runner), /native x64/)
  assert.throws(() => validateOptions(options, 'linux', 'x64', {}), /disposable/)
  assert.throws(() => validateOptions({ ...options, version: 'latest' }, 'linux', 'x64', runner), /version/)
  assert.throws(() => validateOptions({ ...options, installer: 'package.zip' }, 'linux', 'x64', runner), /AppImage/)
  assert.throws(() => validateOptions({ ...options, checksums: '' }, 'linux', 'x64', runner), /checksum/)
  assert.throws(() => validateOptions({ ...options, 'previous-installer': '' }, 'linux', 'x64', runner), /baseline/)
})

test('Linux installer must match one exact checksum entry', () => {
  const digest = createHash('sha256').update('original AppImage').digest('hex')
  const entry = `${digest}  WorkStep-linux-x64.AppImage\r\n`
  verifyChecksum(digest, entry)
  assert.throws(() => verifyChecksum('0'.repeat(64), entry), /mismatch/)
  assert.throws(() => verifyChecksum(digest, entry + entry), /one Linux/)
  assert.throws(() => verifyChecksum(digest, entry.replace('.AppImage', '.AppImage.backup')), /one Linux/)
  assert.throws(() => verifyChecksum(digest, entry.replace('linux-x64', 'windows-x64')), /one Linux/)
})

test('deep-link navigation is observed before the AppImage wrapper exits and the SPA redirects', async () => {
  let observe
  const page = { waitForURL: () => new Promise(resolve => { observe = resolve }) }
  let redirected = false
  await followDeepLink(page, 'http://127.0.0.1:8766', async () => {
    assert.equal(typeof observe, 'function', 'Navigation listener must precede the second instance')
    observe()
    redirected = true
    await new Promise(resolve => setTimeout(resolve, 5))
  })
  assert.equal(redirected, true)
})
