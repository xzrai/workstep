import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { Window } from 'happy-dom'
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { MemoryRouter, Route, Routes, useNavigate } from 'react-router-dom'
import ChatPage from '../src/pages/ChatPage'
import { I18nProvider, useLocaleStore } from '../src/i18n'
import { assistantApi, chatSessionApi, engineApi, projectActionApi, providerApi } from '../src/api/client'
import { connectorApi } from '../src/api/connectors'
import { useUserSettingsStore } from '../src/stores/userSettingsStore'
import { useChatListStore, useChatSessionStore } from '../src/stores/chatSessionStore'
import { useProjectStore } from '../src/stores/projectStore'
import { clearTaskDraft, loadTaskDraft, saveTaskDraft } from '../src/utils/chatDraft'

const project = {
  id: 'project-1',
  name: 'demo',
  path: '/tmp/demo',
  workflows: [],
}

const otherProject = {
  id: 'project-2',
  name: 'other',
  path: '/tmp/other',
  workflows: [{ id: 'wf-2', name: '其他流程', is_default: true, nodeCount: 0 }],
}

test('task drafts are stored per task id', () => {
  const window = new Window({ url: 'http://localhost/' })
  Object.assign(globalThis, { localStorage: window.localStorage })
  try {
    saveTaskDraft('task-a', '任务 A 草稿')
    saveTaskDraft('task-b', '任务 B 草稿')
    assert.equal(loadTaskDraft('task-a'), '任务 A 草稿')
    assert.equal(loadTaskDraft('task-b'), '任务 B 草稿')

    saveTaskDraft('task-a', '')
    assert.equal(loadTaskDraft('task-a'), '')
    assert.equal(loadTaskDraft('task-b'), '任务 B 草稿')

    clearTaskDraft('task-b')
    assert.equal(loadTaskDraft('task-b'), '')
  } finally {
    void window.happyDOM.close()
  }
})

function installApiStubs(
  running = false,
  onPermissionUpdate?: (mode: string) => void,
) {
  const originals = {
    assistantList: assistantApi.list,
    chatGet: chatSessionApi.get,
    chatList: chatSessionApi.list,
    chatSend: chatSessionApi.chat,
    quickButtons: chatSessionApi.quickButtons,
    quota: engineApi.quota,
    providerList: providerApi.list,
    updatePermission: chatSessionApi.updatePermissionMode,
  }
  assistantApi.list = async () => ({ assistants: [{
    name: 'chat_session',
    configured: { engine: 'claude', model: '', fast_model: '', vision_model: '', thinking_effort: '' },
    available_engines: [],
  }] }) as never
  chatSessionApi.get = async (sessionId: string) => ({
    id: sessionId,
    project_id: project.id,
    workflow_id: null,
    title: '会话',
    engine: 'claude',
    provider_id: '',
    model: '',
    fast_model: '',
    vision_model: '',
    permission_mode: '',
    message_count: 0,
    messages: [],
    running,
    created_at: '',
    updated_at: '',
  }) as never
  chatSessionApi.list = async () => ({ sessions: [] })
  chatSessionApi.chat = async () => ({
    session_id: 'session-1',
    accepted: true,
  }) as never
  chatSessionApi.quickButtons = async () => ({
    buttons: [{ id: 'draft', label: '填入草稿', prompt: '切页后还在' }],
  })
  chatSessionApi.updatePermissionMode = async (_sessionId, _projectId, mode) => {
    onPermissionUpdate?.(mode)
    return { permission_mode: mode } as never
  }
  engineApi.quota = async () => ({ engine_id: 'claude', supported: false, quota: null })
  providerApi.list = async () => ({ providers: [] })
  return () => {
    assistantApi.list = originals.assistantList
    chatSessionApi.get = originals.chatGet
    chatSessionApi.list = originals.chatList
    chatSessionApi.chat = originals.chatSend
    chatSessionApi.quickButtons = originals.quickButtons
    engineApi.quota = originals.quota
    providerApi.list = originals.providerList
    chatSessionApi.updatePermissionMode = originals.updatePermission
  }
}

function ChatRouteHarnessWithoutProject() {
  return (
    <>
      <button type="button" id="switch-other-project" onClick={() => useProjectStore.setState({ activeProject: otherProject as never })}>切其他项目</button>
      <button type="button" id="switch-back-project" onClick={() => useProjectStore.setState({ activeProject: project as never })}>切回原项目</button>
      <Routes>
        <Route path="/chat" element={<ChatPage />} />
      </Routes>
    </>
  )
}

