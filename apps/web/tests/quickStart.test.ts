import test from 'node:test'
import assert from 'node:assert/strict'
import { engineApi, ensureNativeEngineModels, fetchEngineModels, getCachedEngineModels, invalidateEngineModels } from '../src/api/engine'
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

test('ensureNativeEngineModels warms empty native caches without throwing on failure', async () => {
  const originalModels = engineApi.models
  const calls: Array<[string, boolean, boolean]> = []
  let mode: 'empty-then-fresh' | 'cached' | 'fail' = 'empty-then-fresh'
  engineApi.models = async (id, _providerId = '', refresh = false, _projectId = '', nativeProvider = false) => {
    calls.push([id, refresh, nativeProvider])
    if (mode === 'fail' && refresh) throw new Error('probe timed out')
    if (mode === 'cached') {
      return { engine_id: id, models: [{ id: 'cached-1', label: 'Cached 1' }], default_model: '', error: null }
    }
    return {
      engine_id: id,
      models: refresh ? [{ id: 'fresh-1', label: 'Fresh 1' }] : [],
      default_model: '',
      error: null,
    }
  }
  try {
    await fetchEngineModels('grok_build', false, '', 'proj-1')
    assert.deepEqual(getCachedEngineModels('grok_build', '', 'proj-1')?.models, [])
    calls.length = 0

    const warmed = await ensureNativeEngineModels('grok_build', true)
    assert.deepEqual(calls, [['grok_build', false, true], ['grok_build', true, true]])
    assert.deepEqual(warmed?.models.map((item) => item.id), ['fresh-1'])
    assert.equal(getCachedEngineModels('grok_build', '', 'proj-1'), null)

    calls.length = 0
    mode = 'cached'
    invalidateEngineModels('antigravity')
    const cached = await ensureNativeEngineModels('antigravity', false)
    assert.deepEqual(calls, [['antigravity', false, false]])
    assert.deepEqual(cached?.models.map((item) => item.id), ['cached-1'])

    calls.length = 0
    mode = 'fail'
    invalidateEngineModels('codebuddy')
    const failed = await ensureNativeEngineModels('codebuddy', false)
    assert.deepEqual(calls, [['codebuddy', false, false], ['codebuddy', true, false]])
    assert.equal(failed, null)
  } finally {
    engineApi.models = originalModels
    invalidateEngineModels('grok_build')
    invalidateEngineModels('antigravity')
    invalidateEngineModels('codebuddy')
  }
})
