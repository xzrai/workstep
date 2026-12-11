import assert from 'node:assert/strict'
import test from 'node:test'

import {
  mergeChatSessionRunningState,
  useChatListStore,
  useChatSessionStore,
} from '../src/stores/chatSessionStore.ts'
import { zhCN } from '../src/i18n/locales/zh-CN.ts'

function summary(id: string, title: string, messageCount = 0) {
  return {
    id,
    project_id: 'p1',
    workflow_id: 'wf-1',
    title,
    engine: 'claude',
    model: null,
    message_count: messageCount,
    created_at: '2026-08-12T00:00:00+00:00',
    updated_at: '2026-08-12T00:00:00+00:00',
  }
}

test('a delayed list response preserves sessions created while loading without duplicates', async () => {
  useChatListStore.setState({ sessionsByProject: { p1: [summary('old', '旧会话')] }, listLoadingByProject: {} })
  const originalFetch = globalThis.fetch
  let resolveList!: (response: Response) => void
  globalThis.fetch = () => new Promise<Response>(resolve => { resolveList = resolve })
  try {
    const loading = useChatListStore.getState().fetchSessions('p1', true)
    useChatListStore.getState().addSession(summary('new', '新会话'))
    resolveList(Response.json({ sessions: [summary('old', '旧会话')] }))
    await loading
    assert.deepEqual(useChatListStore.getState().sessionsByProject.p1.map(session => session.id), ['new', 'old'])
    globalThis.fetch = async () => Response.json({ sessions: [summary('new', '服务器标题'), summary('old', '旧会话')] })
    await useChatListStore.getState().fetchSessions('p1', true)
    assert.deepEqual(useChatListStore.getState().sessionsByProject.p1.map(session => session.id), ['new', 'old'])
    assert.equal(useChatListStore.getState().sessionsByProject.p1[0].title, '服务器标题')
  } finally { globalThis.fetch = originalFetch }
})

test('conversation list failure preserves cache and exposes a per-project error cleared by retry', async () => {
  const originalFetch = globalThis.fetch
  useChatListStore.setState({ sessionsByProject: { p1: [summary('s1', 'cached')] }, listLoadingByProject: {} })
  try {
    globalThis.fetch = async () => Response.json({ detail: '远程宿主不可用' }, { status: 502 })
    await useChatListStore.getState().fetchSessions('p1')
    assert.equal(useChatListStore.getState().listErrorByProject.p1, '远程宿主不可用')
    assert.equal(useChatListStore.getState().sessionsByProject.p1[0].title, 'cached')
    globalThis.fetch = async () => Response.json({ sessions: [summary('s2', 'recovered')] })
    await useChatListStore.getState().fetchSessions('p1')
    assert.equal(useChatListStore.getState().listErrorByProject.p1, undefined)
    assert.equal(useChatListStore.getState().sessionsByProject.p1[0].title, 'recovered')
  } finally { globalThis.fetch = originalFetch }
})

test('sidebar running state falls back to persisted list state until a live event arrives', () => {
  const running = { ...summary('s1', '执行中'), running: true }
  assert.deepEqual(mergeChatSessionRunningState([running], {}), { s1: true })
  assert.deepEqual(mergeChatSessionRunningState([running], { s1: false }), { s1: false })
  assert.deepEqual(mergeChatSessionRunningState([running], { s2: true }), { s1: true, s2: true })
})

test('chat message store accepts ordinary chat events and rejects unrelated assistant channels', () => {
  useChatSessionStore.setState({ sessions: {} })
  useChatSessionStore.getState().newSession('chat-1')
  useChatSessionStore.getState().handleWsEvent({
    type: 'TEXT_MESSAGE_START',
    channel: 'flow_gen',
    session_id: 'chat-1',
    messageId: 'm-1',
  })
  // Wrong channel: nothing is created.
  assert.equal(useChatSessionStore.getState().sessions['chat-1'].messages.length, 0)

  useChatSessionStore.getState().handleWsEvent({
    type: 'TEXT_MESSAGE_START',
    channel: 'session_chat',
    session_id: 'chat-1',
    messageId: 'm-1',
  })
  useChatSessionStore.getState().handleWsEvent({
    type: 'TEXT_MESSAGE_CHUNK',
    channel: 'session_chat',
    session_id: 'chat-1',
    messageId: 'm-1',
    delta: '你好',
  })
  useChatSessionStore.getState().handleWsEvent({
    type: 'TEXT_MESSAGE_END',
    channel: 'session_chat',
    session_id: 'chat-1',
    messageId: 'm-1',
    status: 'succeeded',
    content: '你好',
  })

  const session = useChatSessionStore.getState().sessions['chat-1']
  assert.equal(session.messages.length, 1)
  assert.equal(session.messages[0].content, '你好')
  assert.equal(session.messages[0].status, 'succeeded')
})