function ChatRouteHarness() {
  const navigate = useNavigate()
  return (
    <>
      <button type="button" id="go-tasks" onClick={() => navigate('/tasks?project=demo&workflow=wf-1')}>去流程</button>
      <button type="button" id="go-chat" onClick={() => navigate('/chat?project=demo&session=session-1')}>回对话</button>
      <button type="button" id="go-other-project" onClick={() => useProjectStore.setState({ activeProject: otherProject as never })}>切项目</button>
      <Routes>
        <Route path="/chat" element={<ChatPage />} />
        <Route path="/tasks" element={<div>任务页</div>} />
      </Routes>
    </>
  )
}

function ChatSessionSwitchHarness() {
  const navigate = useNavigate()
  return (
    <>
      <button type="button" id="go-session-a" onClick={() => navigate('/chat?project=demo&session=session-a')}>会话 A</button>
      <button type="button" id="go-session-b" onClick={() => navigate('/chat?project=demo&session=session-b')}>会话 B</button>
      <Routes>
        <Route path="/chat" element={<ChatPage />} />
      </Routes>
    </>
  )
}

async function renderChat(container: HTMLElement): Promise<Root> {
  const root = createRoot(container)
  await act(async () => {
    root.render(
      <MemoryRouter initialEntries={['/chat?project=demo&session=session-1']}>
        <I18nProvider><ChatPage /></I18nProvider>
      </MemoryRouter>,
    )
  })
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)) })
  return root
}

for (const scenario of ['empty composer', 'existing draft', 'one-message page']) {
  test(`provider recovery restores a retry draft after confirmation (${scenario})`, async () => {
    const { window, document } = installDomEnvironment()
    window.happyDOM.setWindowSize({ width: 390, height: 844 })
    Object.assign(globalThis, { history: window.history })
    useLocaleStore.setState({ locale: 'zh-CN' })
    const restoreApis = installApiStubs()
    const { get, handoff, markRead } = chatSessionApi
    chatSessionApi.markRead = async () => ({ read: true })
    const content = '原消息\n请查看项目文件'
    const messages = [
      { id: 'previous', role: 'user', status: 'succeeded', content: '更早的消息' },
      { id: 'request', role: 'user', status: 'succeeded', content },
      { id: 'failed', role: 'assistant', status: 'error', content: '', error: '供应商已变更。请确认智能交接后继续，或开启新会话。' },
    ] as const
    chatSessionApi.get = async (...args) => ({
      ...await get(...args), message_count: messages.length,
      messages: messages.slice(scenario === 'one-message page' ? -1 : 0),
    })
    let attempts = 0
    let sends = 0
    chatSessionApi.handoff = async (id, input) => {
      if (++attempts === 1) throw new Error('交接失败')
      return { ...await get(id, input.project_id), message_count: messages.length, messages: [...messages] }
    }
    chatSessionApi.chat = async () => { sends++; throw new Error('Unexpected send') }
    useProjectStore.setState({ projects: [project] as never, activeProject: project as never, loading: false })
    useChatListStore.setState({ sessionsByProject: {}, quickButtons: [], listLoadingByProject: {} })
    useChatSessionStore.setState({ sessions: {} })
    const draft = scenario === 'existing draft' ? '另一条未发送的消息' : ''
    if (draft) localStorage.setItem('workstep-chat-draft:session-1', draft)
    const container = document.body.appendChild(document.createElement('div'))
    const root = await renderChat(container)
    const composer = () => container.querySelector('textarea')!
    const confirm = () => document.querySelector<HTMLButtonElement>('.confirm-dialog-confirm')!
    try {
      await act(async () => container.querySelector<HTMLButtonElement>('.chat-message-action--recovery')!.click())
      await act(async () => confirm().click())
      assert.match(document.body.textContent || '', /交接失败/)
      assert.equal(composer().value, draft)
      await act(async () => confirm().click())
      assert.equal(attempts, 2)
      assert.equal(composer().value, draft || content)
      assert.equal(Boolean(document.querySelector('.confirm-dialog-panel')), false,
        document.querySelector('.confirm-dialog-panel')?.textContent ?? undefined)
      assert.equal(localStorage.getItem('workstep-chat-draft:session-1'), draft || content)
      assert.equal(composer().disabled, false)
      assert.equal(sends, 0)
    } finally {
      await act(async () => root.unmount())
      chatSessionApi.handoff = handoff
      chatSessionApi.markRead = markRead
      restoreApis()
      await window.happyDOM.close()
    }
  })
}

