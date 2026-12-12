import { fsApi } from '../src/api/client'
import { pickRoundtableStarters } from '../src/components/roundtable/roundtableStarters'
import { zhCN } from '../src/i18n/locales/zh-CN'
import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import ChatWorkspace from '../src/pages/ChatWorkspace'
import { roundtableRole } from '../src/components/roundtable/RoundtableAvatar'
import RoundtableHistoryAside from '../src/components/roundtable/RoundtableHistoryAside'
import RoundtableChat from '../src/components/roundtable/RoundtableChat'
import RoundtableMessageRow from '../src/components/roundtable/RoundtableMessageRow'
import { I18nProvider, useLocaleStore } from '../src/i18n'
import { useProjectStore } from '../src/stores/projectStore'
import { useChatListStore } from '../src/stores/chatSessionStore'
import { useUserSettingsStore } from '../src/stores/userSettingsStore'
import type { RoundtableSnapshot } from '../src/api/roundtable'
import { handleRoundtableEvent, refreshRoundtable, useRoundtableMessages } from '../src/components/roundtable/useRoundtable'
import { useSidebarSessionActions } from '../src/hooks/useSidebarSessionActions'
import { formatConversationDateTime } from '../src/utils/datetime'

test('roundtable starters sample six distinct entries from the built-in catalog', () => {
  const seen = new Set<string>()
  for (let slot = 0; slot < 1000; slot++) {
    const picks = pickRoundtableStarters(() => slot / 1000)
    assert.equal(new Set(picks.map(item => item.title)).size, 6)
    seen.add(picks[0].title)
  }
  assert.ok(seen.size > 30)
})

test('roundtable timestamps follow completion while execution duration keeps the original start', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  useLocaleStore.getState().setLocale('zh-CN')
  const started = '2026-12-08T16:36:39+08:00'
  const ended = '2026-12-08T16:45:01+08:00'
  try {
    for (const status of ['running', 'succeeded', 'error'] as const) {
      await act(async () => root.render(<I18nProvider><RoundtableMessageRow
        message={{ id: 'qa', role: 'assistant', status, content: '核验完成。',
          created_at: started, started_at: started, ended_at: status === 'running' ? undefined : ended }}
        sender="测试" coordinatorTarget={false} locale="zh-CN" projectId="fixture" sessionId="fixture"
        compact stale={false} onViewPrompt={() => {}} loadMessageEvents={async () => {}} onLocate={() => {}}
      /></I18nProvider>))
      const date = formatConversationDateTime(status === 'running' ? started : ended, Date.now(), 'zh-CN')
      assert.equal([...container.querySelectorAll('[title]')].some(element => element.getAttribute('title') === date), true)
      if (status !== 'running') assert.equal(container.textContent.includes('8分22秒'), true)
    }
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('roundtable shows one reference per source and opens the most recent linked message', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const visited: string[] = []
  useLocaleStore.getState().setLocale('zh-CN')
  try {
    await act(async () => root.render(<I18nProvider><RoundtableMessageRow
      message={{
        id: 'reply', role: 'assistant', status: 'running', content: '按周筛选，并记录入选股票。', target_user_name: '谢钊荣',
        dispatch: { agent_id: null, name: '谢钊荣', message_id: 'original', task: '按周选股' },
        references: [
          { agent_id: null, name: '谢钊荣', message_id: 'original' },
          { agent_id: 'qa', name: '核验', message_id: 'independent' },
          { agent_id: null, name: '谢钊荣', message_id: 'supplement' },
        ],
      }}
      sender="协调" recipient="我" coordinatorTarget={false} locale="zh-CN" projectId="fixture" sessionId="fixture"
      compact stale={false} onViewPrompt={() => {}} loadMessageEvents={async () => {}}
      onLocate={id => { visited.push(id) }}
    /></I18nProvider>))
    const refs = [...container.querySelectorAll<HTMLButtonElement>('.roundtable-reference-link')]
    assert.deepEqual(refs.map(ref => ref.textContent), ['谢钊荣', '核验'])
    assert.equal(Boolean(container.querySelector('.task-message-target-tag')), false)
    assert.equal(Boolean(container.querySelector('.roundtable-message-mention')), false)
    refs.forEach(ref => ref.click())
    assert.deepEqual(visited, ['supplement', 'independent'])
  } finally {
    await act(async () => root.unmount())
    container.remove()
    window.happyDOM.abort()
  }
})

test('roundtable displays actual control parse errors with saved prose and keeps legacy error labels', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const originalFetch = globalThis.fetch
  const sessionId = 'roundtable-control-parse-error'
  const actualError = 'Invalid roundtable control JSON: Expecting value: line 1 column 42 (char 41)'
  const snapshot: RoundtableSnapshot = {
    session_id: sessionId, topic: null, drafts: [], last_finished_round_id: 'round', resume_from_round_id: 'round',
    rounds: [{ id: 'round', status: 'partial', message_id: 'user', target_agent_id: null, error: actualError }],
    members: [{ id: 'host', name: '协调', role: 'host', prompt: '', version: 0 }],
    messages: [
      { id: 'user', role: 'user', content: '核对验收。', round_id: 'round' },
      { id: 'first', role: 'assistant', author_id: 'host', content: '正在处理验收。', status: 'failed', round_id: 'round' },
      { id: 'second', role: 'assistant', author_id: 'host', content: '仍在处理验收。', status: 'failed', round_id: 'round' },
    ],
  }
  globalThis.fetch = async input => {
    const path = new URL(String(input), 'http://localhost').pathname
    if (path.endsWith('/roundtable')) return Response.json(snapshot)
    return Response.json({ buttons: [], runs: [], active_action_ids: [], assistants: [], providers: [] })
  }
  useLocaleStore.getState().setLocale('zh-CN')
  try {
    await act(async () => root.render(<MemoryRouter><I18nProvider>
      <RoundtableChat sessionId={sessionId} projectId="fixture" />
    </I18nProvider></MemoryRouter>))
    assert.ok(container.textContent.includes(actualError))
    assert.ok(container.textContent.includes('正在处理验收。'))
    assert.ok(container.textContent.includes('仍在处理验收。'))
    assert.equal(container.textContent.includes(zhCN.roundtable.replyFormatError), false)
    snapshot.rounds[0].error = 'roundtable_coordinator_reply_format'
    await act(async () => refreshRoundtable('fixture', sessionId))
    assert.ok(container.textContent.includes(zhCN.roundtable.replyFormatError))
    assert.equal(container.textContent.includes(actualError), false)
    snapshot.last_finished_round_id = 'newer-success'
    snapshot.rounds.push({ id: 'newer-success', status: 'succeeded', message_id: 'later-user' })
    await act(async () => refreshRoundtable('fixture', sessionId))
    assert.equal(container.querySelector('.assistant-chat-error')?.textContent ?? '', '')
    assert.ok(container.querySelector('.roundtable-toolbar [aria-label="继续"]'))
  } finally {
    await act(async () => root.unmount())
    globalThis.fetch = originalFetch
    container.remove()
    window.happyDOM.abort()
  }
})

test('streaming one roundtable reply skips rendering completed message rows', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const originalFetch = globalThis.fetch
  const sessionId = 'streaming-row-isolation'
  const snapshot = {
    session_id: sessionId, rounds: [], drafts: [], members: [{ id: 'host', role: 'host', name: '协调', prompt: '', version: 0 }],
    messages: ['past', 'live'].map(id => ({
      id, role: 'assistant', author_id: 'host', status: id === 'past' ? 'succeeded' : 'running', content: id,
    })),
  }
  globalThis.fetch = async input => Response.json(String(input).includes('/roundtable') ? snapshot
    : { buttons: [], runs: [], active_action_ids: [], assistants: [], providers: [] })
  try {
    await act(async () => root.render(<MemoryRouter><I18nProvider>
      <RoundtableChat sessionId={sessionId} projectId="fixture" />
    </I18nProvider></MemoryRouter>))
    const store = useRoundtableMessages
    const sessions = store.getState().sessions
    const session = sessions[sessionId]
    const past = session.messages.find(message => message.id === 'past')!
    let historyReads = 0
    const observed = { ...past, get event_summary() { historyReads++; return past.event_summary } }
    const update = async (content: string) => {
      await act(async () => store.setState({ sessions: { ...sessions, [sessionId]: { ...session,
        messages: session.messages.map(message => message.id === 'past' ? observed : { ...message, content }),
      } } }))
    }
    await update('first chunk')
    assert.ok(historyReads > 0)
    historyReads = 0
    await update('second chunk')
    assert.ok(container.querySelector('[data-message-id="live"]')?.textContent?.includes('second chunk'))
    assert.equal(historyReads, 0)
  } finally {
    await act(async () => root.unmount())
    globalThis.fetch = originalFetch
    await window.happyDOM.close()
  }
})

