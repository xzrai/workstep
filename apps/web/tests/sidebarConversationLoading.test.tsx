import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { installDomEnvironment } from './helpers/domEnv'
import Layout from '../src/components/Layout'
import { I18nProvider } from '../src/i18n'
import { useProjectStore } from '../src/stores/projectStore'
import { useChatListStore } from '../src/stores/chatSessionStore'
import { useGatewaySessionStore } from '../src/stores/gatewaySessionStore'
import { SIDEBAR_SECTION_STATE_KEY } from '../src/utils/sidebarSectionState'

for (const remote of [false, true]) for (const projectToggle of [false, true]) test(`${remote ? 'remote' : 'local'}: only expanding the conversation section loads its list (${projectToggle ? 'project initially collapsed' : 'project initially expanded'})`, async () => {
  const { window } = installDomEnvironment()
  const oldFetch = globalThis.fetch, oldSocket = globalThis.WebSocket
  const projectState = useProjectStore.getState(), chatState = useChatListStore.getState()
  const projects = [
    { id: 'active', name: 'Active', path: '/tmp/active', steps: {}, workflows: [] },
    { id: 'other', name: 'Other', path: '/tmp/other', steps: {}, workflows: [], type: remote ? 'remote' as const : undefined },
  ]
  window.localStorage.setItem(SIDEBAR_SECTION_STATE_KEY, JSON.stringify({
    expandedProjectIds: projectToggle ? [] : ['other'], conversationsByProject: { other: false },
  }))
  class Socket {
    static OPEN = 1
    static CONNECTING = 0
    readyState = 1
    send() {}
    close() { this.readyState = 3 }
  }
  Object.assign(globalThis, { WebSocket: Socket, ResizeObserver: window.ResizeObserver })
  useGatewaySessionStore.setState({ session: null })
  useProjectStore.setState({ projects, activeProject: projects[0], activeWorkflowId: 'current-workflow' })
  useChatListStore.setState({ sessionsByProject: {}, listLoadingByProject: {}, listErrorByProject: {} })
  let calls = 0
  let selections = 0
  let finish!: (response: Response) => void
  globalThis.fetch = async input => {
    const path = String(input)
    if (path === '/api/project/list') return Response.json({ projects })
    if (path.includes('/chat-sessions?project_id=other')) {
      calls++
      return new Promise<Response>(resolve => { finish = resolve })
    }
    return Response.json({ sessions: [], engines: [], providers: [], buttons: [] })
  }
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const clickHeader = () => act(async () => container.querySelector<HTMLElement>('.layout-sidebar-session-label')!.click())
  try {
    await act(async () => root.render(<I18nProvider><MemoryRouter initialEntries={['/tasks']}><Layout onSelectProject={() => { selections++ }} /></MemoryRouter></I18nProvider>))
    assert.equal(calls, 0)
    const projectButton = () => container.querySelector<HTMLButtonElement>('[aria-controls="sidebar-project-other"]')!
    const initiallyExpanded = projectButton().getAttribute('aria-expanded')
    for (let click = 0; click < 2; click++) {
      await act(async () => projectButton().closest<HTMLElement>('.layout-project-row')!.click())
      assert.equal(projectButton().getAttribute('aria-expanded'), click === 0 ? String(initiallyExpanded !== 'true') : initiallyExpanded)
      assert.equal(selections, 0, 'browsing the project tree must not navigate to its default workflow')
      assert.equal(useProjectStore.getState().activeProject?.id, 'active', 'browsing must preserve the open conversation project')
      assert.equal(useProjectStore.getState().activeWorkflowId, 'current-workflow')
      assert.equal(calls, 0, 'project expansion must not load the conversation list')
    }
    if (projectToggle) {
      await act(async () => container.querySelector<HTMLButtonElement>('[aria-controls="sidebar-project-other"]')!.click())
      assert.equal(calls, 0, 'expanding the project must not load conversations')
    }
    await clickHeader()
    assert.equal(calls, 1)
    assert.ok(container.querySelector('.layout-session-list [role="status"]'))
    await clickHeader()
    assert.equal(calls, 1)
    await clickHeader()
    assert.equal(calls, 1, 'opening during an in-flight load must not duplicate requests')
    await act(async () => finish(Response.json({ sessions: [
      { id: 'loaded', title: '已加载对话', project_id: 'other', workflow_id: '', engine: 'codex', message_count: 1 },
    ] })))
    assert.match(container.querySelector('.layout-session-list')!.textContent!, /已加载对话/)
    assert.equal(useProjectStore.getState().activeProject?.id, 'active')
    await clickHeader()
    assert.equal(calls, 1)
    await clickHeader()
    assert.equal(calls, 2, 'reopening refreshes the list even when cached')
    await act(async () => finish(Response.json({ detail: 'offline' }, { status: 502 })))
    assert.ok(container.querySelector('.layout-session-list [role="alert"] button'))
    await act(async () => container.querySelector<HTMLButtonElement>('.layout-session-list [role="alert"] button')!.click())
    assert.equal(calls, 3)
    await act(async () => finish(Response.json({ sessions: [] })))
  } finally {
    await act(async () => root.unmount())
    globalThis.fetch = oldFetch; globalThis.WebSocket = oldSocket
    useProjectStore.setState(projectState); useChatListStore.setState(chatState)
    await window.happyDOM.close()
  }
})