test('mobile chat renders history before fetching quota and action runs', async () => {
  const { window, document } = installDomEnvironment()
  window.happyDOM.setWindowSize({ width: 388, height: 797 })
  const restoreApis = installApiStubs()
  const { get } = chatSessionApi
  const { list } = projectActionApi
  const { quotas } = engineApi
  const { available } = connectorApi
  const settings = useUserSettingsStore.getState()
  useUserSettingsStore.setState({ loaded: true, loading: false })
  useProjectStore.setState({ projects: [project] as never, activeProject: project as never, loading: false })
  useChatListStore.setState({ sessionsByProject: {}, quickButtons: [], listLoadingByProject: {} })
  useChatSessionStore.setState({ sessions: {} })
  const frames = new Map<number, FrameRequestCallback>()
  let nextFrame = 0
  globalThis.requestAnimationFrame = callback => { frames.set(++nextFrame, callback); return nextFrame }
  globalThis.cancelAnimationFrame = frame => { frames.delete(frame) }
  const paint = async () => {
    const queued = [...frames.values()]
    frames.clear()
    await act(async () => { queued.forEach(callback => callback(performance.now())) })
  }
  const calls: string[] = []
  let finishHistory!: (detail: Awaited<ReturnType<typeof get>>) => void
  chatSessionApi.get = () => { calls.push('history'); return new Promise(resolve => { finishHistory = resolve }) }
  connectorApi.available = async () => { calls.push('connectors'); return { connectors: [] } }
  projectActionApi.list = async () => { calls.push('actions'); return { buttons: [], runs: [], active_action_ids: [] } }
  engineApi.quotas = async () => { calls.push('quota'); return { engines: [], collected_at: null } as never }
  const container = document.body.appendChild(document.createElement('div'))
  const root = await renderChat(container)
  try {
    assert.deepEqual(calls, ['history'])
    await act(async () => finishHistory({
      id: 'session-1', project_id: project.id, title: '对话', running: false, message_count: 1,
      messages: [{ id: 'latest', role: 'user', content: '首屏消息', status: 'succeeded' }],
    }))
    assert.match(container.textContent!, /首屏消息/)
    assert.deepEqual(calls, ['history', 'connectors'])
    await paint()
    assert.deepEqual(calls, ['history', 'connectors'])
    await paint()
    assert.deepEqual(calls.slice(2).sort(), ['actions', 'quota'])
  } finally {
    await act(async () => root.unmount())
    chatSessionApi.get = get
    projectActionApi.list = list
    engineApi.quotas = quotas
    connectorApi.available = available
    useUserSettingsStore.setState({ loaded: settings.loaded, loading: settings.loading })
    restoreApis()
    await window.happyDOM.close()
  }
})

test('plan mode stays in the current session and resets when switching or creating sessions', async () => {
  useLocaleStore.setState({ locale: 'zh-CN' })
  const window = new Window({ url: 'http://localhost/' })
  Object.assign(globalThis, {
    window, document: window.document, navigator: window.navigator,
    localStorage: window.localStorage, sessionStorage: window.sessionStorage,
    Event: window.Event, InputEvent: window.InputEvent,
    HTMLElement: window.HTMLElement, HTMLTextAreaElement: window.HTMLTextAreaElement,
    requestAnimationFrame: (callback: FrameRequestCallback) => window.setTimeout(callback, 0),
    cancelAnimationFrame: (id: number) => window.clearTimeout(id),
    IS_REACT_ACT_ENVIRONMENT: true,
  })
  const restoreApis = installApiStubs()
  const originalCreate = chatSessionApi.create
  chatSessionApi.create = async () => chatSessionApi.get('session-new', project.id)
  useProjectStore.setState({ projects: [project] as never, activeProject: project as never, loading: false })
  useChatListStore.setState({ sessionsByProject: {}, quickButtons: [], listLoadingByProject: {} })
  useChatSessionStore.setState({ sessions: {} })
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const planButton = () => container.querySelector<HTMLButtonElement>('button[data-kind="plan"]')!
  try {
    await act(async () => root.render(
      <MemoryRouter initialEntries={['/chat?project=demo&session=session-a']}>
        <I18nProvider><ChatSessionSwitchHarness /></I18nProvider>
      </MemoryRouter>,
    ))
    assert.equal(planButton().getAttribute('aria-pressed'), 'false')
    await act(async () => planButton().click())
    assert.equal(planButton().getAttribute('aria-pressed'), 'true')
    const quickPrompt = [...container.querySelectorAll('button')].find(button => button.textContent === '填入草稿')!
    await act(async () => quickPrompt.click())
    assert.equal(planButton().getAttribute('aria-pressed'), 'true')
    await act(async () => container.querySelector<HTMLButtonElement>('#go-session-b')!.click())
    assert.equal(planButton().getAttribute('aria-pressed'), 'false')
    await act(async () => planButton().click())
    const createButton = [...container.querySelectorAll('button')].find(button => ['新建对话', 'New conversation'].includes(button.title))!
    assert.ok(createButton)
    await act(async () => createButton.click())
    const ordinary = document.querySelector<HTMLButtonElement>('.roundtable-create-choices button[aria-label="普通对话"]')
    assert.ok(ordinary)
    await act(async () => ordinary.click())
    assert.ok(useChatListStore.getState().sessionsByProject[project.id]?.some(session => session.id === 'session-new'))
    assert.equal(planButton().getAttribute('aria-pressed'), 'false')
  } finally {
    await act(async () => root.unmount())
    chatSessionApi.create = originalCreate
    restoreApis()
    await window.happyDOM.close()
  }
})