test('a new roundtable offers editable starter prompts until the first message arrives', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const originalFetch = globalThis.fetch
  const sessionId = 'roundtable-starters'
  const snapshot: RoundtableSnapshot = {
    session_id: sessionId, topic: null, rounds: [], drafts: [], messages: [],
    members: [{ id: 'host', name: '协调', role: 'host', prompt: '', version: 0 }],
  }
  const sends: Array<{ content: string; reset_session?: boolean }> = []
  globalThis.fetch = async (input, init) => {
    const path = new URL(String(input), 'http://localhost').pathname
    if (path.endsWith('/roundtable')) return Response.json(snapshot)
    if (path.endsWith('/roundtable/messages/text')) {
      const url = new URL(String(input), 'http://localhost')
      assert.match(new Headers(init?.headers).get('Content-Type') ?? '', /^text\/plain/)
      sends.push({ content: String(init?.body), reset_session: url.searchParams.get('reset_session') === 'true' })
    }
    return Response.json({ buttons: [], runs: [], active_action_ids: [], assistants: [], providers: [] })
  }
  useLocaleStore.getState().setLocale('zh-CN')
  try {
    await act(async () => root.render(<MemoryRouter><I18nProvider>
      <RoundtableChat sessionId={sessionId} projectId="fixture" />
    </I18nProvider></MemoryRouter>))
    const starters = container.querySelectorAll<HTMLButtonElement>('.roundtable-welcome-starter')
    const titles = [...starters].map(button => button.textContent)
    assert.equal(new Set(titles).size, 6)
    const catalog = Object.entries(zhCN.roundtable)
    const promptFor = (title: string | null) => {
      const key = catalog.find(([, value]) => value === title)?.[0]
      return catalog.find(([name]) => name === key + 'Prompt')?.[1]
    }
    const input = container.querySelector<HTMLTextAreaElement>('textarea')!
    await act(async () => starters[0].click())
    const first = input.value
    assert.equal(first, promptFor(titles[0]))
    await act(async () => starters[1].click())
    assert.ok(input.value.startsWith(first + '\n'))
    assert.equal(input.value, first + '\n' + promptFor(titles[1]))
    assert.deepEqual([...container.querySelectorAll('.roundtable-welcome-starter')].map(button => button.textContent), titles)
    assert.equal(document.activeElement === input, true)
    assert.equal(sends.length, 0)
    snapshot.messages = [{ id: 'first-message', role: 'user', content: '请先列出实施步骤。' }]
    await act(async () => refreshRoundtable('fixture', sessionId))
    assert.equal(container.querySelector('.roundtable-welcome') === null, true)
    assert.equal(Boolean(container.querySelector('[data-kind="permission"]')), false)
    const reset = container.querySelector<HTMLButtonElement>('[data-reset-step]')!
    await act(async () => reset.click())
    assert.equal(reset.getAttribute('aria-pressed'), 'true')
    await act(async () => container.querySelector<HTMLButtonElement>('.chat-input-send')!.click())
    assert.equal(sends.length, 1)
    assert.equal(sends[0].reset_session, true)
    assert.equal(reset.getAttribute('aria-pressed'), 'false')
  } finally {
    await act(async () => root.unmount())
    globalThis.fetch = originalFetch
    await window.happyDOM.close()
  }
})

test('roundtables without a topic open on history, including archived previews', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const originalFetch = globalThis.fetch
  try {
    for (const archived of [false, true]) {
      const id = archived ? 'archived-preview' : 'new-roundtable'
      let resolveSnapshot!: (value: Response) => void
      const response = new Promise<Response>(resolve => { resolveSnapshot = resolve })
      globalThis.fetch = async input => new URL(String(input), 'http://localhost').pathname.endsWith('/roundtable') ? response
        : Response.json({ buttons: [], runs: [], active_action_ids: [], assistants: [], providers: [] })
      await act(async () => root.render(<MemoryRouter><I18nProvider>
        <RoundtableChat key={id} sessionId={id} projectId="fixture" title={id} readOnly={archived} />
      </I18nProvider></MemoryRouter>))
      const selection = () => container.querySelector('.roundtable-toolbar [aria-selected="true"]')?.id
      assert.match(selection() ?? '', /history-tab$/)
      assert.equal(container.querySelector('.roundtable-welcome') === null, true)
      await act(async () => resolveSnapshot(Response.json({ session_id: id, title: id, archived, topic: null,
        members: [], rounds: [], drafts: [], messages: [] })))
      assert.match(selection() ?? '', /history-tab$/)
      assert.equal(container.querySelector('.roundtable-welcome') !== null, !archived)
      await act(async () => container.querySelector<HTMLButtonElement>('[id$="-board-tab"]')!.click())
      assert.match(selection() ?? '', /board-tab$/)
      assert.equal(container.querySelector('.roundtable-welcome') === null, true)
    }
  } finally {
    await act(async () => root.unmount())
    globalThis.fetch = originalFetch
    await window.happyDOM.close()
  }
})

test('roundtable stop controls address only the selected live execution', async () => {
  const { window } = installDomEnvironment()
  window.happyDOM.setWindowSize({ width: 390, height: 844 })
  useLocaleStore.getState().setLocale('zh-CN')
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const originalFetch = globalThis.fetch
  const sessionId = 'stop-selected-roundtable'
  const snapshot: RoundtableSnapshot = {
    session_id: sessionId, active_round_id: 'running', paused: false, messages: [], drafts: [], topic: null,
    rounds: [{ id: 'running', status: 'running', message_id: 'user-message' }],
    members: [
      { id: 'host', name: '协调', role: 'host', prompt: '', version: 0 },
      { id: 'a', name: '研发', role: 'engineering', prompt: '', version: 0 },
      { id: 'b', name: '复核', role: 'review', prompt: '', version: 0 },
    ],
    active_messages: ['a', 'b'].map(id => ({ id: `call-${id}`, agent_id: id, role: 'assistant', status: 'running', content: '' })),
  }
  const requests: unknown[] = []
  globalThis.fetch = async (input, init) => {
    const path = new URL(String(input), 'http://localhost').pathname
    if (path.endsWith('/roundtable')) return Response.json(snapshot)
    if (path.endsWith('/roundtable/stop')) {
      const payload = JSON.parse(String(init?.body))
      requests.push(payload)
      snapshot.active_messages = snapshot.active_messages?.filter(item => item.id !== payload.message_id)
      return Response.json(snapshot)
    }
    return Response.json({ buttons: [], runs: [], active_action_ids: [], assistants: [], providers: [] })
  }
  const stopInComposer = () => container.querySelector<HTMLButtonElement>('.chat-input-send[data-state="stopped"]')
  const stopInToolbar = () => container.querySelector<HTMLButtonElement>('.roundtable-toolbar [aria-label="停止"]')
  const select = (name: string) => act(async () => {
    [...container.querySelectorAll<HTMLButtonElement>('.roundtable-recipients button')]
      .find(button => button.textContent?.trim() === name)!.click()
  })
  try {
    await act(async () => root.render(<MemoryRouter><I18nProvider>
      <RoundtableChat sessionId={sessionId} projectId="fixture" />
    </I18nProvider></MemoryRouter>))
    assert.equal(Boolean(stopInComposer() || stopInToolbar()), false)
    await select('复核')
    await act(async () => stopInComposer()!.click())
    assert.deepEqual(requests, [{ project_id: 'fixture', message_id: 'call-b' }])
    assert.equal(Boolean(stopInComposer() || stopInToolbar()), false)
    await select('研发')
    await act(async () => stopInToolbar()!.click())
    assert.deepEqual(requests, [
      { project_id: 'fixture', message_id: 'call-b' }, { project_id: 'fixture', message_id: 'call-a' },
    ])
  } finally {
    await act(async () => root.unmount())
    globalThis.fetch = originalFetch
    await window.happyDOM.close()
  }
})

test('roundtable history renders completed replies below their dispatches', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const originalFetch = globalThis.fetch
  const sessionId = 'ordered-roundtable'
  const snapshot: RoundtableSnapshot = {
    session_id: sessionId, paused: true, drafts: [], rounds: [], topic: null,
    members: [
      { id: 'host', name: '协调', role: 'host', prompt: '', version: 0 },
      { id: 'a', name: '原生架构', role: 'member', prompt: '', version: 0 },
      { id: 'b', name: '产品规划', role: 'member', prompt: '', version: 0 },
    ],
    messages: [
      { id: 'm01', role: 'assistant', agent_id: 'host', content: '分工', round_id: 'r1' },
      { id: 'm02', role: 'assistant', agent_id: 'host', target_agent_id: 'a', content: '请核对架构', round_id: 'r1',
        references: [{ agent_id: 'host', name: '协调', message_id: 'm01' }] },
      { id: 'm03', role: 'assistant', agent_id: 'host', target_agent_id: 'b', content: '请核对产品', round_id: 'r1',
        references: [{ agent_id: 'host', name: '协调', message_id: 'm01' }] },
      { id: 'm04', role: 'assistant', agent_id: 'b', content: '产品反馈', round_id: 'r1',
        dispatch: { agent_id: 'host', name: '协调', message_id: 'm03', task: '请核对产品' } },
      { id: 'm05', role: 'assistant', agent_id: 'b', target_agent_id: 'a', content: '请补充证据', round_id: 'r1',
        references: [{ agent_id: 'b', name: '产品规划', message_id: 'm04' }] },
      { id: 'm06', role: 'assistant', agent_id: 'a', content: '架构反馈', round_id: 'r1',
        dispatch: { agent_id: 'host', name: '协调', message_id: 'm02', task: '请核对架构' } },
      { id: 'm07', role: 'assistant', agent_id: 'a', content: '补充证据', round_id: 'r1',
        dispatch: { agent_id: 'b', name: '产品规划', message_id: 'm05', task: '请补充证据' } },
    ],
  }
  globalThis.fetch = async input => new URL(String(input), 'http://localhost').pathname.endsWith('/roundtable')
    ? Response.json(snapshot) : Response.json({ buttons: [], runs: [], active_action_ids: [], assistants: [], providers: [] })
  try {
    await act(async () => root.render(<MemoryRouter><I18nProvider>
      <RoundtableChat sessionId={sessionId} projectId="fixture" readOnly />
    </I18nProvider></MemoryRouter>))
    assert.deepEqual([...container.querySelectorAll('[data-roundtable-message]')].map(row => row.getAttribute('data-message-id')),
      ['m01', 'm02', 'm03', 'm04', 'm05', 'm06', 'm07'])
    await act(async () => container.querySelector<HTMLButtonElement>('.roundtable-member-row[aria-label="原生架构"]')!.click())
    assert.equal(document.activeElement?.getAttribute('data-message-id'), 'm07')
  } finally {
    await act(async () => root.unmount())
    globalThis.fetch = originalFetch
    await window.happyDOM.close()
  }
})