test('recovery replaces stale messages but preserves updates arriving during history fetch', () => {
  useChatSessionStore.setState({ sessions: {} })
  const store = useChatSessionStore.getState()
  store.hydrateSession('recovery', [{ id: 'm', role: 'assistant', content: '旧正文', status: 'running' }])
  const beforeRecovery = useChatSessionStore.getState().sessions.recovery.messages
  store.hydrateSession('recovery', [{ id: 'm', role: 'assistant', content: '完整正文', status: 'succeeded' }], false, beforeRecovery)
  assert.equal(useChatSessionStore.getState().sessions.recovery.messages[0].content, '完整正文')
  assert.equal(useChatSessionStore.getState().sessions.recovery.running, false)

  const beforeFetch = useChatSessionStore.getState().sessions.recovery.messages
  store.handleWsEvent({ type: 'TEXT_MESSAGE_CHUNK', channel: 'session_chat', session_id: 'recovery', messageId: 'm', delta: '新的实时输出' })
  store.hydrateSession('recovery', [{ id: 'm', role: 'assistant', content: '过时的快照', status: 'succeeded' }], false, beforeFetch)
  assert.equal(useChatSessionStore.getState().sessions.recovery.messages[0].content, '完整正文新的实时输出')
})

test('channel chat streams user messages and assistant replies into the shared conversation store', () => {
  useChatSessionStore.setState({ sessions: {} })
  const store = useChatSessionStore.getState()
  store.newSession('channel-live')
  const emit = (event: Parameters<typeof store.handleWsEvent>[0]) => store.handleWsEvent({
    channel: 'channel_chat', session_id: 'channel-live', ...event,
  })
  emit({ type: 'TEXT_MESSAGE_START', messageId: 'user', role: 'user', content: '群里提问' })
  emit({ type: 'TEXT_MESSAGE_START', messageId: 'reply', role: 'assistant' })
  emit({ type: 'TEXT_MESSAGE_CHUNK', messageId: 'reply', delta: '实时' })
  assert.equal(useChatSessionStore.getState().sessions['channel-live'].messages[1].content, '实时')
  assert.equal(useChatSessionStore.getState().sessions['channel-live'].running, true)
  emit({ type: 'TEXT_MESSAGE_CHUNK', messageId: 'reply', delta: '回复' })
  emit({ type: 'TEXT_MESSAGE_END', messageId: 'reply', status: 'succeeded', content: '实时回复' })
  const session = useChatSessionStore.getState().sessions['channel-live']
  assert.deepEqual(session.messages.map(message => [message.role, message.content]), [
    ['user', '群里提问'], ['assistant', '实时回复'],
  ])
  assert.equal(session.running, false)
  emit({ type: 'TEXT_MESSAGE_START', channel: 'task_create', messageId: 'unrelated' })
  assert.equal(useChatSessionStore.getState().sessions['channel-live'].messages.length, 2)
})

test('user TEXT_MESSAGE_START does not mark an idle session running', () => {
  useChatSessionStore.setState({ sessions: {} })
  const store = useChatSessionStore.getState()
  store.newSession('user-start-idle')
  store.handleWsEvent({
    type: 'TEXT_MESSAGE_START',
    channel: 'session_chat',
    session_id: 'user-start-idle',
    messageId: 'user-1',
    role: 'user',
    content: '你好',
  })
  const afterUser = useChatSessionStore.getState().sessions['user-start-idle']
  assert.equal(afterUser.messages.length, 1)
  assert.equal(afterUser.messages[0].status, 'succeeded')
  assert.equal(afterUser.running, false)

  store.handleWsEvent({
    type: 'TEXT_MESSAGE_START',
    channel: 'session_chat',
    session_id: 'user-start-idle',
    messageId: 'reply-1',
    role: 'assistant',
  })
  assert.equal(useChatSessionStore.getState().sessions['user-start-idle'].running, true)
})

test('chat session stays running when history or a stream chunk contains a running assistant message', () => {
  useChatSessionStore.setState({ sessions: {} })
  const store = useChatSessionStore.getState()

  store.hydrateSession('chat-history-running', [{
    id: 'm-history',
    role: 'assistant',
    content: '仍在处理',
    status: 'running',
  }])
  assert.equal(
    useChatSessionStore.getState().sessions['chat-history-running'].running,
    true,
  )

  store.newSession('chat-chunk-running')
  store.handleWsEvent({
    type: 'TEXT_MESSAGE_CHUNK',
    channel: 'session_chat',
    session_id: 'chat-chunk-running',
    messageId: 'm-chunk',
    delta: '流式回复',
  })
  assert.equal(
    useChatSessionStore.getState().sessions['chat-chunk-running'].running,
    true,
  )
})

