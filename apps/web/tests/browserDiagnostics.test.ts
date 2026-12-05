import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { createBrowserDiagnostics, installBrowserDiagnostics, buildBrowserFeedback } from '../src/utils/browserDiagnostics'

test('browser diagnostics retain bounded redacted records and allowlisted request metadata only', () => {
  const diagnostics = createBrowserDiagnostics(() => ({ identities: ['私人项目', 'Alice'] }))
  diagnostics.recordError(new Error('私人项目 user_name=Alice password="secret with spaces"'))
  diagnostics.recordRequestFailure('/projects/private-id/tasks/abc?token=private-token', 'POST', 500)
  const snapshot = JSON.stringify(diagnostics.snapshot())
  for (const secret of ['私人项目', 'Alice', 'secret with spaces', 'private-id', 'abc', 'private-token']) assert.ok(!snapshot.includes(secret), secret)
  assert.match(snapshot, /POST \/projects\/:id\/tasks\/:id HTTP 500/)
  diagnostics.recordError({ payload: 'private chat', toString() { throw Error('do not inspect bodies') } })
  for (let index = 0; index < 200; index++) diagnostics.recordError(new Error(`failure ${index} ${'错'.repeat(5000)}`))
  assert.ok(diagnostics.snapshot().length <= 100)
  assert.ok(new TextEncoder().encode(JSON.stringify(diagnostics.snapshot())).length < 256 * 1024)
})

test('error listeners install once and dispose; unknown rejection objects are not serialized', async () => {
  const { window } = installDomEnvironment()
  const diagnostics = createBrowserDiagnostics()
  const dispose = installBrowserDiagnostics(window as unknown as Window, diagnostics)
  installBrowserDiagnostics(window as unknown as Window, diagnostics)
  const event = new window.ErrorEvent('error', { error: new Error('token=hidden') })
  window.dispatchEvent(event)
  assert.equal(diagnostics.snapshot().length, 1)
  assert.ok(!JSON.stringify(diagnostics.snapshot()).includes('hidden'))
  window.dispatchEvent(new window.Event('unhandledrejection'))
  assert.ok(!JSON.stringify(diagnostics.snapshot()).includes('undefined'))
  dispose()
  const count = diagnostics.snapshot().length
  window.dispatchEvent(new window.ErrorEvent('error', { message: 'after disposal' }))
  assert.equal(diagnostics.snapshot().length, count)
  await window.happyDOM.close()
})

test('browser report contains version and uptime but no origin, search parameters or raw user agent', async () => {
  const { window } = installDomEnvironment()
  window.location.href = 'http://10.0.0.1/chat?project=private-project&token=private-token'
  const report = buildBrowserFeedback({ window: window as unknown as Window, diagnostics: createBrowserDiagnostics(), version: '1.0.17' })
  for (const value of ['1.0.17', '页面运行时长', '后台文件日志', '不可用']) assert.ok(report.includes(value), value)
  for (const value of ['10.0.0.1', 'private-project', 'private-token']) assert.ok(!report.includes(value), value)
  await window.happyDOM.close()
})

test('copied browser feedback summarizes the latest five distinct errors instead of its full buffer', async () => {
  const { window } = installDomEnvironment()
  const diagnostics = createBrowserDiagnostics()
  for (let index = 0; index < 20; index++) diagnostics.recordError(`Error: failure-${index}\n    at handler ([path]:12:3)\n${'    at extra ([path]:10:1)\n'.repeat(100)}`)
  diagnostics.recordError('Error: failure-19\n    at handler ([path]:12:3)\n    at extra ([path]:10:1)')
  const report = buildBrowserFeedback({ window: window as unknown as Window, diagnostics })
  assert.ok(new TextEncoder().encode(report).length <= 8192)
  assert.equal(report.match(/Error: failure-/g)?.length, 5)
  assert.ok(!report.includes('Error: failure-0\n'))
  assert.match(report, /最多 5 类/)
  assert.ok(report.split('\n').length < 40)
  await window.happyDOM.close()
})


test('speech timing diagnostics contain bounded durations without audio or transcript', () => {
  const diagnostics = createBrowserDiagnostics()
  diagnostics.recordSpeechTiming({ requestMs: 1500.2, processingMs: 20.8, queuedMs: 2500 })
  const [record] = diagnostics.snapshot()
  assert.equal(record.kind, 'request')
  assert.match(record.detail, /request=1500ms inference=21ms queued=2500ms/)
})

test('slow requests identify the endpoint, method, response and duration', () => {
  const diagnostics = createBrowserDiagnostics()
  diagnostics.recordSlowRequest('/engine/execution/config?token=private', 3302, 'GET', 200)
  assert.equal(diagnostics.snapshot()[0].detail, '慢请求 GET /engine/execution/config HTTP 200 3302ms')
})

test('slow requests keep measured phases on a separate line without query values', () => {
  const diagnostics = createBrowserDiagnostics()
  diagnostics.recordSlowRequest('/chat-sessions/private-session?project_id=private-project', 5457, 'GET', 200, {
    waitMs: 5400, bodyMs: 57, daemonMs: 118.4,
  })
  assert.equal(diagnostics.snapshot()[0].detail,
    '慢请求 GET /chat-sessions/:id HTTP 200 5457ms\n等响应 5400ms · 读取和解析 57ms · 后台 118ms')
})


test('digital person and speech request paths stay identifiable in log snapshots', () => {
  const diagnostics = createBrowserDiagnostics()
  diagnostics.recordSlowRequest('/digital-person/activity/records?run_offset=0', 9803, 'GET', 200)
  diagnostics.recordRequestFailure('/speech-output/sessions/private-session/next?token=private', 'POST', 500)
  assert.deepEqual(diagnostics.snapshot().map(log => log.detail), [
    '慢请求 GET /digital-person/activity/records HTTP 200 9803ms',
    'POST /speech-output/sessions/:id/next HTTP 500',
  ])
})