for (const width of [320, 390, 1023]) for (const remote of [false, true]) test(`${width}px ${remote ? 'remote' : 'local'}: opening the drawer loads restored expanded conversations once and retries only on another opening`, async () => {
  const { window } = installDomEnvironment()
  window.happyDOM.setWindowSize({ width, height: 844 })
  Object.assign(globalThis, { history: window.history })
  const oldFetch = globalThis.fetch, oldSocket = globalThis.WebSocket
  const projectState = useProjectStore.getState(), chatState = useChatListStore.getState()
  const projects = [
    { id: 'restored', name: 'Restored', path: '/tmp/restored', steps: {}, workflows: [], type: remote ? 'remote' as const : undefined },
    { id: 'closed', name: 'Closed', path: '/tmp/closed', steps: {}, workflows: [] },
  ]
  window.localStorage.setItem(SIDEBAR_SECTION_STATE_KEY, JSON.stringify({
    expandedProjectIds: ['restored', 'closed'], conversationsByProject: { restored: true, closed: false },
  }))
  class Socket {
    static OPEN = 1
    static CONNECTING = 0
    readyState = 1
    send() {}
    close() { this.readyState = 3 }
  }
  Object.assign(globalThis, { WebSocket: Socket, ResizeObserver: window.ResizeObserver })
  useGatewaySessionStore.setState({ session: null })
  useProjectStore.setState({ projects: [], activeProject: null, activeWorkflowId: null })
  useChatListStore.setState({ sessionsByProject: {}, listLoadingByProject: {}, listErrorByProject: {} })
  const calls: string[] = []
  let finish!: (response: Response) => void
  let catalog!: (response: Response) => void
  globalThis.fetch = async input => {
    const path = String(input)
    if (path === '/api/project/list') return new Promise<Response>(resolve => { catalog = resolve })
    if (path.includes('/chat-sessions?')) {
      calls.push(path)
      return new Promise<Response>(resolve => { finish = resolve })
    }
    return Response.json({ sessions: [], engines: [], providers: [], buttons: [] })
  }
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const render = () => act(async () => root.render(<I18nProvider><MemoryRouter initialEntries={['/tasks']}><Layout onSelectProject={() => {}} /></MemoryRouter></I18nProvider>))
  const open = () => act(async () => container.querySelector<HTMLButtonElement>('[aria-controls="workstep-navigation"]')!.click())
  const close = () => act(async () => container.querySelector<HTMLButtonElement>('.navigation-close')!.click())
  try {
    await render()
    assert.equal(calls.length, 0)
    await open()
    assert.equal(calls.length, 0)
    await act(async () => catalog(Response.json({ projects })))
    assert.equal(calls.length, 1)
    assert.match(calls[0], /project_id=restored/)
    assert.ok(container.querySelector('.layout-session-list [role="status"]'))
    await render()
    assert.equal(calls.length, 1, 'rerendering must not issue another request')
    await act(async () => finish(Response.json({ detail: 'offline' }, { status: 502 })))
    assert.ok(container.querySelector('.layout-session-list [role="alert"]'))
    await render()
    assert.equal(calls.length, 1, 'failure must not trigger an automatic retry')
    await close()
    assert.equal(calls.length, 1)
    await open()
    assert.equal(calls.length, 2)
    await act(async () => finish(Response.json({ sessions: [
      { id: 'restored-session', title: '恢复后的对话', project_id: 'restored', workflow_id: '', engine: 'codex', message_count: 1 },
    ] })))
    assert.match(container.querySelector('.layout-session-list')!.textContent!, /恢复后的对话/)
    await close()
    await open()
    assert.equal(calls.length, 2, 'opening the drawer again reuses the successfully loaded list')
    assert.match(container.querySelector('.layout-session-list')!.textContent!, /恢复后的对话/)
  } finally {
    await act(async () => root.unmount())
    globalThis.fetch = oldFetch; globalThis.WebSocket = oldSocket
    useProjectStore.setState(projectState); useChatListStore.setState(chatState)
    await window.happyDOM.close()
  }
})
