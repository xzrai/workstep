import assert from 'node:assert/strict'
import test from 'node:test'
import { modelOrchestrationApi } from '../src/api/modelOrchestration'

test('orchestration requests use a single API prefix through the shared transport', async t => {
  const calls: string[] = []
  t.mock.method(globalThis, 'fetch', async (input: RequestInfo, init?: RequestInit) => {
    calls.push((init?.method ?? 'GET') + ' ' + String(input))
    return Response.json({})
  })
  await modelOrchestrationApi.getConfig()
  await modelOrchestrationApi.providerOptions('demo')
  await modelOrchestrationApi.saveConfig({ enabled_default: false, entries: [] })
  assert.deepEqual(calls, [
    'GET /api/model-orchestration/config',
    'GET /api/model-orchestration/provider-options/demo',
    'PUT /api/model-orchestration/config',
  ])
})