test('chat draft survives leaving and returning to the page', async () => {
  const window = new Window({ url: 'http://localhost/' })
  Object.assign(globalThis, {
    window,
    document: window.document,
    navigator: window.navigator,
    localStorage: window.localStorage,
    sessionStorage: window.sessionStorage,
    Event: window.Event,
    InputEvent: window.InputEvent,
    HTMLElement: window.HTMLElement,
    HTMLTextAreaElement: window.HTMLTextAreaElement,
    requestAnimationFrame: (callback: FrameRequestCallback) => window.setTimeout(callback, 0),
    cancelAnimationFrame: (id: number) => window.clearTimeout(id),
    IS_REACT_ACT_ENVIRONMENT: true,
  })
  const restoreApis = installApiStubs()
  useProjectStore.setState({ projects: [project] as never, activeProject: project as never, loading: false })
  useChatListStore.setState({ sessionsByProject: {}, quickButtons: [], listLoadingByProject: {} })
  useChatSessionStore.setState({ sessions: {} })
  const container = document.body.appendChild(document.createElement('div'))

  try {
    localStorage.setItem('workstep-chat-draft:session-1', '自定义引擎接入文字模板')
    let root = await renderChat(container)
    assert.equal((document.querySelector('textarea') as HTMLTextAreaElement).value, '自定义引擎接入文字模板')
    const quickPrompt = [...document.querySelectorAll('button')]
      .find((button) => button.textContent === '填入草稿')
    assert.ok(quickPrompt)
    await act(async () => quickPrompt.click())
    assert.equal((document.querySelector('textarea') as HTMLTextAreaElement).value, '自定义引擎接入文字模板\n切页后还在')
    await act(async () => root.unmount())
    assert.equal(localStorage.getItem('workstep-chat-draft:session-1'), '自定义引擎接入文字模板\n切页后还在')

    root = await renderChat(container)
    assert.equal((document.querySelector('textarea') as HTMLTextAreaElement).value, '自定义引擎接入文字模板\n切页后还在')
    await act(async () => root.unmount())
  } finally {
    restoreApis()
    await window.happyDOM.close()
  }
})

test('changing the draft during a reply leaves unchanged message rows alone', async () => {
  const { window, document } = installDomEnvironment()
  const restoreApis = installApiStubs(true)
  useProjectStore.setState({ projects: [project] as never, activeProject: project as never, loading: false })
  useChatListStore.setState({ sessionsByProject: {}, quickButtons: [], listLoadingByProject: {} })
  useChatSessionStore.setState({ sessions: {} })
  const container = document.body.appendChild(document.createElement('div'))
  const root = await renderChat(container)
  try {
    let rowReads = 0
    const reply = {
      id: 'running-reply', role: 'assistant' as const, status: 'running', content: '正在回复',
      get event_detail() { rowReads++; return undefined },
    }
    await act(async () => {
      useChatSessionStore.setState(state => ({
        sessions: { ...state.sessions, 'session-1': { ...state.sessions['session-1'], messages: [reply] } },
      }))
    })
    assert.ok(rowReads > 0, 'the reply must render before the draft changes')
    const previousReads = rowReads
    const field = container.querySelector('textarea')!
    await act(async () => {
      Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value')!.set!.call(field, '继续输入')
      field.dispatchEvent(new window.Event('input', { bubbles: true }))
    })
    assert.equal(field.value, '继续输入')
    assert.equal(localStorage.getItem('workstep-chat-draft:session-1'), '继续输入')
    assert.equal(rowReads, previousReads)
  } finally {
    await act(async () => root.unmount())
    restoreApis()
    await window.happyDOM.close()
  }
})