test('chat list store tracks the project session list', () => {
  useChatListStore.setState({ sessionsByProject: {}, listLoadingByProject: {} })
  const store = useChatListStore.getState()

  store.addSession(summary('s1', '第一个会话'))
  store.addSession(summary('s2', '第二个会话'))
  store.addSession(summary('s3', '第三个会话'))

  assert.deepEqual(
    useChatListStore.getState().sessionsByProject.p1.map((s) => s.id),
    ['s3', 's2', 's1'],
  )

  store.renameSession('s1', '改名了')
  assert.equal(
    useChatListStore.getState().sessionsByProject.p1.find((s) => s.id === 's1')?.title,
    '改名了',
  )

  store.removeSession('s1')
  assert.deepEqual(
    useChatListStore.getState().sessionsByProject.p1.map((s) => s.id),
    ['s3', 's2'],
  )
})

test('chat list store keeps sessions separated by project', () => {
  useChatListStore.setState({ sessionsByProject: {}, listLoadingByProject: {} })
  const store = useChatListStore.getState()

  store.addSession({ ...summary('p1-s1', '项目一'), project_id: 'p1' })
  store.addSession({ ...summary('p2-s1', '项目二'), project_id: 'p2' })

  assert.deepEqual(
    useChatListStore.getState().sessionsByProject.p1.map((session) => session.id),
    ['p1-s1'],
  )
  assert.deepEqual(
    useChatListStore.getState().sessionsByProject.p2.map((session) => session.id),
    ['p2-s1'],
  )

  store.renameSession('p1-s1', '项目一改名')
  assert.equal(useChatListStore.getState().sessionsByProject.p1[0].title, '项目一改名')
  assert.equal(useChatListStore.getState().sessionsByProject.p2[0].title, '项目二')
})

test('chat list selection is scoped to a single project', () => {
  useChatListStore.setState({
    sessionsByProject: {
      p1: [{ ...summary('p1-s1', '项目一'), project_id: 'p1' }],
      p2: [{ ...summary('p2-s1', '项目二'), project_id: 'p2' }],
    },
    selectedIds: new Set(),
    selectionProjectId: null,
    selectAnchor: null,
  })
  const store = useChatListStore.getState()

  store.handleSelect('p1-s1', {}, 'p1')
  assert.deepEqual([...useChatListStore.getState().selectedIds], ['p1-s1'])
  assert.equal(useChatListStore.getState().selectionProjectId, 'p1')

  store.handleSelect('p2-s1', { meta: true }, 'p2')
  assert.deepEqual([...useChatListStore.getState().selectedIds], ['p2-s1'])
  assert.equal(useChatListStore.getState().selectionProjectId, 'p2')
})

test('chat list store fetches projects concurrently without overwriting each other', async () => {
  useChatListStore.setState({ sessionsByProject: {}, listLoadingByProject: {} })
  const originalFetch = globalThis.fetch
  const resolvers: Record<string, (value: Response) => void> = {}
  globalThis.fetch = (input) => {
    const url = String(input)
    const projectId = url.includes('project_id=p1') ? 'p1' : 'p2'
    return new Promise<Response>((resolve) => { resolvers[projectId] = resolve })
  }
  try {
    const p1 = useChatListStore.getState().fetchSessions('p1')
    const p2 = useChatListStore.getState().fetchSessions('p2')
    resolvers.p2(new Response(JSON.stringify({ sessions: [{ ...summary('p2-s1', '项目二'), project_id: 'p2' }] }), { status: 200, headers: { 'Content-Type': 'application/json' } }))
    resolvers.p1(new Response(JSON.stringify({ sessions: [{ ...summary('p1-s1', '项目一'), project_id: 'p1' }] }), { status: 200, headers: { 'Content-Type': 'application/json' } }))
    await Promise.all([p1, p2])

    assert.deepEqual(useChatListStore.getState().sessionsByProject.p1.map((session) => session.id), ['p1-s1'])
    assert.deepEqual(useChatListStore.getState().sessionsByProject.p2.map((session) => session.id), ['p2-s1'])
  } finally {
    globalThis.fetch = originalFetch
  }
})

