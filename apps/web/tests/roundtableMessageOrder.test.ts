import assert from 'node:assert/strict'
import test from 'node:test'
import type { AssistantChatMessage } from '../src/stores/assistantStore'
import { orderRoundtableMessages } from '../src/components/roundtable/roundtableMessageOrder'

const message = (id: string, options: Partial<AssistantChatMessage> = {}): AssistantChatMessage => ({
  id, role: 'assistant', content: id, status: 'succeeded', round_id: 'round-1', ...options,
})

test('each recipient reply follows its own dispatch when members finish out of order', () => {
  const history = [
    message('01', { role: 'user' }),
    message('02'),
    message('03', { author_id: 'host', target_agent_id: 'A', references: [{ agent_id: 'host', name: '', message_id: '02' }] }),
    message('04', { author_id: 'host', target_agent_id: 'B', references: [{ agent_id: 'host', name: '', message_id: '02' }] }),
    message('05', { author_id: 'host', target_agent_id: 'C', references: [{ agent_id: 'host', name: '', message_id: '02' }] }),
    message('06', { author_id: 'B', dispatch: { agent_id: 'host', name: '协调', message_id: '04', task: 'Review B' } }),
    message('07', { author_id: 'B', target_agent_id: 'A', references: [{ agent_id: 'B', name: '', message_id: '06' }] }),
    message('08', { author_id: 'C', dispatch: { agent_id: 'host', name: '协调', message_id: '05', task: 'Review C' } }),
    message('09', { author_id: 'C', target_agent_id: 'A', references: [{ agent_id: 'C', name: '', message_id: '08' }] }),
    message('10', { author_id: 'A', dispatch: { agent_id: 'host', name: '协调', message_id: '03', task: 'Review A' } }),
    message('11', { author_id: 'A', dispatch: { agent_id: 'B', name: 'B', message_id: '07', task: 'Reply to B' } }),
    message('12', { author_id: 'A', dispatch: { agent_id: 'C', name: 'C', message_id: '09', task: 'Reply to C' } }),
    message('13'),
  ]

  assert.deepEqual(orderRoundtableMessages(history).map(item => item.id),
    ['01', '02', '03', '10', '04', '06', '07', '11', '05', '08', '09', '12', '13'])
  assert.deepEqual(history.map(item => item.id),
    ['01', '02', '03', '04', '05', '06', '07', '08', '09', '10', '11', '12', '13'])
})

test('running and completed replies stay beneath the dispatch while the user asks the coordinator a new question', () => {
  const history = [
    message('01', { target_agent_id: 'A' }),
    message('02', { target_agent_id: 'B' }),
    message('03', { author_id: 'B', dispatch: { agent_id: 'host', name: '协调', message_id: '02', task: 'B' } }),
    message('04', { author_id: 'A', status: 'running',
      dispatch: { agent_id: 'host', name: '协调', message_id: '01', task: 'A' } }),
  ]
  history.push(message('05', {role: 'user', round_id: 'other'}), message('06', {
    author_id: 'host', round_id: 'other', status: 'running', references: [{name: '', agent_id: null, message_id: '05'}],
  }))
  assert.deepEqual(orderRoundtableMessages(history).map(item => item.id), ['01', '04', '02', '03', '05', '06'])
  history[3] = { ...history[3], status: 'succeeded' }
  assert.deepEqual(orderRoundtableMessages(history).map(item => item.id), ['01', '04', '02', '03', '05', '06'])
})

test('missing, forward and cross-round dispatches retain their record order', () => {
  const history = [
    message('01', { dispatch: { agent_id: 'host', name: '协调', message_id: 'missing', task: 'Missing' } }),
    message('02', { dispatch: { agent_id: 'host', name: '协调', message_id: '04', task: 'Forward' } }),
    message('03', { round_id: 'round-2',
      dispatch: { agent_id: 'host', name: '协调', message_id: '01', task: 'Other round' } }),
    message('04'),
  ]
  assert.deepEqual(orderRoundtableMessages(history).map(item => item.id), ['01', '02', '03', '04'])
})

test('a completed live reply follows the new mention and keeps its original dispatch link', () => {
  const history = [
    message('01', { author_id: 'host', assignments: [{ name: 'A', agent_id: 'A', task: 'Build' }] }),
    message('02', { author_id: 'B', assignments: [{ name: 'A', agent_id: 'A', task: 'Add tests' }] }),
    message('03'),
    message('04', { author_id: 'A',
      dispatch: { agent_id: 'host', name: '协调', message_id: '01', task: 'Build' },
      references: [{ agent_id: 'B', name: 'B', message_id: '02' }] }),
  ]
  const ordered = orderRoundtableMessages(history)
  assert.deepEqual(ordered.map(item => item.id), ['01', '02', '04', '03'])
  assert.equal(ordered[2].dispatch?.message_id, '01')
})

test("a reserved reply ID cannot move a reply above the user supplement it consumed", () => {
  const history = [
    message("01", { role: "user", created_at: "2026-12-05T23:28:49Z" }),
    message("02", { author_id: "host", created_at: "2026-12-05T23:29:25Z",
      references: [{ agent_id: null, name: "", message_id: "01" }, { agent_id: null, name: "", message_id: "03" }] }),
    message("03", { role: "user", target_agent_id: "host", created_at: "2026-12-05T23:29:09Z" }),
    message("04", { author_id: "A", created_at: "2026-12-05T23:29:26Z",
      dispatch: { agent_id: null, name: "", message_id: "01", task: "earlier assignment" } }),
  ]
  for (const status of ["running", "succeeded"] as const) {
    history[1] = { ...history[1], status, created_at: status === "running" ? history[0].created_at : "2026-12-05T23:29:25Z" }
    assert.deepEqual(orderRoundtableMessages(history).map(m => m.id), ["01", "03", "02", "04"])
  }
})
