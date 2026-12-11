import assert from 'node:assert/strict'
import test from 'node:test'
import { chatSessionApi } from '../src/api/conversations'

test('force deletion of one WorkTree session uses the compatible snapshot endpoint', async t => {
  const original = globalThis.fetch
  t.after(() => { globalThis.fetch = original })
  let calls = 0
  globalThis.fetch = async (input, init) => {
    calls++
    assert.equal(String(input), '/api/chat-sessions/bulk-delete?project_id=project')
    assert.equal(init?.method, 'POST')
    assert.deepEqual(JSON.parse(String(init?.body)), {
      session_ids: ['session'], worktree_mode: 'force', worktree_snapshots: { session: 'reviewed' },
    })
    return Response.json(calls === 1
      ? { deleted: ['session'], skipped: [] }
      : { deleted: [], skipped: ['session'], failures: { session: 'The Worktree changed. Review it again.' } })
  }
  assert.deepEqual(await chatSessionApi.remove('session', 'project', { mode: 'force', snapshot: 'reviewed' }), { deleted: true })
  await assert.rejects(chatSessionApi.remove('session', 'project', { mode: 'force', snapshot: 'reviewed' }), /The Worktree changed/)
  assert.equal(calls, 2)
})