test('channel refresh received during a list request fetches the latest session list', async () => {
  useChatListStore.setState({ sessionsByProject: {}, listLoadingByProject: {} })
  const originalFetch = globalThis.fetch
  let resolveFirst: (value: Response) => void = () => {}
  let calls = 0
  globalThis.fetch = () => {
    calls++
    if (calls === 1) return new Promise<Response>((resolve) => { resolveFirst = resolve })
    return Promise.resolve(new Response(JSON.stringify({ sessions: [
      { ...summary('channel-1', '渠道对话', 2), source: 'channel' },
    ] }), { status: 200, headers: { 'Content-Type': 'application/json' } }))
  }
  try {
    const first = useChatListStore.getState().fetchSessions('p1')
    useChatListStore.getState().refreshSessions('p1')
    resolveFirst(new Response(JSON.stringify({ sessions: [] }), {
      status: 200, headers: { 'Content-Type': 'application/json' },
    }))
    await first
    for (let i = 0; i < 10 && useChatListStore.getState().listLoadingByProject.p1; i++) {
      await new Promise((resolve) => setTimeout(resolve, 0))
    }
    assert.equal(calls, 2)
    assert.equal(useChatListStore.getState().sessionsByProject.p1[0].id, 'channel-1')
  } finally {
    globalThis.fetch = originalFetch
  }
})

test('channel refresh preserves sidebar selection', async () => {
  useChatListStore.setState({
    sessionsByProject: { p1: [summary('s1', '已选会话')] },
    listLoadingByProject: {},
    selectedIds: new Set(['s1']),
    selectionProjectId: 'p1',
    selectAnchor: 's1',
  })
  const originalFetch = globalThis.fetch
  globalThis.fetch = async () => new Response(JSON.stringify({ sessions: [summary('s1', '已选会话')] }), {
    status: 200, headers: { 'Content-Type': 'application/json' },
  })
  try {
    useChatListStore.getState().refreshSessions('p1')
    for (let i = 0; i < 10 && useChatListStore.getState().listLoadingByProject.p1; i++) {
      await new Promise((resolve) => setTimeout(resolve, 0))
    }
    assert.deepEqual([...useChatListStore.getState().selectedIds], ['s1'])
    assert.equal(useChatListStore.getState().selectAnchor, 's1')
  } finally {
    globalThis.fetch = originalFetch
  }
})

test('chat list store reorders sessions optimistically and persists', async () => {
  useChatListStore.setState({ sessionsByProject: {}, listLoadingByProject: {} })
  useChatListStore.getState().addSession(summary('s1', '一'))
  useChatListStore.getState().addSession(summary('s2', '二'))
  useChatListStore.getState().addSession(summary('s3', '三'))

  let sentBody: string | null = null
  let sentUrl = ''
  const originalFetch = globalThis.fetch
  globalThis.fetch = async (input, init) => {
    sentUrl = String(input)
    sentBody = String(init?.body || '')
    return new Response(JSON.stringify({ ok: true }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    })
  }
  try {
    await useChatListStore.getState().reorderSessions('p1', ['s3', 's1', 's2'])
    assert.deepEqual(
      useChatListStore.getState().sessionsByProject.p1.map((s) => s.id),
      ['s3', 's1', 's2'],
    )
    assert.match(sentUrl, /chat-sessions\/reorder/)
    assert.ok(sentBody?.includes('"ordered_ids"'))
  } finally {
    globalThis.fetch = originalFetch
  }
})

test('chat quick buttons save through the API and update locally', async () => {
  useChatListStore.setState({ quickButtons: [] })
  const originalFetch = globalThis.fetch
  globalThis.fetch = async () => new Response(
    JSON.stringify({
      buttons: [
        { id: 'b1', label: '解释', prompt: '请解释' },
        { id: 'b2', label: '写测试', prompt: '请设计测试' },
      ],
    }),
    { status: 200, headers: { 'Content-Type': 'application/json' } },
  )
  try {
    const saved = await useChatListStore.getState().saveQuickButtons('p1', [
      { id: 'b1', label: '解释', prompt: '请解释' },
      { id: 'b2', label: '写测试', prompt: '请设计测试' },
    ])
    assert.equal(saved.length, 2)
    assert.deepEqual(
      useChatListStore.getState().quickButtons.map((b) => b.label),
      ['解释', '写测试'],
    )
  } finally {
    globalThis.fetch = originalFetch
  }
})

test('chat session copy keys exist in the zh-CN dictionary', () => {
  assert.equal(zhCN.chatSession.generateFailed, '生成失败')
  assert.equal(zhCN.chatSession.newSession, '新建对话')
  assert.equal(zhCN.chatSession.manageQuickButtons, '管理快捷按钮')
  assert.equal(zhCN.chatSession.manageSystemPrompt, '系统提示词')
  assert.equal(zhCN.chatSession.systemPromptHint.length > 0, true)
})
