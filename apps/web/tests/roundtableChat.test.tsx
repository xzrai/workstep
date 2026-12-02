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
import { I18nProvider, useLocaleStore } from '../src/i18n'
import { useProjectStore } from '../src/stores/projectStore'
import { useChatListStore } from '../src/stores/chatSessionStore'
import { useUserSettingsStore } from '../src/stores/userSettingsStore'
import type { RoundtableSnapshot } from '../src/api/roundtable'
import { refreshRoundtable } from '../src/components/roundtable/useRoundtable'
import { useSidebarSessionActions } from '../src/hooks/useSidebarSessionActions'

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
      globalThis.fetch = async input => String(input).endsWith('/roundtable') ? response
        : Response.json({ buttons: [], runs: [], active_action_ids: [], assistants: [], providers: [] })
      await act(async () => root.render(<MemoryRouter><I18nProvider>
        <RoundtableChat key={id} sessionId={id} projectId="fixture" title={id} readOnly={archived} />
      </I18nProvider></MemoryRouter>))
      const selection = () => container.querySelector('.roundtable-toolbar [aria-selected="true"]')?.id
      assert.match(selection() ?? '', /history-tab$/)
      await act(async () => resolveSnapshot(Response.json({ session_id: id, title: id, archived, topic: null,
        members: [], rounds: [], drafts: [], messages: [] })))
      assert.match(selection() ?? '', /history-tab$/)
      await act(async () => container.querySelector<HTMLButtonElement>('[id$="-board-tab"]')!.click())
      assert.match(selection() ?? '', /board-tab$/)
    }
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
      ['m01', 'm02', 'm06', 'm03', 'm04', 'm05', 'm07'])
    await act(async () => container.querySelector<HTMLButtonElement>('.roundtable-seat[aria-label="原生架构"]')!.click())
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