test('chat draft survives switching to another workflow and back', async () => {
  const window = new Window({ url: 'http://localhost/' })
  Object.assign(globalThis, {
    window,
    document: window.document,
    navigator: window.navigator,
    localStorage: window.localStorage,
    sessionStorage: window.sessionStorage,
    Event: window.Event,
    InputEvent: window.InputEvent,
    HTMLElement: window.HTMLElement,
    HTMLTextAreaElement: window.HTMLTextAreaElement,
    requestAnimationFrame: (callback: FrameRequestCallback) => window.setTimeout(callback, 0),
    cancelAnimationFrame: (id: number) => window.clearTimeout(id),
    IS_REACT_ACT_ENVIRONMENT: true,
  })
  const restoreApis = installApiStubs()
  useProjectStore.setState({ projects: [project] as never, activeProject: project as never, loading: false })
  useChatListStore.setState({ sessionsByProject: {}, quickButtons: [], listLoadingByProject: {} })
  useChatSessionStore.setState({ sessions: {} })
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)

  try {
    await act(async () => {
      root.render(
        <MemoryRouter initialEntries={['/chat?project=demo&session=session-1']}>
          <I18nProvider><ChatRouteHarness /></I18nProvider>
        </MemoryRouter>,
      )
    })
    await act(async () => { await Promise.resolve() })
    const quickPrompt = [...document.querySelectorAll('button')]
      .find((button) => button.textContent === '填入草稿')
    assert.ok(quickPrompt)
    await act(async () => quickPrompt.click())
    assert.equal((document.querySelector('textarea') as HTMLTextAreaElement).value, '切页后还在')
    assert.equal(
      localStorage.getItem('workstep-chat-draft:session-1'),
      '切页后还在',
      'draft must be persisted before the route unmounts',
    )

    await act(async () => {
      (document.querySelector('#go-tasks') as HTMLButtonElement).click()
    })
    assert.match(document.body.textContent || '', /任务页/)
    await act(async () => {
      (document.querySelector('#go-chat') as HTMLButtonElement).click()
    })
    await act(async () => { await Promise.resolve() })

    assert.equal((document.querySelector('textarea') as HTMLTextAreaElement).value, '切页后还在')
  } finally {
    await act(async () => root.unmount())
    restoreApis()
    await window.happyDOM.close()
  }
})

test('chat draft survives switching project while a workflow is selected', async () => {
  const window = new Window({ url: 'http://localhost/' })
  Object.assign(globalThis, {
    window,
    document: window.document,
    navigator: window.navigator,
    localStorage: window.localStorage,
    sessionStorage: window.sessionStorage,
    Event: window.Event,
    InputEvent: window.InputEvent,
    HTMLElement: window.HTMLElement,
    HTMLTextAreaElement: window.HTMLTextAreaElement,
    requestAnimationFrame: (callback: FrameRequestCallback) => window.setTimeout(callback, 0),
    cancelAnimationFrame: (id: number) => window.clearTimeout(id),
    IS_REACT_ACT_ENVIRONMENT: true,
  })
  const restoreApis = installApiStubs()
  useProjectStore.setState({
    projects: [project, otherProject] as never,
    activeProject: project as never,
    activeWorkflowId: null,
    loading: false,
  })
  useChatListStore.setState({ sessionsByProject: {}, quickButtons: [], listLoadingByProject: {} })
  useChatSessionStore.setState({ sessions: {} })
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)

  try {
    await act(async () => {
      root.render(
        <MemoryRouter initialEntries={['/chat?project=demo&session=session-1']}>
          <I18nProvider><ChatRouteHarness /></I18nProvider>
        </MemoryRouter>,
      )
    })
    await act(async () => { await Promise.resolve() })
    const quickPrompt = [...document.querySelectorAll('button')]
      .find((button) => button.textContent === '填入草稿')
    assert.ok(quickPrompt)
    await act(async () => quickPrompt.click())
    assert.equal((document.querySelector('textarea') as HTMLTextAreaElement).value, '切页后还在')

    await act(async () => {
      (document.querySelector('#go-other-project') as HTMLButtonElement).click()
    })
    await act(async () => { await Promise.resolve() })
    // 模拟从 B 项目的流程页返回 A 项目的原对话。
    const navigateBack = () => {
      window.history.pushState({}, '', '/chat?project=demo&session=session-1')
      window.dispatchEvent(new window.PopStateEvent('popstate'))
    }
    await act(async () => { navigateBack(); await Promise.resolve() })
    await act(async () => { await Promise.resolve() })

    assert.equal((document.querySelector('textarea') as HTMLTextAreaElement).value, '切页后还在')
  } finally {
    await act(async () => root.unmount())
    restoreApis()
    await window.happyDOM.close()
  }
})