test('working roundtable member exposes and submits tool permission requests', async () => {
  const { window } = installDomEnvironment()
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  const originalFetch = globalThis.fetch
  const submitted: Array<{ path: string; body: Record<string, unknown> }> = []
  const snapshot: RoundtableSnapshot = {
    session_id: 'approval-roundtable', active_round_id: 'r1', paused: false,
    members: [
      { id: 'host', name: '协调', role: 'host', prompt: '', version: 0 },
      { id: 'developer', name: '开发', role: 'engineering', prompt: '', version: 0 },
    ],
    rounds: [{ id: 'r1', status: 'running', message_id: 'm1' }], drafts: [], topic: null, messages: [],
    active_message: { id: 'm1', role: 'assistant', agent_id: 'developer', author_name: '开发',
      content: '', status: 'running', round_id: 'r1', events: [{
        type: 'CUSTOM', name: 'workstep.interaction_request', value: {
          interaction_id: 'edit-approval', method: 'session/request_permission',
          tool_call: { title: 'Edit source' },
          options: [{ option_id: 'allow', name: 'Allow', kind: 'allow_once' }],
        },
      }] },
  }
  globalThis.fetch = async (input, init) => {
    const url = new URL(String(input), 'http://localhost')
    if (url.pathname.endsWith('/roundtable')) return Response.json(snapshot)
    if (url.pathname.endsWith('/intervention/respond')) {
      submitted.push({ path: url.search, body: JSON.parse(String(init?.body)) as Record<string, unknown> })
      return Response.json({ delivered: true })
    }
    return Response.json({ buttons: [], runs: [], active_action_ids: [], assistants: [], providers: [] })
  }
  try {
    await act(async () => root.render(<MemoryRouter><I18nProvider>
      <RoundtableChat sessionId="approval-roundtable" projectId="fixture" />
    </I18nProvider></MemoryRouter>))
    assert.match(document.body.textContent ?? '', /Edit source/)
    await act(async () => [...document.querySelectorAll('button')].find(button => button.textContent === 'Allow')!.click())
    assert.equal(submitted.length, 1)
    assert.equal(submitted[0].path, '?project_id=fixture')
    assert.equal(submitted[0].body.intervention_id, 'edit-approval')
  } finally {
    await act(async () => root.unmount())
    globalThis.fetch = originalFetch
    await window.happyDOM.close()
  }
})

test('mobile history shows dispatches once and keeps their reply links while members are running', async () => {
  const { window } = installDomEnvironment()
  window.happyDOM.setWindowSize({ width: 390, height: 844 })
  useLocaleStore.getState().setLocale('zh-CN')
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const originalFetch = globalThis.fetch
  const sessionId = 'mobile-dispatch'
  const projectId = 'fixture'
  const snapshot: RoundtableSnapshot = {
    session_id: sessionId, paused: false, drafts: [], active_round_id: 'r2', active_agent_id: 'host', active_stage: 'host',
    members: [
      { id: 'host', name: '主持人', role: 'host', prompt: '', version: 0 },
      { id: 'product', name: '产品规划', role: 'product', prompt: '', version: 0 },
    ],
    active_message: { id: 'dispatch', role: 'assistant', agent_id: 'host', content: '', status: 'running', round_id: 'r2' },
    rounds: [{ id: 'r2', status: 'running', message_id: 'question' }],
    topic: { id: 'mobile', title: '原生应用', entries: [] },
    messages: [
      { id: 'prior-dispatch', role: 'assistant', agent_id: 'host', status: 'succeeded', content: '分工如下。',
        assignments: [{ name: '产品规划', task: '确认范围' }] },
      { id: 'question', role: 'user', content: '？', status: 'succeeded' },
    ],
  }
  globalThis.fetch = async input => new URL(String(input), 'http://localhost').pathname.endsWith('/roundtable') ? Response.json(snapshot)
    : Response.json({ buttons: [], runs: [], active_action_ids: [], assistants: [], providers: [] })
  const refresh = () => act(async () => { refreshRoundtable(projectId, sessionId) })
  const activity = () => container.querySelector('.roundtable-toolbar [role="status"]')?.textContent
  try {
    await act(async () => root.render(<MemoryRouter><I18nProvider>
      <RoundtableChat sessionId={sessionId} projectId={projectId} readOnly />
    </I18nProvider></MemoryRouter>))
    assert.equal(activity(), undefined)
    assert.equal(container.querySelector('[role="tab"][aria-selected="true"]')?.textContent, '消息')
    const seat = () => container.querySelector('.roundtable-member-avatar .spinner')?.closest('button')?.getAttribute('aria-label')
    assert.equal(seat(), '协调')
    const prior = container.querySelector('[data-message-id="prior-dispatch"]')!
    assert.match(prior.textContent ?? '', /分工如下。/)
    assert.equal(prior.querySelector('.roundtable-message-assignments dt')?.textContent, '@产品规划')
    assert.equal(Boolean(prior.querySelector('.roundtable-message-assignments dt svg')), false)
    assert.equal(prior.querySelector('.roundtable-message-assignments dd')?.textContent, '确认范围')
    assert.equal(Boolean(container.querySelector('[data-message-id="dispatch"][data-thinking]')), true)
    snapshot.messages.push(
      { ...snapshot.active_message!, status: 'succeeded', content: '先盘点现有应用。',
        assignments: [{ name: '产品规划', task: '盘点功能' }] },
      { id: 'product-dispatch', role: 'assistant', agent_id: 'host', target_agent_id: 'product',
        status: 'succeeded', round_id: 'r2', content: '盘点功能',
        references: [{ name: '', agent_id: 'host', message_id: 'dispatch' }] },
      { id: 'product-supplement', role: 'assistant', agent_id: 'host', target_agent_id: 'product',
        status: 'succeeded', round_id: 'r2', content: '补充移动端功能' },
    )
    snapshot.active_agent_id = 'product'
    snapshot.active_stage = 'member'
    snapshot.active_message = { id: 'product-reply', role: 'assistant', author_name: '产品规划', agent_id: 'product',
      dispatch: { name: '', agent_id: 'host', message_id: 'product-dispatch', task: '盘点功能' },
      references: [{ name: '', agent_id: 'host', message_id: 'product-supplement' },
        { name: '产品规划', agent_id: 'product', message_id: 'older-product' }],
      target_agent_id: 'host', content: '正在盘点。', status: 'running', round_id: 'r2' }
    await refresh()
    const coordinatorRow = container.querySelector('[data-message-id="dispatch"]')!
    assert.match(coordinatorRow.textContent ?? '', /先盘点现有应用。/)
    assert.doesNotMatch(coordinatorRow.textContent ?? '', /盘点功能/)
    const dispatchRow = container.querySelector('[data-message-id="product-dispatch"]')!
    assert.equal(dispatchRow.querySelector('.roundtable-message-mention')?.textContent, '@产品规划')
    assert.equal(dispatchRow.querySelector('.chat-bubble')?.textContent, '盘点功能')
    const productRow = container.querySelector('[data-message-id="product-reply"]')!
    assert.doesNotMatch(productRow.textContent ?? '', /盘点功能|@协调/)
    const [refButton] = [...productRow.querySelectorAll<HTMLButtonElement>('.roundtable-reference-link')]
    assert.equal(productRow.querySelectorAll('.roundtable-reference-link').length, 1)
    assert.equal(refButton.textContent, '协调')
    assert.equal(refButton.getAttribute('aria-label'), '回复协调的消息')
    assert.equal(Boolean(refButton.querySelector('svg[data-icon="quote-circle"]')), true)
    const replyText = productRow.querySelector('.chat-bubble')
    assert.ok(replyText?.textContent?.includes('正在盘点。'))
    assert.equal(Boolean(refButton.compareDocumentPosition(replyText!) & window.Node.DOCUMENT_POSITION_FOLLOWING), true)
    await act(async () => refButton.click())
    assert.equal(document.activeElement?.getAttribute('data-message-id'), 'product-supplement')
    assert.equal(activity(), undefined)
    assert.equal(seat(), '产品规划')
    snapshot.active_message.content = ''
    snapshot.active_messages = [snapshot.active_message, {
      id: 'parallel-host', role: 'assistant', agent_id: 'host', content: '并行输出', status: 'running',
    }]
    await refresh()
    assert.equal(container.querySelectorAll('.roundtable-member-avatar .spinner').length, 2)
    assert.equal(container.querySelector('[data-message-id="product-reply"] .roundtable-reference-link')?.textContent, '协调')
    assert.ok(container.querySelector('[data-message-id="parallel-host"]'))
    delete snapshot.active_messages

    snapshot.latest_message_by_member = { product: 'older-product' }
    await refresh()
    await act(async () => container.querySelector<HTMLButtonElement>('.roundtable-member-row[aria-label="产品规划"]')!.click())
    assert.equal(document.activeElement?.getAttribute('data-message-id'), 'product-reply')
    assert.equal(Boolean(container.querySelector('[data-message-id="product-reply"][data-thinking]')), true)
    const dispatch = container.querySelector('[data-message-id="product-dispatch"]')!
    assert.match(dispatch.textContent ?? '', /@产品规划\s*盘点功能/)
    snapshot.active_message = null
    delete snapshot.active_stage
    await refresh()
    assert.equal(seat(), '产品规划')
    snapshot.active_agent_id = 'host'
    snapshot.active_stage = 'summary'
    await refresh()
    assert.equal(seat(), '协调')
    snapshot.active_agent_id = null
    snapshot.active_round_id = null
    snapshot.paused = true
    snapshot.rounds[0].status = 'stopped'
    snapshot.messages.push({ id: 'product-reply', role: 'assistant', author_name: '产品规划', agent_id: 'product',
      content: '只读核对', status: 'stopped', round_id: 'r2' })
    await refresh()
    assert.equal(activity(), undefined)
    assert.equal(container.querySelectorAll('[data-message-id="product-reply"]').length, 1)
    assert.match(container.querySelector('[data-message-id="product-reply"]')?.textContent ?? '', /已停止/)
    snapshot.topic!.assignments = [{
      agent_id: 'product', round_id: 'r1', task: '盘点移动端功能并提交功能对照表。',
    }, {
      agent_id: 'product', round_id: 'r1', work_key: 'review', task: '复核 **验收清单**。',
    }, {
      agent_id: 'product', round_id: 'r1', work_key: 'cancelled', task: '旧任务', cancelled: true,
    }]
    snapshot.topic!.board = '共享进展：等待协调核实功能范围。'
    snapshot.topic!.entries = [
      { id: 'reply1', kind: 'assumption', agent_id: 'product', round_id: 'r1', content: '尚待核实的功能' },
      { id: 'direct', kind: 'suggestion', agent_id: 'product', round_id: 'other', content: '单独点名的答复' },
      { id: 'verified', kind: 'fact', agent_id: 'host', content: '协调核实的事实' },
    ]
    await refresh()
    const aside = container.querySelector('.roundtable-aside-board')!
    assert.equal(aside.querySelectorAll('.roundtable-board-card').length, 1)
    await act(async () => container.querySelector<HTMLButtonElement>('[id$="-board-tab"]')!.click())
    const panel = container.querySelector('.roundtable-board-panel')!
    assert.match(panel.textContent ?? '', /单独点名的答复/)
    assert.match(panel.textContent ?? '', /验收清单/)
    assert.doesNotMatch(panel.textContent ?? '', /尚待核实的功能|旧任务/)
    assert.equal(panel.querySelector('.roundtable-board-result') === null, true)
    snapshot.live_assignments = [
      { round_id: 'live', work_key: 'review', agent_id: 'product', task: '复核', status: 'waiting', waiting_for: ['host'] },
    ]
    await refresh()
    assert.match(panel.querySelector('.roundtable-job-status')?.textContent ?? '', /等待/)
    assert.ok(!panel.querySelector('.roundtable-job-status .task-status-spinner'))
    snapshot.live_assignments[0].status = 'running'
    snapshot.live_assignments[0].waiting_for = []
    await refresh()
    assert.match(panel.querySelector('.roundtable-job-status')?.textContent ?? '', /执行中/)
    assert.ok(panel.querySelector('.roundtable-job-status .task-status-spinner'))
    snapshot.live_assignments = []
    await refresh()
    assert.ok(!panel.querySelector('.roundtable-job-status'))
    snapshot.members.unshift({ id: 'disabled', name: '接口核验', role: 'review', prompt: '', version: 1, enabled: false })
    snapshot.topic!.assignments!.push(
      { agent_id: 'disabled', task: '核对接口', cancelled: true },
      { agent_id: 'removed', task: '核对构建', cancelled: true },
    )
    snapshot.topic!.departed_member_names = { removed: '原架构师' }
    await refresh()
    const cardNames = () => [...panel.querySelectorAll('.roundtable-board-card > strong')].map(el => el.textContent)
    assert.deepEqual(cardNames(), ['产品规划', '接口核验', '原架构师'])
    assert.deepEqual([...panel.querySelectorAll('.roundtable-board-card strong s')].map(el => el.textContent), ['接口核验', '原架构师'])
    snapshot.topic!.goal = '交付移动客户端'
    snapshot.topic!.summary = '功能已核对'
    snapshot.topic!.goal_complete = true
    await refresh()
    assert.match(panel.textContent ?? '', /交付移动客户端/)
    assert.equal(panel.querySelector('.roundtable-board-result') === null, true)
    snapshot.topic!.entries.push({ id: 'reviewed', kind: 'suggestion', agent_id: 'product', round_id: 'r1', work_key: 'review', content: '复核完成' })
    await refresh()
    assert.match(panel.textContent ?? '', /完成总结功能已核对/)
    assert.ok(panel.querySelector('.roundtable-board-shared + .roundtable-board-result + .roundtable-board-section'))
    snapshot.active_round_ids = ['side-round']
    await refresh()
    assert.equal(panel.querySelector('.roundtable-board-result') === null, true)
    assert.doesNotMatch(panel.textContent ?? '', /功能已核对/)
    snapshot.active_round_ids = []
    snapshot.paused = false
    snapshot.rounds[0].status = 'partial'
    snapshot.last_finished_round_id = snapshot.rounds[0].id
    const oldTask = snapshot.topic!.assignments![2]
    oldTask.issue = { round_id: snapshot.rounds[0].id, reason: 'interrupted' }
    await refresh()
    assert.doesNotMatch(container.textContent ?? '', /本轮未完成/)
    assert.match(container.querySelector('.assistant-chat-error')?.textContent ?? '', /产品规划/)
    oldTask.resolved_by_reassignment = true
    await refresh()
    assert.doesNotMatch(container.textContent ?? '', /本轮未完成/)
    snapshot.topic!.assignments![0].issue = { round_id: snapshot.rounds[0].id, reason: 'failed' }
    await refresh()
    assert.doesNotMatch(container.textContent ?? '', /本轮未完成/)
  } finally {
    await act(async () => root.unmount())
    globalThis.fetch = originalFetch
    await window.happyDOM.close()
  }
})