test('mobile history identifies the executing member and shows saved dispatches without a reply body', async () => {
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
    const seat = () => container.querySelector('.roundtable-seat-avatar .spinner')?.closest('button')?.getAttribute('aria-label')
    assert.equal(seat(), '协调')
    const prior = container.querySelector('[data-message-id="prior-dispatch"]')!
    assert.match(prior.textContent ?? '', /分工如下。/)
    assert.equal(prior.querySelector('.roundtable-message-assignments dt')?.textContent, '@产品规划')
    assert.equal(Boolean(prior.querySelector('.roundtable-message-assignments dt svg')), false)
    assert.equal(prior.querySelector('.roundtable-message-assignments dd')?.textContent, '确认范围')
    assert.equal(Boolean(container.querySelector('[data-message-id="dispatch"][data-thinking]')), true)
    snapshot.messages.push({ ...snapshot.active_message!, status: 'succeeded',
      assignments: [{ name: '产品规划', task: '盘点功能' }] })
    snapshot.active_agent_id = 'product'
    snapshot.active_stage = 'member'
    snapshot.active_message = { id: 'product-reply', role: 'assistant', author_name: '产品规划', agent_id: 'product',
      dispatch: { name: '', agent_id: 'host', message_id: 'dispatch', task: '盘点功能' },
      references: [{ name: '', agent_id: 'host', message_id: 'prior-dispatch' },
        { name: '产品规划', agent_id: 'product', message_id: 'older-product' }],
      target_agent_id: 'host', content: '正在盘点。', status: 'running', round_id: 'r2' }
    await refresh()
    const productRow = container.querySelector('[data-message-id="product-reply"]')!
    assert.doesNotMatch(productRow.textContent ?? '', /盘点功能|@协调/)
    const refButton = productRow.querySelector<HTMLButtonElement>('.roundtable-reference-link')!
    assert.equal(productRow.querySelectorAll('.roundtable-reference-link').length, 1)
    assert.equal(refButton.textContent, '协调')
    assert.equal(refButton.getAttribute('aria-label'), '回复协调的消息')
    assert.equal(Boolean(refButton.querySelector('svg[data-icon="quote-circle"]')), true)
    const replyText = productRow.querySelector('.chat-bubble')
    assert.ok(replyText?.textContent?.includes('正在盘点。'))
    assert.equal(Boolean(refButton.compareDocumentPosition(replyText!) & window.Node.DOCUMENT_POSITION_FOLLOWING), true)
    await act(async () => refButton.click())
    assert.equal(document.activeElement?.getAttribute('data-message-id'), 'dispatch')
    assert.equal(activity(), undefined)
    assert.equal(seat(), '产品规划')
    snapshot.active_message.content = ''
    snapshot.active_messages = [snapshot.active_message, {
      id: 'parallel-host', role: 'assistant', agent_id: 'host', content: '并行输出', status: 'running',
    }]
    await refresh()
    assert.equal(container.querySelectorAll('.roundtable-seat-avatar .spinner').length, 2)
    assert.equal(container.querySelector('[data-message-id="product-reply"] .roundtable-reference-link')?.textContent, '协调')
    assert.ok(container.querySelector('[data-message-id="parallel-host"]'))
    delete snapshot.active_messages

    snapshot.latest_message_by_member = { product: 'older-product' }
    await refresh()
    await act(async () => container.querySelector<HTMLButtonElement>('.roundtable-seat[aria-label="产品规划"]')!.click())
    assert.equal(document.activeElement?.getAttribute('data-message-id'), 'product-reply')
    assert.equal(Boolean(container.querySelector('[data-message-id="product-reply"][data-thinking]')), true)
    const dispatch = container.querySelector('[data-message-id="dispatch"]')!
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
    snapshot.topic!.assignments = [{ agent_id: 'product', round_id: 'r1', task: '盘点功能' }]
    snapshot.topic!.board = '共享进展：等待协调核实功能范围。'
    snapshot.topic!.entries = [
      { id: 'reply1', kind: 'assumption', agent_id: 'product', round_id: 'r1', content: '尚待核实的功能' },
      { id: 'direct', kind: 'suggestion', agent_id: 'product', round_id: 'other', content: '单独点名的答复' },
      { id: 'verified', kind: 'fact', agent_id: 'host', content: '协调核实的事实' },
    ]
    await refresh()
    await act(async () => container.querySelector<HTMLButtonElement>('[id$="-board-tab"]')!.click())
    assert.match(container.querySelector('.roundtable-board-panel .roundtable-board-shared')?.textContent ?? '', /共享进展：等待协调核实功能范围/)
    assert.match(container.querySelector('.roundtable-board-panel')?.textContent ?? '', /协调核实的事实/)
    assert.doesNotMatch(container.querySelector('.roundtable-board-panel')?.textContent ?? '', /尚待核实的功能|单独点名的答复/)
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
        { id: 'queued-failure', status: 'failed', message_id: 'later-request', error: 'roundtable_rate_limit' },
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
    if (url.pathname === '/api/chat-sessions/table-a/roundtable/messages') {
      const body = JSON.parse(String(init?.body))
      posts.push({ key: new Headers(init?.headers).get('Idempotency-Key'), body })
      if (body.content === '阶段切换时发送' && body.pending_for_message_id) {
        snapshot.active_agent_id = 'host'
        snapshot.active_stage = 'summary'
        snapshot.active_message = { id: 'host-summary', role: 'assistant', agent_id: 'host', status: 'running', content: '' }
        return Response.json({ detail: 'Roundtable active message changed' }, { status: 409 })
      }
      if (body.pending_for_message_id) snapshot.drafts.push({
        id: 'auto-insert', content: body.content, target_agent_id: body.target_agent_id, pending_round_id: 'r2',
      })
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
    for (let attempt = 0; !container.querySelector('.roundtable-seat') && attempt < 10; attempt++) {
      await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)) })
    }
    assert.equal(listOptIn, true)
    const toolbar = container.querySelector('.roundtable-toolbar')!
    assert.equal(toolbar.textContent?.includes('空闲'), false)
    assert.match(container.textContent ?? '', /本轮未完成/)
    await act(async () => button('继续', toolbar).click())
    assert.equal(resumeSource, 'partial-round')
    assert.match(container.textContent ?? '', /供应商限流/)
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
    assert.doesNotMatch(container.querySelector('.roundtable-board-panel')?.textContent ?? '', /保留历史/)
    await act(async () => button('消息').click())
    assert.equal(button('消息').getAttribute('aria-selected'), 'true')
    assert.equal(container.querySelector('[data-message-id="opinion"] .chat-message-avatar-anchor')?.textContent, '研发')
    assert.equal(container.querySelector('[data-message-id="request"] .task-message-target-tag')?.textContent, '@研发')
    assert.equal(container.querySelector('[data-message-id="opinion"] .task-message-target-tag')?.textContent, '@我')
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
    assert.equal(aside.querySelector('.roundtable-seating-section h3')?.textContent, '成员')
    const seats = [...aside.querySelectorAll<HTMLButtonElement>('.roundtable-seat-map button.roundtable-seat')]
    assert.deepEqual(seats.map(seat => seat.querySelector('.roundtable-seat-name')?.textContent), ['协调', '研发', '评审', '新成员'])
    assert.ok(seats.every(seat => seat.querySelector('.roundtable-role-avatar') && seat.tabIndex === 0))
    assert.equal(aside.querySelectorAll('.roundtable-seat-map button').length, seats.length)
    assert.equal(Boolean(aside.querySelector('.roundtable-seat-table button')), false)
    assert.equal(aside.querySelector('.roundtable-seat-table strong')?.textContent, '4')
    assert.equal(aside.querySelector('.roundtable-aside-board .roundtable-topic h2')?.textContent, '归档会话')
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
    assert.equal(aside.querySelectorAll('.roundtable-seat-map button').length, seats.length)
    const reviewSeat = button('评审', aside)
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
    assert.equal(aside.querySelectorAll('.roundtable-seat-map button').length, seats.length)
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
    await enter('开始协调')
    await act(async () => button('发送').click())
    assert.deepEqual(posts[0]?.body, { content: '开始协调', project_id: project.id })
    assert.ok(posts[0]?.key)
    await act(async () => button('研发', container.querySelector('.roundtable-recipients')!).click())
    await enter('复核也在此表')
    await act(async () => button('发送', container.querySelector('.chat-input-root')!).click())
    assert.deepEqual(posts[1]?.body, { content: '复核也在此表', target_agent_id: 'dev', project_id: project.id })
    await act(async () => button('发送', container.querySelector('.pending-insert-panel')!).click())
    assert.deepEqual(posts[2], { key: 'draft-dev', body: { draft_id: 'draft-dev', project_id: project.id } })
    assert.equal(container.textContent?.includes('检查恢复入口'), false)
    snapshot.active_round_id = 'r2'
    snapshot.active_agent_id = 'dev'
    snapshot.active_message = { id: 'dev-execution', role: 'assistant', agent_id: 'dev', content: '', status: 'running', round_id: 'r2' }
    await act(async () => { refreshRoundtable(project.id, 'table-a') })
    assert.equal(container.textContent?.includes('存为待插入'), false)
    await enter('也要核对移动端')
    await act(async () => button('发送').click())
    assert.deepEqual(posts[3]?.body, { project_id: project.id, content: '也要核对移动端', target_agent_id: 'dev', pending_for_message_id: 'dev-execution' })
    assert.match(container.querySelector('.pending-insert-panel')?.textContent ?? '', /也要核对移动端/)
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
    assert.deepEqual(posts[5]?.body, { project_id: project.id, content: '请检查设计', target_agent_id: 'review' })
    await act(async () => button('研发', container.querySelector('.roundtable-recipients')!).click())
    await enter('阶段切换时发送')
    const composer = container.querySelector('.chat-input-root')!
    await act(async () => button('发送', composer).click())
    assert.equal(composer.querySelector('textarea')?.value, '阶段切换时发送')
    assert.doesNotMatch(toolbar.textContent ?? '', /汇总反馈/)
    assert.ok(container.querySelector('.roundtable-seat[aria-label="协调"] .spinner'))
    await act(async () => button('发送', composer).click())
    assert.equal(posts[6]?.key, posts[7]?.key)
    assert.deepEqual(posts[7]?.body, { project_id: project.id, content: '阶段切换时发送', target_agent_id: 'dev' })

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
    assert.equal(container.querySelector('[data-message-id="stopped"] .chat-message-avatar')?.textContent, '协调')
  } finally {
    await act(async () => root.unmount())
    globalThis.fetch = originalFetch
    if (historyDescriptor) Object.defineProperty(globalThis, 'history', historyDescriptor)
    else Reflect.deleteProperty(globalThis, 'history')
    await window.happyDOM.close()
  }
})