test('chat draft survives transient activeProject changes without a project URL param', async () => {
  const window = new Window({ url: 'http://localhost/' })
  Object.assign(globalThis, {
    window,
    document: window.document,
    navigator: window.navigator,
    localStorage: window.localStorage,
    sessionStorage: window.sessionStorage,
    Event: window.Event,
    InputEvent: window.InputEvent,
    HTMLElement: window.HTMLElement,
    HTMLTextAreaElement: window.HTMLTextAreaElement,
    requestAnimationFrame: (callback: FrameRequestCallback) => window.setTimeout(callback, 0),
    cancelAnimationFrame: (id: number) => window.clearTimeout(id),
    IS_REACT_ACT_ENVIRONMENT: true,
  })
  const restoreApis = installApiStubs()
  useProjectStore.setState({
    projects: [project, otherProject] as never,
    activeProject: project as never,
    activeWorkflowId: null,
    loading: false,
  })
  useChatListStore.setState({ sessionsByProject: {}, quickButtons: [], listLoadingByProject: {} })
  useChatSessionStore.setState({ sessions: {} })
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)

  try {
    await act(async () => {
      root.render(
        <MemoryRouter initialEntries={['/chat?session=session-1']}>
          <I18nProvider><ChatRouteHarnessWithoutProject /></I18nProvider>
        </MemoryRouter>,
      )
    })
    await act(async () => { await Promise.resolve() })
    const quickPrompt = [...document.querySelectorAll('button')]
      .find((button) => button.textContent === '填入草稿')
    assert.ok(quickPrompt)
    await act(async () => quickPrompt.click())
    assert.equal((document.querySelector('textarea') as HTMLTextAreaElement).value, '切页后还在')

    await act(async () => {
      (document.querySelector('#switch-other-project') as HTMLButtonElement).click()
    })
    await act(async () => { await Promise.resolve() })
    await act(async () => {
      (document.querySelector('#switch-back-project') as HTMLButtonElement).click()
    })
    await act(async () => { await Promise.resolve() })

    assert.equal((document.querySelector('textarea') as HTMLTextAreaElement).value, '切页后还在')
  } finally {
    await act(async () => root.unmount())
    restoreApis()
    await window.happyDOM.close()
  }
})

test('chat draft survives when activeProject is stale after a workflow switch', async () => {
  const window = new Window({ url: 'http://localhost/' })
  Object.assign(globalThis, {
    window,
    document: window.document,
    navigator: window.navigator,
    localStorage: window.localStorage,
    sessionStorage: window.sessionStorage,
    Event: window.Event,
    InputEvent: window.InputEvent,
    HTMLElement: window.HTMLElement,
    HTMLTextAreaElement: window.HTMLTextAreaElement,
    requestAnimationFrame: (callback: FrameRequestCallback) => window.setTimeout(callback, 0),
    cancelAnimationFrame: (id: number) => window.clearTimeout(id),
    IS_REACT_ACT_ENVIRONMENT: true,
  })
  const restoreApis = installApiStubs()
  localStorage.setItem('workstep-chat-draft:session-1', '切页后还在')
  useProjectStore.setState({
    projects: [project, otherProject] as never,
    // 模拟刚从 B 项目流程切回 A 项目对话，URL 已是 A，但 store 尚未同步。
    activeProject: otherProject as never,
    activeWorkflowId: 'wf-2',
    loading: false,
  })
  useChatListStore.setState({ sessionsByProject: {}, quickButtons: [], listLoadingByProject: {} })
  useChatSessionStore.setState({ sessions: {} })
  const container = document.body.appendChild(document.createElement('div'))

  try {
    const root = await renderChat(container)
    assert.equal((document.querySelector('textarea') as HTMLTextAreaElement).value, '切页后还在')
    await act(async () => root.unmount())
  } finally {
    restoreApis()
    await window.happyDOM.close()
  }
})

test('restores the persisted session engine over a conflicting local selection', async () => {
  const window = new Window({ url: 'http://localhost/' })
  Object.assign(globalThis, {
    window,
    document: window.document,
    navigator: window.navigator,
    localStorage: window.localStorage,
    sessionStorage: window.sessionStorage,
    Event: window.Event,
    InputEvent: window.InputEvent,
    HTMLElement: window.HTMLElement,
    HTMLTextAreaElement: window.HTMLTextAreaElement,
    requestAnimationFrame: (callback: FrameRequestCallback) => window.setTimeout(callback, 0),
    cancelAnimationFrame: (id: number) => window.clearTimeout(id),
    IS_REACT_ACT_ENVIRONMENT: true,
  })
  // 模拟旧缓存与已保存会话引擎冲突。
  localStorage.setItem(
    'workstep-chat-engine-config:project-1:session-1',
    JSON.stringify({
      engine: 'zz-resumed-engine', providerId: '', model: '',
      fastModel: '', visionModel: '', thinkingEffort: 'high',
    }),
  )
  const restoreApis = installApiStubs()
  useProjectStore.setState({ projects: [project] as never, activeProject: project as never, loading: false })
  useChatListStore.setState({ sessionsByProject: {}, quickButtons: [], listLoadingByProject: {} })
  useChatSessionStore.setState({ sessions: {} })
  const container = document.body.appendChild(document.createElement('div'))

  try {
    const root = await renderChat(container)
    assert.match(document.body.textContent || '', /Claude Code CLI/)
    assert.doesNotMatch(document.body.textContent || '', /zz-resumed-engine/)
    assert.equal(JSON.parse(localStorage.getItem(
      'workstep-chat-engine-config:project-1:session-1',
    ) || '{}').engine, 'claude')
    await act(async () => root.unmount())
  } finally {
    restoreApis()
    await window.happyDOM.close()
  }
})