test('mobile Gateway and WebRTC can choose a roundtable and list existing roundtables', async () => {
  const { window } = installDomEnvironment()
  window.happyDOM.setWindowSize({ width: 390, height: 844 })
  const project = { id: 'remote-mobile-project', name: 'Project', path: '/project', workflows: [], type: 'local' as const }
  useProjectStore.setState({ projects: [project], activeProject: project })
  const originalFetch = globalThis.fetch
  const listRequests: URL[] = []
  const unexpectedCreateRequests: string[] = []
  globalThis.fetch = async (input, init) => {
    if (init?.method === 'POST') unexpectedCreateRequests.push(String(input))
    listRequests.push(new URL(String(input), 'http://localhost'))
    return Response.json({ sessions: [{ id: 'mobile-roundtable', project_id: project.id, kind: 'roundtable' }] })
  }
  function NewButton() {
    const { chooseSessionType, sessionTypeProject, cancelSessionType } = useSidebarSessionActions()
    return <>
      <button onClick={() => chooseSessionType(project)}>New</button>
      {sessionTypeProject && <button onClick={cancelSessionType}>Choose type</button>}
    </>
  }
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  try {
    await act(async () => root.render(<MemoryRouter><I18nProvider><NewButton /></I18nProvider></MemoryRouter>))
    for (const base of ['/workspace/device', '/p2p/device']) {
      window.happyDOM.setURL(`https://workstep.test${base}/chat`)
      await act(async () => container.querySelector('button')!.click())
      const chooser = [...container.querySelectorAll('button')].find(button => button.textContent === 'Choose type')
      assert.ok(chooser)
      await act(async () => chooser.click())
      await useChatListStore.getState().fetchSessions(project.id, true)
      assert.equal(listRequests.at(-1)?.searchParams.get('include_roundtable'), 'true')
      assert.equal(useChatListStore.getState().sessionsByProject[project.id]?.[0]?.kind, 'roundtable')
    }
    assert.deepEqual(unexpectedCreateRequests, [])
  } finally {
    await act(async () => root.unmount())
    globalThis.fetch = originalFetch
    await window.happyDOM.close()
  }
})