test('adding and removing members lays out one named seat per person on the same ring', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const people = Array.from({ length: 12 }, (_, i) => ({
    id: String(i), name: `成员 ${i}`, role: i === 0 ? 'host' : 'expert', prompt: '', version: 0,
  }))
  try {
    for (const count of [1, 5, 8, 12, 3]) {
      const members = people.slice(0, count)
      await act(async () => root.render(<I18nProvider><RoundtableHistoryAside id="seating" expanded
        members={members} coordinator="协调" latestMessageByMember={new Map()}
        onLocate={() => {}} onSettings={() => {}} /></I18nProvider>))
      const seats = [...container.querySelectorAll<HTMLDivElement>('.roundtable-seat-map .roundtable-seat-group')]
      assert.deepEqual(seats.map(seat => seat.querySelector('.roundtable-seat-name')?.textContent),
        members.map(person => person.role === 'host' ? '协调' : person.name))
      const coordinates = seats.map(seat => ['--seat-x', '--seat-y'].map(key => Number(seat.style.getPropertyValue(key))))
      assert.equal(new Set(coordinates.map(pair => pair.join(','))).size, count)
      assert.ok(coordinates.every(([x, y]) => Math.abs(Math.hypot(x, y) - 1) < 0.0001))
    }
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

test('roundtable seats distinguish the saved member names and free-form specialties', () => {
  assert.equal(roundtableRole('功能范围与验收', '产品规划'), 'product')
  assert.equal(roundtableRole('Android 架构与双端演进', '原生架构'), 'engineering')
  assert.equal(roundtableRole('原生交互与视觉对齐', '移动端体验'), 'design')
  assert.equal(roundtableRole('host', '主持人'), 'host')
  assert.equal(roundtableRole('expert', '产品规划'), 'expert')
})