test('permission mode remains editable and updates immediately while running', async () => {
  const window = new Window({ url: 'http://localhost/' })
  Object.assign(globalThis, {
    window,
    document: window.document,
    navigator: window.navigator,
    localStorage: window.localStorage,
    sessionStorage: window.sessionStorage,
    Event: window.Event,
    InputEvent: window.InputEvent,
    HTMLElement: window.HTMLElement,
    HTMLTextAreaElement: window.HTMLTextAreaElement,
    requestAnimationFrame: (callback: FrameRequestCallback) => window.setTimeout(callback, 0),
    cancelAnimationFrame: (id: number) => window.clearTimeout(id),
    IS_REACT_ACT_ENVIRONMENT: true,
  })
  const updates: string[] = []
  const restoreApis = installApiStubs(true, (mode) => {
    updates.push(mode)
    if (mode === 'read-only') throw new Error('permission update rejected')
  })
  useProjectStore.setState({ projects: [project] as never, activeProject: project as never, loading: false })
  useChatListStore.setState({ sessionsByProject: {}, quickButtons: [], listLoadingByProject: {} })
  useChatSessionStore.setState({ sessions: {} })
  const container = document.body.appendChild(document.createElement('div'))

  try {
    const root = await renderChat(container)
    // The permission row lives inside the engine settings menu at every width.
    const configButton = document.querySelector<HTMLButtonElement>('[data-kind="config"]')!
    await act(async () => configButton.click())
    const permissionButton = [...document.querySelectorAll('button')]
      .find((button) => button.dataset.kind === 'permission') as HTMLButtonElement | undefined
    assert.ok(permissionButton, document.body.textContent || 'Permission control missing')
    assert.equal(permissionButton.disabled, false)

    await act(async () => permissionButton.click())
    const workspaceWrite = [...document.querySelectorAll('button')]
      .find((button) => /工作区写入|Workspace write/.test(button.textContent || '')) as HTMLButtonElement | undefined
    assert.ok(workspaceWrite, document.body.textContent || 'Permission menu missing')
    await act(async () => workspaceWrite.click())
    await act(async () => { await Promise.resolve() })

    assert.deepEqual(updates, ['workspace-write'])

    await act(async () => permissionButton.click())
    const readOnly = [...document.querySelectorAll('button')]
      .find((button) => /只读|Read.only/.test(button.textContent || '')) as HTMLButtonElement | undefined
    assert.ok(readOnly)
    await act(async () => readOnly.click())
    await act(async () => { await Promise.resolve() })

    assert.deepEqual(updates, ['workspace-write', 'read-only'])
    assert.match(permissionButton.textContent || '', /工作区写入|Workspace write/)
    assert.match(document.body.textContent || '', /permission update rejected/)
    await act(async () => root.unmount())
  } finally {
    restoreApis()
    await window.happyDOM.close()
  }
})

for (const outcome of ['accepted', 'failed', 'accepted-with-new-draft', 'failed-with-new-draft'] as const) {
  test(`sending clears the composer before HTTP acknowledgement: ${outcome}`, async () => {
    const { window } = installDomEnvironment()
    const restoreApis = installApiStubs()
    useProjectStore.setState({ projects: [project] as never, activeProject: project as never, loading: false })
    useChatListStore.setState({ sessionsByProject: {}, quickButtons: [], listLoadingByProject: {} })
    useChatSessionStore.setState({ sessions: {} })
    let resolve!: (value: never) => void
    let reject!: (reason: Error) => void
    let sends = 0
    chatSessionApi.chat = () => { sends++; return new Promise((yes, no) => { resolve = yes; reject = no }) }
    localStorage.setItem('workstep-chat-draft:session-1', '已发送的正文')
    const container = document.body.appendChild(document.createElement('div'))
    const root = await renderChat(container)
    try {
      const button = container.querySelector<HTMLButtonElement>('.chat-input-send')!
      await act(async () => { button.click(); button.click() })
      assert.equal(sends, 1, 'repeated clicks must not duplicate the pending request')
      assert.equal(container.querySelector('textarea')!.value, '', 'clear without waiting for the HTTP response')
      assert.equal(localStorage.getItem('workstep-chat-draft:session-1'), null)
      if (outcome.endsWith('new-draft')) {
        await act(async () => [...container.querySelectorAll('button')].find(button => button.textContent === '填入草稿')!.click())
      }
      await act(async () => {
        if (outcome.startsWith('failed')) reject(new Error('发送失败'))
        else resolve({ session_id: 'session-1', accepted: true } as never)
      })
      const expected = outcome.endsWith('new-draft') ? '切页后还在' : outcome === 'failed' ? '已发送的正文' : ''
      assert.equal(container.querySelector('textarea')!.value, expected)
      assert.equal(localStorage.getItem('workstep-chat-draft:session-1') ?? '', expected)
    } finally {
      await act(async () => root.unmount())
      restoreApis()
      await window.happyDOM.close()
    }
  })
}