test('roundtable deep link uses its own history and routes host, member and pending drafts', async () => {
  const { window } = installDomEnvironment()
  const historyDescriptor = Object.getOwnPropertyDescriptor(globalThis, 'history')
  Object.defineProperty(globalThis, 'history', { configurable: true, value: window.history })
  useLocaleStore.getState().setLocale('zh-CN')
  useUserSettingsStore.setState({ userName: '陈晨' })
  window.happyDOM.setWindowSize({ width: 1280, height: 900 })
  const project = { id: 'project-r', name: 'Roundtable project', path: '/project-r', workflows: [], type: 'local' as const }
  useProjectStore.setState({ projects: [project], activeProject: project })
  useChatListStore.setState({ sessionsByProject: {}, listLoadingByProject: {}, listErrorByProject: {} })
  const snapshot: RoundtableSnapshot = {
    session_id: 'table-a', title: '归档方案', paused: false, resume_from_round_id: 'partial-round',
    members: [
      { id: 'host', name: '主持人', role: 'host', prompt: '', version: 0 },
      { id: 'dev', name: '研发', role: 'engineering', prompt: '', version: 0, model: 'demo' },
      { id: 'review', name: '评审', role: 'expert', prompt: '', version: 0, model: 'review-model' },
      { id: 'new', name: '新成员', role: 'product', prompt: '', version: 0 },
    ],
    messages: [
      { id: 'hello', role: 'assistant', status: 'succeeded', content: '你想讨论什么问题？', author_name: '主持人', agent_id: 'host' },
      { id: 'request', role: 'user', status: 'succeeded', content: '核对恢复规则', author_name: '陈晨', created_at: '2026-11-30T12:34:00Z' },
      { id: 'old-dev', role: 'assistant', status: 'succeeded', content: '旧回复', author_name: '研发', agent_id: 'dev' },
      { id: 'opinion', role: 'assistant', status: 'succeeded', content: '保留历史', author_name: '研发', agent_id: 'dev',
        target_user_name: '陈晨', engine: 'tau', model: 'demo', event_detail: { available: true } },
      { id: 'followup', role: 'assistant', status: 'succeeded', content: '请核对客户端', author_name: '测试', agent_id: 'qa', target_agent_id: 'dev',
        references: [{ name: '测试', agent_id: 'qa', message_id: 'qa-previous' }] },
      { id: 'stopped', role: 'assistant', status: 'stopped', content: '', author_name: '协调', agent_id: 'host',
        started_at: '2026-11-30T12:34:00Z', ended_at: '2026-11-30T12:34:02Z' },
    ],
    topic: { id: 't1', title: '归档会话', entries: [
      { id: 'note', kind: 'suggestion', content: '保留历史', agent_id: 'dev', source_ids: ['opinion'] },
    ] },
    latest_message_by_member: { dev: 'opinion', review: 'older-review' },
    rounds: [
      { id: 'partial-round', status: 'partial', message_id: 'first-request' },
      { id: 'r1', status: 'succeeded', message_id: 'request', target_agent_id: 'dev' },
    ],
    drafts: [{ id: 'draft-dev', content: '检查恢复入口', target_agent_id: 'dev' }],
  }
  const posts: Array<{ key: string | null; body: Record<string, unknown> }> = []
  const originalFetch = globalThis.fetch
  let resumeSource: string | undefined
  let listOptIn = false
  let processRequests = 0
  const draftChanges: Array<{ action: string; target_agent_id: string; ids: string[] }> = []
  let ordinaryDraftRequests = 0
  globalThis.fetch = async (input, init) => {
    const url = new URL(String(input), 'http://localhost')
    if (url.pathname === '/api/assistant/list') return Response.json({ assistants: [{ name: 'chat_session', configured: {}, resolved: {},
      available_engines: [{ id: 'tau', name: 'Tau', installed: true, enabled: true, verified: true, configured: true, supports_coordinator: true }],
    }] })
    if (url.pathname === '/api/pending-message-inserts') ordinaryDraftRequests++
    if (url.pathname === '/api/chat-sessions/quick-buttons') return Response.json({
      buttons: [{ id: 'scope', label: '补充验收范围', prompt: '请补充验收范围。' }],
    })
    if (url.pathname.startsWith('/api/project-actions/')) return Response.json({ runs: [], active_action_ids: [] })
    if (url.pathname === '/api/chat-sessions') {
      listOptIn ||= url.searchParams.get('include_roundtable') === 'true'
      return Response.json({ sessions: [{ id: 'table-a', project_id: project.id, title: snapshot.title, kind: 'roundtable' }] })
    }
    if (url.pathname === '/api/chat-sessions/table-a/messages/older-review') return Response.json({
      id: 'older-review', role: 'assistant', status: 'succeeded', content: '较早的评审回复', author_name: '评审', author_id: 'review',
    })
    if (url.pathname === '/api/chat-sessions/table-a/messages/opinion/events') {
      processRequests++
      return Response.json({
        complete: true, next_cursor: null,
        events: [{ type: 'REASONING_MESSAGE_CHUNK', delta: '正在核对已归档的记录' }],
      })
    }
    if (url.pathname.endsWith('/roundtable/resume')) {
      resumeSource = JSON.parse(String(init?.body)).from_round_id
      snapshot.resume_from_round_id = null
      snapshot.last_finished_round_id = 'queued-failure'
      snapshot.rounds.push(
        { id: 'queued-failure', status: 'failed', message_id: 'later-request', error: 'Engine not installed or currently unavailable' },
        { id: 'priority-retry', status: 'succeeded', message_id: 'first-request' },
      )
      return Response.json(snapshot)
    }
    if (url.pathname === '/api/chat-sessions/table-a/roundtable') return Response.json(snapshot)
    if (url.pathname.endsWith('/roundtable/drafts/batch')) {
      const body = JSON.parse(String(init?.body))
      draftChanges.push(body)
      if (body.action === 'clear') snapshot.drafts = snapshot.drafts.filter(item => !body.ids.includes(item.id))
      else snapshot.drafts.sort((a, b) => body.ids.indexOf(a.id) - body.ids.indexOf(b.id))
      return Response.json({ updated: true })
    }
    if (url.pathname.endsWith('/roundtable/drafts/auto-insert') && init?.method === 'PATCH') {
      const body = JSON.parse(String(init.body))
      if (body.content === '保存失败的补充') return Response.json({ detail: 'Save failed' }, { status: 503 })
      const draft = snapshot.drafts.find(item => item.id === 'auto-insert')!
      draft.content = body.content
      return Response.json(draft)
    }
    if (url.pathname.endsWith('/roundtable/messages') || url.pathname.endsWith('/roundtable/messages/text')) {
      const body = url.pathname.endsWith('/text')
        ? { ...Object.fromEntries(url.searchParams), content: String(init?.body), immediate: true }
        : JSON.parse(String(init?.body))
      posts.push({ key: new Headers(init?.headers).get('Idempotency-Key'), body })
      if (body.content === '阶段切换时发送' && snapshot.active_agent_id === 'dev') {
        snapshot.active_agent_id = 'host'
        snapshot.active_stage = 'summary'
        snapshot.active_message = { id: 'host-summary', role: 'assistant', agent_id: 'host', status: 'running', content: '' }
        return Response.json({ detail: 'Roundtable active message changed' }, { status: 409 })
      }
      if (body.immediate && body.content === '\n    也要核对移动端\n ') {
        snapshot.messages.push({ id: 'live-user', content: body.content, role: 'user', target_agent_id: 'dev' })
        return Response.json({ draft_id: 'live-user', pending_for_message_id: 'dev-execution' })
      }
      if (body.draft_id === 'auto-insert') {
        snapshot.drafts.find(item => item.id === body.draft_id)!.processing = true
        return Response.json({ message_id: body.draft_id, round_id: 'r2', status: 'queued' })
      }
      if (body.draft_id) snapshot.drafts = snapshot.drafts.filter(draft => draft.id !== body.draft_id)
      return Response.json({ message_id: 'message-2', round_id: 'round-2' })
    }
    if (url.pathname === '/api/chat-sessions/table-a') assert.fail('An ordinary chat must not hydrate a roundtable')
    return Response.json({ providers: [], assistants: [] })
  }

  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const button = (label: string, within: ParentNode = container) => {
    const node = [...within.querySelectorAll<HTMLButtonElement>('button')].find(item =>
      item.textContent?.trim() === label || item.getAttribute('aria-label') === label)
    assert.ok(node, `${label}: ${container.textContent}`)
    return node
  }
  const enter = async (text: string) => {
    const textarea = container.querySelector('textarea')!
    await act(async () => {
      Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value')!.set!.call(textarea, text)
      textarea.dispatchEvent(new window.Event('input', { bubbles: true }))
    })
  }
  try {
    await act(async () => {
      root.render(<MemoryRouter initialEntries={['/chat?project=Roundtable%20project&session=table-a']}>
        <I18nProvider><ChatWorkspace /></I18nProvider>
      </MemoryRouter>)
    })
    for (let attempt = 0; !container.querySelector('.roundtable-member-row') && attempt < 10; attempt++) {
      await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)) })
    }
    assert.equal(listOptIn, true)
    const toolbar = container.querySelector('.roundtable-toolbar')!
    assert.equal(toolbar.textContent?.includes('空闲'), false)
    assert.doesNotMatch(container.textContent ?? '', /本轮未完成/)
    await act(async () => button('继续', toolbar).click())
    assert.equal(resumeSource, 'partial-round')
    assert.equal(container.querySelector('.assistant-chat-error')?.textContent, 'Engine not installed or currently unavailable')
    assert.equal(Boolean(toolbar.querySelector('[aria-label="继续"]')), false)
    assert.ok(button('重置全桌上下文', toolbar).querySelector('svg.lucide-eraser'))
    await act(async () => button('重置全桌上下文', toolbar).click())
    const resetDialog = container.querySelector('[role="dialog"][aria-label="重置全桌上下文"]')!
    assert.ok(button('取消', resetDialog))
    await act(async () => button('取消', resetDialog).click())
    assert.equal(button('消息').getAttribute('aria-selected'), 'true')
    await act(async () => button('看板').click())
    assert.equal(container.querySelector('.roundtable-topic h2')?.textContent, '归档会话')
    const titleBar = container.querySelector('.conversation-title-actions')!
    for (const label of ['复制对话链接', '新建对话', '对话窗口', '查看归档', '打开目录', 'Git', '设置']) {
      assert.ok(button(label, titleBar), label)
    }
    await act(async () => button('新建对话', titleBar).click())
    const dialog = container.querySelector('[role="dialog"][aria-label="新建对话"]')!
    assert.ok(button('普通对话', dialog))
    assert.ok(button('圆桌会话', dialog))
    await act(async () => button('关闭', dialog).click())
    assert.match(container.querySelector('.roundtable-board-panel')?.textContent ?? '', /保留历史/)
    await act(async () => button('消息').click())
    assert.equal(button('消息').getAttribute('aria-selected'), 'true')
    assert.equal(container.querySelector('[data-message-id="opinion"] svg.robot-avatar--shape')?.getAttribute('data-state'), 'done')
    assert.equal(container.querySelector('[data-message-id="opinion"] .roundtable-message-sender')?.textContent, '研发')
    assert.equal(container.querySelector('[data-message-id="request"] .task-message-target-tag')?.textContent, '@研发')
    assert.equal(Boolean(container.querySelector('[data-message-id="opinion"] .task-message-target-tag')), false)
    const reply = container.querySelector('[data-message-id="opinion"]')!
    const trace = reply.querySelector<HTMLElement>('.process-trace-session-summary')!
    assert.equal(trace.getAttribute('aria-expanded'), 'false')
    assert.equal(processRequests, 0)
    await act(async () => trace.click())
    assert.equal(processRequests, 1)
    assert.match(reply.querySelector('.process-trace-body')?.textContent ?? '', /正在核对已归档的记录/)
    assert.doesNotMatch(reply.querySelector('.chat-bubble')?.textContent ?? '', /正在核对已归档的记录/)
    assert.match(reply.textContent ?? '', /Tau.*demo/)
    const followup = container.querySelector('[data-message-id="followup"]')!
    const mention = followup.querySelector('.roundtable-message-mention')!
    assert.equal(mention.textContent, '@研发')
    assert.equal(Boolean(followup.querySelector('.task-message-target-tag, .roundtable-reference-link')), false)
    assert.equal(Boolean(mention.compareDocumentPosition(followup.querySelector('.chat-bubble')!) & window.Node.DOCUMENT_POSITION_FOLLOWING), true)
    const request = container.querySelector('[data-message-id="request"]')!
    const avatar = request.querySelector<HTMLElement>('.chat-message-avatar-anchor')!
    assert.equal(avatar.textContent, '我')
    await act(async () => avatar.click())
    assert.equal(avatar.querySelector('[role="tooltip"]')?.textContent, '陈晨')
    assert.match(request.textContent ?? '', /\d{2}:\d{2}:\d{2}/)
    assert.equal(Boolean(request.querySelector('.chat-bubble .task-message-target-tag')), false)
    assert.equal(Boolean(container.querySelector('[data-message-id="followup"].chat-message-row')), true)
    assert.equal(Boolean(container.querySelector('[data-message-id="hello"]')), false)
    assert.equal(container.querySelectorAll('.task-chat-history-scroll .task-conversation-content .chat-message-row').length, 5)
    assert.match(container.querySelector('[data-message-id="stopped"]')?.textContent ?? '', /已停止/)
    assert.equal(ordinaryDraftRequests, 0)
    assert.equal(container.textContent?.includes('主持人'), false)
    assert.ok(button('协调', container.querySelector('.roundtable-recipients')!))
    const aside = container.querySelector('.roundtable-history-aside')!
    assert.equal(aside.querySelector('.roundtable-member-section h3')?.textContent, '成员 4')
    const seats = [...aside.querySelectorAll<HTMLButtonElement>('.roundtable-member-list button.roundtable-member-row')]
    assert.deepEqual(seats.map(seat => seat.querySelector('.roundtable-member-name')?.textContent), ['协调', '研发', '评审', '新成员'])
    assert.ok(seats.every(seat => seat.querySelector('.roundtable-role-avatar') && seat.tabIndex === 0))
    assert.equal(aside.querySelectorAll('.roundtable-member-list .roundtable-member-settings').length, seats.length)
    assert.equal(aside.querySelector('.roundtable-aside-board .roundtable-topic h2')?.textContent, '归档会话')
    assert.equal(aside.firstElementChild?.className, 'roundtable-aside-board')
    assert.equal(aside.firstElementChild?.nextElementSibling?.className, 'roundtable-board-divider')
    assert.equal(aside.lastElementChild?.className, 'roundtable-member-section')
    assert.equal(container.querySelector('.roundtable-toolbar [aria-label="成员"]') !== null, false)
    assert.equal(Boolean(button('研发', aside).querySelector('.roundtable-role-avatar[data-role="engineering"] svg')), true)
    await act(async () => button('成员', container.querySelector('.roundtable-toolbar')!).click())
    assert.equal(aside.getAttribute('data-expanded'), 'true')
    await act(async () => button('新成员', aside).click())
    assert.equal(button('新成员', aside).getAttribute('aria-pressed'), 'true')
    await act(async () => button('评审', aside).click())
    assert.equal(document.activeElement?.getAttribute('data-message-id'), 'older-review')
    assert.equal(aside.getAttribute('data-expanded'), 'true')
    await act(async () => button('看板').click())
    assert.equal(aside.querySelectorAll('.roundtable-member-list .roundtable-member-settings').length, seats.length)
    const reviewSeat = button('评审', aside)
    const settingsButton = aside.querySelector<HTMLButtonElement>('button[aria-label="评审 · 设置"]')!
    await act(async () => settingsButton.click())
    const directSettings = document.querySelector('[role="dialog"][aria-label="评审"]')!
    assert.equal(Boolean(directSettings), true)
    await act(async () => button('关闭', directSettings).click())
    const memberMenu = () => document.querySelector('[role="menu"][aria-label="评审"]')
    assert.equal(reviewSeat.getAttribute('aria-haspopup'), 'menu')
    await act(async () => reviewSeat.dispatchEvent(new window.MouseEvent('contextmenu', { bubbles: true, button: 2 })))
    assert.equal(Boolean(memberMenu()), true)
    assert.equal(Boolean(document.querySelector('[role="dialog"][aria-label="评审"]')), false)
    await act(async () => button('设置', memberMenu()!).click())
    const reviewDialog = () => document.querySelector('[role="dialog"][aria-label="评审"]')!
    assert.equal(Boolean(reviewDialog()), true)
    await act(async () => button('模型设置', reviewDialog()).click())
    assert.equal(Boolean(reviewDialog()), false)
    assert.equal(Boolean(container.querySelector('.chat-input-config-anchor [aria-label="引擎与模型设置"]')), true)
    assert.equal(container.querySelector('.chat-input-config-model')?.textContent, 'review-model')
    assert.equal(button('评审', container.querySelector('.roundtable-recipients')!).getAttribute('aria-pressed'), 'true')
    await act(async () => container.querySelector<HTMLButtonElement>('.chat-input-pill[data-kind="config"]')!.click())
    await act(async () => button('协调', container.querySelector('.roundtable-recipients')!).click())
    assert.equal(button('看板').getAttribute('aria-selected'), 'true')
    await act(async () => window.happyDOM.setWindowSize({ width: 390, height: 844 }))
    await act(async () => button('成员', container.querySelector('.roundtable-toolbar')!).click())
    assert.equal(aside.getAttribute('data-expanded'), 'true')
    assert.equal(aside.querySelectorAll('.roundtable-member-list .roundtable-member-settings').length, seats.length)
    const touch = (type: string, x = 10) => reviewSeat.dispatchEvent(new window.PointerEvent(type, {
      bubbles: true, pointerType: 'touch', pointerId: 1, isPrimary: true, button: 0, clientX: x, clientY: 10,
    }))
    await act(async () => {
      touch('pointerdown')
      touch('pointermove', 30)
      await new Promise(resolve => setTimeout(resolve, 550))
    })
    assert.equal(Boolean(memberMenu()), false)
    await act(async () => {
      touch('pointerdown')
      await new Promise(resolve => setTimeout(resolve, 550))
    })
    assert.equal(Boolean(memberMenu()), true)
    await act(async () => {
      touch('pointerup')
      reviewSeat.dispatchEvent(new window.MouseEvent('click', { bubbles: true, detail: 1 }))
    })
    assert.equal(button('看板').getAttribute('aria-selected'), 'true')
    await act(async () => button('设置', memberMenu()!).click())
    assert.equal(document.querySelector('[role="dialog"][aria-label="评审"]') !== null, true)
    assert.equal(button('看板').getAttribute('aria-selected'), 'true')
    await act(async () => document.querySelector<HTMLButtonElement>('[role="dialog"] button[aria-label="关闭"]')!.click())
    await act(async () => reviewSeat.click())
    assert.equal(button('消息').getAttribute('aria-selected'), 'true')
    assert.equal(document.activeElement?.getAttribute('data-message-id'), 'older-review')
    await act(async () => window.happyDOM.setWindowSize({ width: 1280, height: 900 }))
    await act(async () => button('消息').click())
    await act(async () => button('成员', container.querySelector('.roundtable-toolbar')!).click())
    await act(async () => button('研发', aside).click())
    assert.equal(document.activeElement?.getAttribute('data-message-id'), 'opinion')
    const recipients = container.querySelector('.roundtable-recipients')!
    const quickBar = button('补充验收范围').closest('.quick-prompt-overflow')!
    assert.equal(Boolean(quickBar.compareDocumentPosition(recipients) & window.Node.DOCUMENT_POSITION_FOLLOWING), true)
    assert.equal(button('协调', recipients).getAttribute('aria-pressed'), 'true')
    await act(async () => button('补充验收范围').click())
    assert.equal(container.querySelector('textarea')?.value, '请补充验收范围。')
    await enter('  {\n    "任务": "开始协调"\n  }\n ')
    await act(async () => button('发送').click())
    assert.deepEqual(posts[0]?.body, { content: '  {\n    "任务": "开始协调"\n  }\n ', project_id: project.id, immediate: true })
    assert.ok(posts[0]?.key)
    await act(async () => button('研发', container.querySelector('.roundtable-recipients')!).click())
    await enter('\n    复核也在此表\n  ')
    await act(async () => button('发送', container.querySelector('.chat-input-root')!).click())
    assert.deepEqual(posts[1]?.body, { content: '\n    复核也在此表\n  ', target_agent_id: 'dev', project_id: project.id, immediate: true })
    await act(async () => button('发送', container.querySelector('.pending-insert-panel')!).click())
    assert.deepEqual(posts[2], { key: 'draft-dev', body: { draft_id: 'draft-dev', project_id: project.id } })
    assert.equal(container.textContent?.includes('检查恢复入口'), false)
    snapshot.active_round_id = 'r2'
    snapshot.active_agent_id = 'dev'
    snapshot.active_message = { id: 'dev-execution', role: 'assistant', agent_id: 'dev', content: '', status: 'running', round_id: 'r2' }
    await act(async () => { refreshRoundtable(project.id, 'table-a') })
    assert.equal(container.textContent?.includes('存为待插入'), false)
    await enter('\n    也要核对移动端\n ')
    await act(async () => button('发送').click())
    assert.deepEqual(posts[3]?.body, { project_id: project.id, content: '\n    也要核对移动端\n ', target_agent_id: 'dev', immediate: true })
    assert.equal(container.querySelector('.pending-insert-panel') === null, true)
    assert.match(container.textContent ?? '', /也要核对移动端/)
    snapshot.drafts.push({ id: 'auto-insert', content: '待确认的旧草稿', target_agent_id: 'dev', pending_round_id: 'r2' })
    await act(async () => { refreshRoundtable(project.id, 'table-a') })
    const panel = container.querySelector('.pending-insert-panel')!
    assert.ok(button('发送', panel))
    await act(async () => panel.querySelector<HTMLButtonElement>('button[title="编辑这条插入消息"]')!.click())
    await enter('保存失败的补充')
    await act(async () => button('保存', panel).click())
    assert.equal(panel.querySelector('textarea')?.value, '保存失败的补充')
    await enter('核对 Android 和 iOS')
    await act(async () => button('保存', panel).click())
    assert.match(panel.textContent ?? '', /核对 Android 和 iOS/)
    await act(async () => button('发送', panel).click())
    assert.deepEqual(posts[4], { key: 'auto-insert', body: { draft_id: 'auto-insert', project_id: project.id } })
    assert.equal(button('发送', panel).disabled, true)
    assert.equal(panel.querySelector<HTMLButtonElement>('button[title="编辑这条插入消息"]')?.disabled, true)
    snapshot.drafts[0].processing = false
    snapshot.drafts[0].delivery_unconfirmed = true
    await act(async () => { refreshRoundtable(project.id, 'table-a') })
    assert.match(panel.textContent ?? '', /投递结果待确认/)
    snapshot.drafts = []
    await act(async () => { refreshRoundtable(project.id, 'table-a') })
    assert.equal(Boolean(container.querySelector('.pending-insert-panel')), false)
    await enter('请检查设计')
    await act(async () => reviewSeat.dispatchEvent(new window.MouseEvent('contextmenu', { bubbles: true, button: 2 })))
    await act(async () => button('设置', memberMenu()!).click())
    await act(async () => button('点名成员', reviewDialog()).click())
    assert.equal(Boolean(reviewDialog()), false)
    assert.equal(posts.length, 5)
    assert.equal(container.querySelector('textarea')?.value, '请检查设计')
    assert.equal(Boolean(container.querySelector('.pending-insert-panel')), false)
    await act(async () => button('发送').click())
    assert.deepEqual(posts[5]?.body, { project_id: project.id, content: '请检查设计', target_agent_id: 'review', immediate: true })
    await act(async () => button('研发', container.querySelector('.roundtable-recipients')!).click())
    await enter('阶段切换时发送')
    const composer = container.querySelector('.chat-input-root')!
    await act(async () => button('发送', composer).click())
    assert.equal(composer.querySelector('textarea')?.value, '阶段切换时发送')
    assert.doesNotMatch(toolbar.textContent ?? '', /汇总反馈/)
    assert.ok(container.querySelector('.roundtable-member-row[aria-label="协调"] .spinner'))
    await act(async () => button('发送', composer).click())
    assert.equal(posts[6]?.key, posts[7]?.key)
    assert.deepEqual(posts[7]?.body, { project_id: project.id, content: '阶段切换时发送', target_agent_id: 'dev', immediate: true })

    snapshot.drafts = [
      { id: 'a', content: '第一条', target_agent_id: 'dev' },
      { id: 'b', content: '第二条', target_agent_id: 'dev' },
      { id: 'c', content: '评审的补充', target_agent_id: 'review' },
    ]
    await act(async () => { refreshRoundtable(project.id, 'table-a') })
    const bulk = container.querySelector('.pending-insert-panel')!
    const grip = bulk.querySelector<HTMLButtonElement>('.pending-insert-grip')!
    await act(async () => grip.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true })))
    assert.deepEqual(draftChanges[0], { action: 'reorder', target_agent_id: 'dev', project_id: project.id, ids: ['b', 'a'] })
    await act(async () => bulk.querySelector<HTMLButtonElement>('.pending-insert-footer .pending-insert-button--primary')!.click())
    assert.deepEqual(posts.at(-1)?.body, { draft_ids: ['b', 'a'], target_agent_id: 'dev', project_id: project.id })
    await act(async () => bulk.querySelector<HTMLButtonElement>('.pending-insert-footer .pending-insert-button--outline')!.click())
    assert.deepEqual(draftChanges[1], { action: 'clear', target_agent_id: 'dev', project_id: project.id, ids: ['b', 'a'] })
    assert.deepEqual(snapshot.drafts.map(draft => draft.id), ['c'])

    await act(async () => window.happyDOM.setWindowSize({ width: 390, height: 844 }))
    assert.equal(request.querySelector('.chat-message-avatar')?.textContent, '陈晨')
    assert.equal(container.querySelector('[data-message-id="stopped"] svg.robot-avatar--shape')?.getAttribute('data-state'), 'stopped')
  } finally {
    await act(async () => root.unmount())
    globalThis.fetch = originalFetch
    if (historyDescriptor) Object.defineProperty(globalThis, 'history', historyDescriptor)
    else Reflect.deleteProperty(globalThis, 'history')
    await window.happyDOM.close()
  }
})


