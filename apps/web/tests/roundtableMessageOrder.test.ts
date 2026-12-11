import assert from 'node:assert/strict'
import test from 'node:test'
import type { AssistantChatMessage } from '../src/stores/assistantStore'
import { orderRoundtableMessages } from '../src/components/roundtable/roundtableMessageOrder'

const message = (id: string, options: Partial<AssistantChatMessage> = {}): AssistantChatMessage => ({
  id, role: 'assistant', content: id, status: 'succeeded', round_id: 'round-1', ...options,
})

test('recipient replies retain timeline order while remaining below their dispatches', () => {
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
    ['01', '02', '03', '04', '05', '06', '07', '08', '09', '10', '11', '12', '13'])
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
  assert.deepEqual(orderRoundtableMessages(history).map(item => item.id), ['01', '02', '03', '04', '05', '06'])
  history[3] = { ...history[3], status: 'succeeded' }
  assert.deepEqual(orderRoundtableMessages(history).map(item => item.id), ['01', '02', '03', '04', '05', '06'])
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
  assert.deepEqual(ordered.map(item => item.id), ['01', '02', '03', '04'])
  assert.equal(ordered[3].dispatch?.message_id, '01')
})

test('parallel completed replies precede running calls and sort by completion rather than shared start time', () => {
  const history = [
    message('dispatch-a', { author_id: 'host', target_agent_id: 'a', created_at: '2026-12-08T16:36:38+08:00' }),
    message('dispatch-b', { author_id: 'host', target_agent_id: 'b', created_at: '2026-12-08T16:36:38+08:00' }),
    message('a', { author_id: 'a', status: 'running', created_at: '2026-12-08T16:36:39+08:00',
      started_at: '2026-12-08T16:36:39+08:00',
      dispatch: { agent_id: 'host', name: '协调', message_id: 'dispatch-a', task: '架构' } }),
    message('b', { author_id: 'b', created_at: '2026-12-08T16:36:39+08:00',
      started_at: '2026-12-08T16:36:39+08:00', ended_at: '2026-12-08T16:45:01+08:00',
      dispatch: { agent_id: 'host', name: '协调', message_id: 'dispatch-b', task: '测试' } }),
    message('question', { role: 'user', created_at: '2026-12-08T16:46:00+08:00' }),
  ]
  assert.deepEqual(orderRoundtableMessages(history).map(item => item.id), ['dispatch-a', 'dispatch-b', 'b', 'question', 'a'])
  history[2] = { ...history[2], status: 'succeeded', ended_at: '2026-12-08T16:58:08+08:00' }
  assert.deepEqual(orderRoundtableMessages(history).map(item => item.id), ['dispatch-a', 'dispatch-b', 'b', 'question', 'a'])
  assert.deepEqual(history.map(item => item.id), ['dispatch-a', 'dispatch-b', 'a', 'b', 'question'])
})

test('a running sender stays before the completed reply it triggered, without pulling unrelated replies backwards', () => {
  const history = [
    message('running', { author_id: 'a', status: 'running', created_at: '2026-12-08T16:36:39+08:00',
      assignments: [{ agent_id: 'b', name: '测试', task: '核验' }] }),
    message('reply', { author_id: 'b', created_at: '2026-12-08T16:45:01+08:00',
      dispatch: { agent_id: 'a', name: '架构', message_id: 'running', task: '核验' } }),
    message('independent', { created_at: '2026-12-08T16:40:00+08:00' }),
  ]
  assert.deepEqual(orderRoundtableMessages(history).map(item => item.id), ['independent', 'running', 'reply'])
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
    assert.deepEqual(orderRoundtableMessages(history).map(m => m.id), status === 'running'
      ? ["01", "03", "04", "02"] : ["01", "03", "02", "04"])
  }
})

test('equal completion times are stable and user messages retain their send time', () => {
  const history = [
    message('b', { ended_at: '2026-12-08T16:45:01+08:00' }),
    message('a', { ended_at: '2026-12-08T16:45:01+08:00' }),
    message('user', { role: 'user', created_at: '2026-12-08T16:40:00+08:00', ended_at: '2026-12-08T16:46:00+08:00' }),
  ]
  assert.deepEqual(orderRoundtableMessages(history).map(item => item.id), ['user', 'b', 'a'])
})

test('a stopped assignment stays before the intervention that replaced it', () => {
  const history = [
    message('original', { author_id: 'host', created_at: '2026-12-08T08:06:37+08:00' }),
    message('old-test', { author_id: 'qa', status: 'stopped', started_at: '2026-12-08T08:28:42+08:00',
      created_at: '2026-12-08T08:35:07.607+08:00',
      dispatch: { agent_id: 'host', name: '', task: 'Verify', message_id: 'original' } }),
    message('adjust', { role: 'user', round_id: 'next', created_at: '2026-12-08T08:34:41+08:00' }),
    message('reassign', { author_id: 'host', round_id: 'next', created_at: '2026-12-08T08:35:07.614+08:00',
      references: [{ agent_id: null, name: '', message_id: 'adjust' }] }),
    message('new-test', { author_id: 'qa', round_id: 'next', started_at: '2026-12-08T08:35:09+08:00',
      created_at: '2026-12-08T08:42:24+08:00',
      dispatch: { agent_id: 'host', name: '', task: 'Verify and return gaps', message_id: 'reassign' } }),
  ]
  for (const status of ['running', 'succeeded'] as const) {
    history[4].status = status
    assert.deepEqual(orderRoundtableMessages(history).map(item => item.id), history.map(item => item.id))
  }
})