test('prompt quick buttons stay clickable while a reply is running', async () => {
  const { window, document } = installDomEnvironment()
  const restoreApis = installApiStubs(true)
  chatSessionApi.quickButtons = async () => ({
    buttons: [
      { id: 'fill', label: '填入提示', prompt: '填入提示词' },
      { id: 'send-now', label: '立即发送', prompt: '立即发送的内容', immediate_send: true },
    ],
  })
  const originalLive = chatSessionApi.sendLiveMessage
  const liveCalls: string[] = []
  chatSessionApi.sendLiveMessage = async (sessionId, projectId, content, ids = []) => {
    liveCalls.push(`${sessionId}|${projectId}|${content}|${ids.join(',')}`)
    return { message_id: 'live-1', status: 'running' } as never
  }
  let chatCalls = 0
  chatSessionApi.chat = async () => { chatCalls++; return { session_id: 'session-1', accepted: true } as never }
  useProjectStore.setState({ projects: [project] as never, activeProject: project as never, loading: false })
  useChatListStore.setState({ sessionsByProject: {}, quickButtons: [], listLoadingByProject: {} })
  useChatSessionStore.setState({ sessions: {} })
  const container = document.body.appendChild(document.createElement('div'))
  const root = await renderChat(container)
  try {
    const button = (label: string) => [...container.querySelectorAll('button')]
      .find((candidate) => candidate.textContent === label) as HTMLButtonElement
    const fill = button('填入提示')
    const sendNow = button('立即发送')
    assert.ok(fill && sendNow, document.body.textContent || 'Quick prompt buttons missing')
    assert.equal(fill.disabled, false, 'a running reply must not gray out prompt quick buttons')
    assert.equal(sendNow.disabled, false)
    await act(async () => fill.click())
    assert.equal((container.querySelector('textarea') as HTMLTextAreaElement).value, '填入提示词')
    assert.equal(liveCalls.length, 0)
    assert.equal(chatCalls, 0)
    await act(async () => sendNow.click())
    assert.deepEqual(liveCalls, [`session-1|${project.id}|立即发送的内容|`],
      'immediate send while running must route through live insert, not the plain chat endpoint')
    assert.equal(chatCalls, 0)
  } finally {
    chatSessionApi.sendLiveMessage = originalLive
    await act(async () => root.unmount())
    restoreApis()
    await window.happyDOM.close()
  }
})

test('mobile quick action trigger stays openable while a reply is running', async () => {
  const { window, document } = installDomEnvironment()
  window.happyDOM.setWindowSize({ width: 390, height: 844 })
  Object.assign(globalThis, { history: window.history })
  const restoreApis = installApiStubs(true)
  useProjectStore.setState({ projects: [project] as never, activeProject: project as never, loading: false })
  useChatListStore.setState({ sessionsByProject: {}, quickButtons: [], listLoadingByProject: {} })
  useChatSessionStore.setState({ sessions: {} })
  const container = document.body.appendChild(document.createElement('div'))
  const root = await renderChat(container)
  try {
    const trigger = container.querySelector<HTMLButtonElement>('.chat-quick-bolt')!
    assert.ok(trigger, document.body.textContent || 'Mobile quick action trigger missing')
    assert.equal(trigger.disabled, false, 'the quick action sheet must stay openable while running')
    await act(async () => trigger.click())
    const item = [...document.querySelectorAll('button')]
      .find((candidate) => candidate.textContent === '填入草稿') as HTMLButtonElement | undefined
    assert.ok(item, 'the quick prompt sheet must list the buttons')
    assert.equal(item.disabled, false)
  } finally {
    await act(async () => root.unmount())
    restoreApis()
    await window.happyDOM.close()
  }
})