test('member list keeps the coordinator first and shows each member’s configuration', async () => {
  const { window } = installDomEnvironment()
  useLocaleStore.getState().setLocale('zh-CN')
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const people = Array.from({ length: 12 }, (_, i) => ({
    id: String(i), name: `成员 ${i}`, role: i === 0 ? 'host' : '核对客户端接口', prompt: '', version: 0,
    engine: i === 1 ? 'codex' : undefined, model: i === 1 ? 'client-model' : undefined,
    thinking_effort: i === 1 ? 'high' : undefined,
  }))
  try {
    for (const count of [1, 5, 8, 12, 3]) {
      const members = people.slice(0, count).reverse()
      await act(async () => root.render(<I18nProvider><RoundtableHistoryAside id="seating" expanded
        members={members} coordinator="协调" latestMessageByMember={new Map()}
        onLocate={() => {}} onSettings={() => {}} /></I18nProvider>))
      assert.equal(container.querySelector('.roundtable-member-count')?.textContent, String(count))
      const rows = [...container.querySelectorAll<HTMLButtonElement>('.roundtable-member-list .roundtable-member-branch:not([data-phase="exit"]) .roundtable-member-row')]
      assert.deepEqual(rows.map(row => row.querySelector('.roundtable-member-name')?.textContent),
        ['协调', ...members.filter(person => person.role !== 'host').map(person => person.name)])
      assert.equal(rows[0].querySelector('.roundtable-member-model')?.textContent, '默认')
      assert.match(rows[0].querySelector('.roundtable-member-config')!.textContent!, / · 默认$/)
      if (count > 1) {
        const configured = rows.at(-1)!
        assert.equal(configured.querySelector('.roundtable-member-note')?.textContent, '核对客户端接口')
        assert.match(configured.querySelector('.roundtable-member-engine')?.textContent ?? '', /Codex/)
        assert.match(configured.querySelector('.roundtable-member-config')!.textContent!, /client-model · 高$/)
      }
    }
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('roundtable seats show live execution without pending delivery counts', async () => {
  const { window } = installDomEnvironment()
  useLocaleStore.getState().setLocale('zh-CN')
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const originalFetch = globalThis.fetch
  const snapshot: RoundtableSnapshot = {
    session_id: 'queue-status', active_round_id: 'active', paused: false, topic: null, messages: [], drafts: [],
    members: [
      { id: 'host', name: '协调', role: 'host', prompt: '', version: 0 },
      { id: 'developer', name: '客户端开发', role: 'engineering', prompt: '', version: 0 },
    ],
    active_message: { id: 'working', role: 'assistant', status: 'running', agent_id: 'developer', content: '', round_id: 'active' },
    rounds: [
      { id: 'active', status: 'running', target_agent_id: 'developer', message_id: 'request-1' },
      { id: 'waiting-host', status: 'queued', target_agent_id: 'host', message_id: 'request-2' },
      { id: 'waiting-member', status: 'queued', target_agent_id: 'developer', message_id: 'request-3' },
    ],
  }
  globalThis.fetch = async input => new URL(String(input), 'http://localhost').pathname.endsWith('/roundtable')
    ? Response.json(snapshot) : Response.json({ buttons: [], runs: [], active_action_ids: [], assistants: [], providers: [] })
  try {
    await act(async () => root.render(<MemoryRouter><I18nProvider>
      <RoundtableChat sessionId="queue-status" projectId="fixture" readOnly />
    </I18nProvider></MemoryRouter>))
    const rows = [...container.querySelectorAll<HTMLButtonElement>('.roundtable-member-row')]
    assert.doesNotMatch(rows.map(row => row.textContent).join(' '), /排队/)
    assert.equal(Boolean(rows[1].querySelector('.roundtable-member-progress')), true)
    assert.equal(Boolean(container.querySelector('.roundtable-chat .roundtable-muted[role="status"]')), false)
  } finally {
    await act(async () => root.unmount())
    globalThis.fetch = originalFetch
    await window.happyDOM.close()
  }
})

test('disabled members stay in settings but cannot be selected for new messages', async () => {
  const { window } = installDomEnvironment()
  useLocaleStore.getState().setLocale('zh-CN')
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const originalFetch = globalThis.fetch
  const updates: Array<Record<string, unknown>> = []
  const snapshot: RoundtableSnapshot = {
    session_id: 'disabled-members', paused: false, topic: null, messages: [], drafts: [], rounds: [],
    members: [
      { id: 'host', name: '协调', role: 'host', prompt: '', version: 0, enabled: false },
      { id: 'active', name: '客户端开发', role: 'engineering', prompt: '', version: 0, enabled: true },
      { id: 'disabled', name: '接口核验', role: 'review', prompt: '', version: 0, enabled: false },
    ],
  }
  globalThis.fetch = async (input, init) => {
    const url = new URL(String(input), 'http://localhost')
    if (url.pathname.endsWith('/roundtable')) return Response.json(snapshot)
    if (url.pathname.endsWith('/members/disabled') && init?.method === 'PATCH') {
      const body = JSON.parse(String(init.body)) as Record<string, unknown>
      updates.push(body)
      snapshot.members[2] = { ...snapshot.members[2], enabled: Boolean(body.enabled), version: 1 }
      return Response.json(snapshot)
    }
    return Response.json({ buttons: [], runs: [], active_action_ids: [], assistants: [], providers: [] })
  }
  try {
    await act(async () => root.render(<MemoryRouter><I18nProvider>
      <RoundtableChat sessionId="disabled-members" projectId="fixture" />
    </I18nProvider></MemoryRouter>))
    const recipients = container.querySelector('.roundtable-recipients')!
    assert.deepEqual([...recipients.querySelectorAll('button')].map(item => item.textContent?.trim()), ['客户端开发'])
    assert.equal(recipients.querySelector('button')?.getAttribute('aria-pressed'), 'true')
    assert.equal(Boolean(container.querySelector('.chat-input-toolbar button[aria-label="点名成员"]')), false)
    const aside = container.querySelector('.roundtable-history-aside')!
    const memberOrder = () => [...aside.querySelectorAll('.roundtable-member-row')].map(row => row.getAttribute('aria-label'))
    assert.deepEqual(memberOrder(), ['客户端开发', '协调', '接口核验'])
    await act(async () => aside.querySelector<HTMLButtonElement>('[aria-label="接口核验 · 设置"]')!.click())
    const dialog = document.querySelector('[role="dialog"][aria-label="接口核验"]')!
    assert.equal(Boolean(dialog.querySelector('button[aria-label="点名成员"]')), false)
    const toggle = dialog.querySelector<HTMLButtonElement>('[role="switch"]')!
    assert.equal(toggle.getAttribute('aria-checked'), 'false')
    await act(async () => toggle.click())
    await act(async () => [...dialog.querySelectorAll<HTMLButtonElement>('button')].find(item => item.textContent === '保存')!.click())
    assert.equal(updates[0].enabled, true)
    assert.deepEqual(memberOrder(), ['客户端开发', '接口核验', '协调'])
    assert.deepEqual([...recipients.querySelectorAll('button')].map(item => item.textContent?.trim()), ['客户端开发', '接口核验'])
  } finally {
    await act(async () => root.unmount())
    globalThis.fetch = originalFetch
    await window.happyDOM.close()
  }
})

test('member list animates arrivals and departures', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const host = { id: 'host', name: '协调', role: 'host', prompt: '', version: 0 }
  const newcomer = { id: 'new', name: '客户端开发', role: 'engineering', prompt: '', version: 0 }
  const view = (members: RoundtableSnapshot['members']) => <I18nProvider><RoundtableHistoryAside
    id="animated-members" expanded members={members} coordinator="协调" latestMessageByMember={new Map()}
    onLocate={() => {}} onSettings={() => {}} /></I18nProvider>
  try {
    await act(async () => root.render(view([host])))
    await act(async () => root.render(view([host, newcomer])))
    assert.equal(container.querySelector('[data-member-id="new"]')?.getAttribute('data-phase'), 'enter')
    await act(async () => root.render(view([host])))
    assert.equal(container.querySelector('[data-member-id="new"]')?.getAttribute('data-phase'), 'exit')
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 260)) })
    assert.equal(Boolean(container.querySelector('[data-member-id="new"]')), false)
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('roundtable history divider widens the aside, preserves message space, and remembers its width', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  Object.defineProperty(container, 'clientWidth', { value: 950 })
  const root = createRoot(container)
  const view = (id: string) => <I18nProvider><RoundtableHistoryAside key={id} id={id} expanded={false}
    members={[]} coordinator="协调" latestMessageByMember={new Map()}
    onLocate={() => {}} onSettings={() => {}} /></I18nProvider>
  const separator = () => container.querySelector<HTMLDivElement>('[role="separator"]')!
  const width = () => Number(separator().getAttribute('aria-valuenow'))
  const pointer = async (type: string, clientX: number) => act(async () => {
    separator().dispatchEvent(new window.PointerEvent(type, { bubbles: true, pointerId: 1, clientX, button: 0 }))
  })
  try {
    await act(async () => root.render(view('members')))
    assert.equal(Boolean(separator()), true)
    assert.equal(separator().getAttribute('aria-controls'), 'members')
    assert.equal(width(), 360)
    await pointer('pointerdown', 360)
    await pointer('pointermove', 438)
    assert.equal(width(), 438)
    await pointer('pointerup', 438)
    assert.equal(width(), 438)
    await act(async () => root.render(view('next-members')))
    assert.equal(width(), 438)
    await act(async () => separator().dispatchEvent(new window.KeyboardEvent('keydown', { bubbles: true, key: 'End' })))
    assert.equal(width(), 560)
    await pointer('pointerdown', 560)
    await pointer('pointermove', 900)
    await pointer('pointerup', 900)
    assert.equal(width(), 560)
    await act(async () => separator().dispatchEvent(new window.MouseEvent('dblclick', { bubbles: true })))
    assert.equal(width(), 360)
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('the board divider starts at half height and supports pointer and keyboard resizing', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  try {
    await act(async () => root.render(<I18nProvider><RoundtableHistoryAside id="members" expanded
      members={[]} coordinator="协调" board={<div>看板</div>} latestMessageByMember={new Map()}
      onLocate={() => {}} onSettings={() => {}} /></I18nProvider>))
    const divider = container.querySelector<HTMLDivElement>('[role="separator"][aria-orientation="horizontal"]')!
    assert.ok(divider)
    for (const pane of [divider.previousElementSibling, divider.nextElementSibling]) {
      Object.defineProperty(pane, 'clientHeight', { value: 200 })
    }
    const share = () => divider.getAttribute('aria-valuenow')
    const pointer = (type: string, clientY: number) => act(async () => {
      divider.dispatchEvent(new window.PointerEvent(type, { bubbles: true, pointerId: 1, clientY, button: 0 }))
    })
    assert.equal(share(), '50')
    await pointer('pointerdown', 200)
    await pointer('pointermove', 280)
    await pointer('pointerup', 280)
    assert.equal(share(), '70')
    await act(async () => divider.dispatchEvent(new window.KeyboardEvent('keydown', { bubbles: true, key: 'ArrowUp' })))
    assert.equal(share(), '65')
    await act(async () => divider.dispatchEvent(new window.MouseEvent('dblclick', { bubbles: true })))
    assert.equal(share(), '50')
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('roundtable seats distinguish the saved member names and free-form specialties', () => {
  assert.equal(roundtableRole('功能范围与验收', '产品规划'), 'product')
  assert.equal(roundtableRole('Android 架构与双端演进', '原生架构'), 'engineering')
  assert.equal(roundtableRole('原生交互与视觉对齐', '移动端体验'), 'design')
  assert.equal(roundtableRole('host', '主持人'), 'host')
  assert.equal(roundtableRole('expert', '产品规划'), 'expert')
})


test('mobile roundtable composer exposes shared image and file uploads and sends their markdown', async () => {
  const { window } = installDomEnvironment()
  const historyDescriptor = Object.getOwnPropertyDescriptor(globalThis, 'history')
  Object.defineProperty(globalThis, 'history', { configurable: true, value: window.history })
  window.happyDOM.setWindowSize({ width: 390, height: 844 })
  useLocaleStore.getState().setLocale('zh-CN')
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  const oldFetch = globalThis.fetch, oldImage = fsApi.uploadImage, oldFile = fsApi.uploadFile
  const posted: Array<{ content: string }> = []
  const uploads: string[] = []
  const snapshot: RoundtableSnapshot = { session_id: 'upload-table', topic: null, rounds: [], drafts: [], messages: [],
    members: [{ id: 'host', name: '协调', role: 'host', prompt: '', version: 0, engine: 'codex' }] }
  globalThis.fetch = async (input, init) => {
    const path = new URL(String(input), 'http://localhost').pathname
    if (path.endsWith('/roundtable/messages/text')) { posted.push({ content: String(init?.body) }); return Response.json(snapshot) }
    if (path.endsWith('/roundtable')) return Response.json(snapshot)
    if (path.endsWith('/assistant/list')) return Response.json({ assistants: [{ name: 'chat_session', configured: {}, resolved: {},
      available_engines: [{ id: 'codex', name: 'Codex', installed: true, enabled: true, verified: true, configured: true, supports_coordinator: true }] }] })
    return Response.json({ buttons: [], runs: [], active_action_ids: [], providers: [] })
  }
  fsApi.uploadImage = async () => { uploads.push('image'); return { url: '.workstep/uploads/screen.png', filename: 'screen.png', size: 20 } }
  fsApi.uploadFile = async () => { uploads.push('file'); return { url: '.workstep/uploads/notes.pdf', filename: 'notes.pdf', size: 20 } }
  try {
    await act(async () => root.render(<MemoryRouter><I18nProvider><RoundtableChat projectId="upload-project" sessionId="upload-table" /></I18nProvider></MemoryRouter>))
    await act(async () => document.querySelector<HTMLButtonElement>('button[aria-label="添加附件"]')!.click())
    assert.deepEqual([...document.querySelectorAll('.chat-input-menu-item .chat-input-menu-name')].map(n => n.textContent), ['添加图片','添加文件','打开摄像头','连接器'])
    for (const [label, type, filename] of [['添加图片','image/png','screen.png'],['添加文件','application/pdf','notes.pdf']]) {
      const option = [...document.querySelectorAll<HTMLButtonElement>('.chat-input-menu-item')].find(n => n.textContent?.trim() === label)!
      await act(async () => option.click())
      const pickers = [...document.querySelectorAll<HTMLInputElement>('input[type="file"]')]
      const picker = label === '添加图片' ? pickers.find(n => n.accept.includes('image'))! : pickers.find(n => !n.accept)!
      Object.defineProperty(picker, 'files', { configurable: true, value: [new window.File(['content'], filename, { type })] })
      await act(async () => picker.dispatchEvent(new window.Event('change', { bubbles: true })))
      if (label === '添加图片') await act(async () => document.querySelector<HTMLButtonElement>('button[aria-label="添加附件"]')!.click())
    }
    assert.deepEqual(uploads, ['image', 'file'])
    await act(async () => document.querySelector<HTMLButtonElement>('button[aria-label="发送"]')!.click())
    assert.equal(posted.length, 1)
    assert.match(posted[0].content, /!\[.*?\]\(\.workstep\/uploads\/screen\.png\)/)
    assert.match(posted[0].content, /\[.*?\]\(\.workstep\/uploads\/notes\.pdf\)/)
  } finally {
    await act(async () => root.unmount())
    globalThis.fetch = oldFetch; fsApi.uploadImage = oldImage; fsApi.uploadFile = oldFile
    if (historyDescriptor) Object.defineProperty(globalThis, 'history', historyDescriptor)
    else Reflect.deleteProperty(globalThis, 'history')
    await window.happyDOM.close()
  }
})


test('roundtable body streams through the shared store and survives a stale recovery snapshot', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const originalFetch = globalThis.fetch
  const sessionId = 'live-prose-roundtable'
  const live = { id: 'live-report', role: 'assistant' as const, agent_id: 'dev', author_id: 'dev',
    author_name: '开发', content: '', status: 'running', round_id: 'round', created_at: '2026-12-04T10:00:00' }
  const snapshot: RoundtableSnapshot = { session_id: sessionId, active_round_id: 'round', topic: null,
    rounds: [], drafts: [], messages: [], active_messages: [live],
    members: [{ id: 'host', name: '协调', role: 'host', prompt: '', version: 0 },
      { id: 'dev', name: '开发', role: 'developer', prompt: '', version: 0 }] }
  let delayed: ((response: Response) => void) | undefined
  let delay = false
  globalThis.fetch = async input => {
    if (String(input).includes('/roundtable')) {
      if (delay) return new Promise<Response>(resolve => { delayed = resolve })
      return Response.json(snapshot)
    }
    return Response.json({ connectors: [], buttons: [], runs: [], active_action_ids: [], assistants: [], providers: [] })
  }
  const event = { channel: 'roundtable', project_id: 'fixture', session_id: sessionId,
    messageId: live.id, actor: { id: 'dev', name: '开发' } }
  try {
    await act(async () => root.render(<MemoryRouter><I18nProvider>
      <RoundtableChat sessionId={sessionId} projectId="fixture" />
    </I18nProvider></MemoryRouter>))
    const body = '正在实现功能。'.repeat(600)
    await act(async () => {
      handleRoundtableEvent({ ...event, type: 'TEXT_MESSAGE_START', role: 'assistant' })
      handleRoundtableEvent({ ...event, type: 'TEXT_MESSAGE_CHUNK', delta: body })
    })
    const current = () => useRoundtableMessages.getState().sessions[sessionId].messages.find(m => m.id === live.id)!
    assert.equal(current().content, body)
    assert.equal(current().status, 'running')
    assert.equal(container.querySelectorAll(`[data-message-id="${live.id}"]`).length, 1)
    await act(async () => {
      handleRoundtableEvent({ ...event, channel: 'chat_session', type: 'TEXT_MESSAGE_CHUNK', delta: 'wrong channel' })
      handleRoundtableEvent({ ...event, project_id: 'other', type: 'TEXT_MESSAGE_CHUNK', delta: 'wrong project' })
    })
    assert.equal(current().content, body)
    delay = true
    await act(async () => refreshRoundtable('fixture', sessionId))
    assert.equal(typeof delayed, 'function')
    await act(async () => handleRoundtableEvent({ ...event, type: 'TEXT_MESSAGE_CHUNK', delta: '继续写代码。' }))
    await act(async () => delayed!(Response.json(snapshot)))
    assert.equal(current().content, body + '继续写代码。')
    assert.equal(current().author_name, '开发')
    assert.equal(container.querySelectorAll(`[data-message-id="${live.id}"]`).length, 1)
    delay = false
    snapshot.active_round_id = null
    snapshot.active_messages = []
    await act(async () => refreshRoundtable('fixture', sessionId))
    assert.equal(current(), undefined, 'a failed member must not leave a running bubble')
  } finally {
    await act(async () => root.unmount())
    globalThis.fetch = originalFetch
    await window.happyDOM.close()
  }
})
