import test from 'node:test'
import assert from 'node:assert/strict'
import { detectedEngines, verifyQuickStartEngine, validProviderUrl } from '../src/utils/quickStart'
test('only installed, enabled external engines are offered before provider fallback', () => {
  const engines = [
    { id: 'missing', installed: false },
    { id: 'builtin', installed: true, built_in: true },
    { id: 'off', installed: true, enabled: false },
    { id: 'codex', installed: true },
  ]
  assert.deepEqual(
    detectedEngines(engines).map((row) => row.id),
    ['codex']
  )
})

test('defaults only change after the saved settings pass a fresh engine test', async () => {
  const calls: string[] = []
  let connected = false
  const api = {
    async saveConfig() {
      calls.push('config')
      return { saved: true }
    },
    async setDefaultModel() {
      calls.push('model')
      return { saved: true }
    },
    async test() {
      calls.push('test')
      return { success: connected, message: 'authentication failed' }
    },
    async setExecutionConfig() {
      calls.push('default')
      return { saved: true }
    },
  } as unknown as Parameters<typeof verifyQuickStartEngine>[0]
  const verify = () =>
    verifyQuickStartEngine(
      api,
      { id: 'pydantic_ai', config: null },
      { provider_id: 'example' },
      'model',
      (key) => key
    )
  await assert.rejects(verify, /authentication failed/)
  assert.deepEqual(calls, ['config', 'model', 'test'])
  calls.length = 0
  connected = true
  await verify()
  assert.deepEqual(calls, ['config', 'model', 'test', 'default'])
})
test('provider address must be an HTTP endpoint', () => {
  assert.ok(validProviderUrl('http://localhost:1234/v1'))
  for (const url of ['https://', 'file:///tmp/api', 'http://host:bad'])
    assert.equal(validProviderUrl(url), false)
})
