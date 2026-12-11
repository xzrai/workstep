import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { flushWsSubscriptionNow, useWebSocket, useWsSubscriptionStore } from '../src/hooks/useWebSocket'
import { useProjectStore } from '../src/stores/projectStore'
import { useRecentActivityStore } from '../src/stores/recentActivityStore'
import { taskApi, type Task } from '../src/api/client'
import { useTaskStore } from '../src/stores/taskStore'
import { useChatListStore, useChatSessionStore } from '../src/stores/chatSessionStore'
import { useWebSocketConnectionStore } from '../src/stores/webSocketConnectionStore'
import { useGatewayRecoveryStore } from '../src/stores/gatewayRecoveryStore'
import { speechOutputApi } from '../src/api/speechOutput'
import { loadSpeechOutputSettings, invalidateSpeechOutputSettings } from '../src/utils/speechOutputSettings'
import { outputStatus } from './fixtures/speechOutput'
import { useRoundtable, useRoundtableMessages } from '../src/components/roundtable/useRoundtable'

class Socket {
  static OPEN = 1
  static CONNECTING = 0
  static instances: Socket[] = []
  readyState = 0
  sent: Record<string, unknown>[] = []
  onopen?: () => void
  onclose?: () => void
  onmessage?: (event: { data: string }) => void
  onerror?: () => void
  constructor(_url: string) { Socket.instances.push(this) }
  send(value: string) { this.sent.push(JSON.parse(value)) }
  close() { this.readyState = 3; this.onclose?.() }
  open() { this.readyState = 1; this.onopen?.() }
  receive(value: object) { this.onmessage?.({ data: JSON.stringify(value) }) }
}

test('identity mutations notify the mounted digital hub profile consumers', async()=>{
 const {window}=installDomEnvironment(),originalSocket=globalThis.WebSocket
 globalThis.WebSocket=Socket as never;Socket.instances=[]
 let changes=0
 let calendarChanges=0
 window.addEventListener('workstep:digital-person-changed',()=>{changes++})
 window.addEventListener('workstep:digital-calendar-changed',()=>{calendarChanges++})
 const root=createRoot(document.body.appendChild(document.createElement('div')))
 function Harness(){useWebSocket();return null}
 try{
  await act(async()=>root.render(<Harness/>))
  await act(async()=>Socket.instances[0].open())
  await act(async()=>Socket.instances[0].receive({type:'CUSTOM',name:'workstep.digital_person_changed',value:{}}))
  assert.equal(changes,1)
  await act(async()=>Socket.instances[0].receive({type:'CUSTOM',name:'workstep.digital_calendar_changed',value:{}}))
  assert.equal(calendarChanges,1)
 }finally{await act(async()=>root.unmount());globalThis.WebSocket=originalSocket;await window.happyDOM.close()}
})

test('agent voice changes notify existing speech consumers on connected clients', async (context) => {
  const { window } = installDomEnvironment()
  const originalSocket = globalThis.WebSocket
  globalThis.WebSocket = Socket as never
  Socket.instances = []
  let changes = 0
  let settings = outputStatus.settings
  context.mock.method(speechOutputApi, 'status', async () => ({ ...outputStatus, settings }))
  invalidateSpeechOutputSettings(new Event('reset'))
  assert.equal((await loadSpeechOutputSettings('voice-test')).mode, 'system')
  window.addEventListener('workstep:speech-output-settings-changed', () => { changes++ })
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  function Harness() { useWebSocket(); return null }
  try {
    await act(async () => root.render(<Harness />))
    await act(async () => Socket.instances[0].open())
    const before = changes
    settings = { ...settings, mode: 'local', model_id: 'moss-nano', voice: 'Junhao' }
    await act(async () => Socket.instances[0].receive({ type: 'CUSTOM', name: 'workstep.speech_output_changed', value: {} }))
    assert.equal(changes, before + 1)
    assert.equal((await loadSpeechOutputSettings('voice-test')).voice, 'Junhao')
  } finally {
    await act(async () => root.unmount())
    globalThis.WebSocket = originalSocket
    await window.happyDOM.close()
  }
})

test('gateway flapping exhausts three retries, stays paused on resume, and only retries manually', async (context) => {
  const { window } = installDomEnvironment()
  window.happyDOM.setURL('https://gateway.test/workspace/device/chat')
  const originalSocket = globalThis.WebSocket
  const originalProject = useProjectStore.getState()
  useProjectStore.setState({ activeProject: null })
  globalThis.WebSocket = Socket as never
  Socket.instances = []
  context.mock.timers.enable({ apis: ['setTimeout', 'setInterval'] })
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  function Harness() { useWebSocket(); return null }
  try {
    await act(async () => root.render(<Harness />))
    for (const delay of [1000, 2000, 4000]) {
      await act(async () => { Socket.instances.at(-1)!.open(); Socket.instances.at(-1)!.close() })
      await act(async () => context.mock.timers.tick(delay))
    }
    await act(async () => { Socket.instances.at(-1)!.open(); Socket.instances.at(-1)!.close() })
    assert.equal(Socket.instances.length, 4)
    assert.equal(useGatewayRecoveryStore.getState().paused, true)
    assert.equal(useGatewayRecoveryStore.getState().dialogOpen, true)
    await act(async () => useGatewayRecoveryStore.getState().dismiss())
    await act(async () => {
      for (const name of ['online', 'focus', 'workstep:resume']) window.dispatchEvent(new window.Event(name))
      flushWsSubscriptionNow()
      context.mock.timers.tick(120000)
    })
    assert.equal(Socket.instances.length, 4, 'dismissal and resume cannot bypass the retry budget')
    await act(async () => useGatewayRecoveryStore.getState().retry())
    assert.equal(Socket.instances.length, 5)
    assert.equal(useGatewayRecoveryStore.getState().paused, false)
  } finally {
    await act(async () => root.unmount())
    context.mock.timers.reset()
    useGatewayRecoveryStore.getState().retry()
    globalThis.WebSocket = originalSocket
    useProjectStore.setState(originalProject)
    await window.happyDOM.close()
  }
})

test('a stable gateway socket resets the budget and silent connection timeouts also exhaust it', async (context) => {
  const { window } = installDomEnvironment()
  window.happyDOM.setURL('https://gateway.test/workspace/device/chat')
  const originalSocket = globalThis.WebSocket
  const originalProject = useProjectStore.getState()
  useProjectStore.setState({ activeProject: null })
  globalThis.WebSocket = Socket as never
  Socket.instances = []
  context.mock.timers.enable({ apis: ['setTimeout', 'setInterval'] })
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  function Harness() { useWebSocket(); return null }
  try {
    await act(async () => root.render(<Harness />))
    await act(async () => Socket.instances.at(-1)!.close())
    await act(async () => context.mock.timers.tick(1000))
    const stable = Socket.instances.at(-1)!
    await act(async () => stable.open())
    await act(async () => context.mock.timers.tick(20000))
    await act(async () => stable.receive({ type: 'pong', nonce: stable.sent.at(-1)!.nonce }))
    await act(async () => context.mock.timers.tick(10000))
    await act(async () => stable.close())
    for (const delay of [1000, 2000, 4000]) {
      await act(async () => context.mock.timers.tick(delay))
      await act(async () => context.mock.timers.tick(10000))
    }
    assert.equal(Socket.instances.length, 5, 'stable recovery grants a fresh three-attempt budget')
    assert.equal(useGatewayRecoveryStore.getState().paused, true)
  } finally {
    await act(async () => root.unmount())
    context.mock.timers.reset()
    useGatewayRecoveryStore.getState().retry()
    globalThis.WebSocket = originalSocket
    useProjectStore.setState(originalProject)
    await window.happyDOM.close()
  }
})

test('latency reuses heartbeat and resume pings, ignores stale pongs, and clears on reconnect', async (context) => {
  const { window } = installDomEnvironment()
  const originalSocket = globalThis.WebSocket
  const originalProject = useProjectStore.getState()
  useProjectStore.setState({ activeProject: null })
  globalThis.WebSocket = Socket as never
  Socket.instances = []
  let now = 0
  context.mock.method(window.performance, 'now', () => now)
  context.mock.timers.enable({ apis: ['setTimeout', 'setInterval'] })
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  function Harness() { useWebSocket(); return null }
  try {
    await act(async () => root.render(<Harness />))
    const socket = Socket.instances[0]
    await act(async () => socket.open())
    assert.equal(useWebSocketConnectionStore.getState().latencyMs, null)
    assert.equal(socket.sent.filter(frame => frame.type === 'ping').length, 0)
    await act(async () => context.mock.timers.tick(20000))
    const ping = socket.sent.at(-1)!
    assert.equal(ping.type, 'ping')
    now = 127.6
    await act(async () => socket.receive({ type: 'pong', nonce: -1 }))
    assert.equal(useWebSocketConnectionStore.getState().latencyMs, null)
    await act(async () => socket.receive({ type: 'pong', nonce: ping.nonce }))
    assert.equal(useWebSocketConnectionStore.getState().latencyMs, 128)
    now = 1000
    await act(async () => socket.receive({ type: 'pong', nonce: ping.nonce }))
    assert.equal(useWebSocketConnectionStore.getState().latencyMs, 128, 'duplicate pong cannot replace a sample')
    await act(async () => flushWsSubscriptionNow())
    const resumePing = socket.sent.at(-1)!
    now += 45
    await act(async () => socket.receive({ type: 'pong', nonce: resumePing.nonce }))
    assert.equal(useWebSocketConnectionStore.getState().latencyMs, 45)
    assert.equal(Socket.instances.length, 1, 'measurement must not create another connection')
    assert.equal(socket.sent.filter(frame => frame.type === 'ping').length, 2, 'only existing heartbeat and resume pings are used')
    await act(async () => { flushWsSubscriptionNow(); context.mock.timers.tick(3000) })
    assert.equal(Socket.instances.length, 2)
    assert.deepEqual(useWebSocketConnectionStore.getState(), { connected: false, latencyMs: null })
    await act(async () => socket.receive({ type: 'pong', nonce: resumePing.nonce }))
    assert.equal(useWebSocketConnectionStore.getState().latencyMs, null)
  } finally {
    await act(async () => root.unmount())
    context.mock.timers.reset()
    globalThis.WebSocket = originalSocket
    useProjectStore.setState(originalProject)
    await window.happyDOM.close()
  }
})

test('Android receives the scoped project ID and name needed to reuse a gateway conversation', async () => {
  const { window } = installDomEnvironment()
  window.happyDOM.setURL('https://gateway.test/workspace/device/chat?project=Demo&session=s')
  const originalSocket = globalThis.WebSocket
  const originalState = useProjectStore.getState()
  const sent: Record<string, unknown>[] = []
  window.WorkStepAndroid = { postMessage: raw => sent.push(JSON.parse(raw)) }
  useProjectStore.setState({ activeProject: { id: 'p', name: 'Demo', path: '', steps: {}, workflows: [] } })
  globalThis.WebSocket = Socket as never
  Socket.instances = []
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  function Harness() { useWebSocket(); return null }
  try {
    await act(async () => root.render(<Harness />))
    assert.deepEqual(sent.find(message => message.type === 'project'), {
      type: 'project', projectId: 'gateway/device/p', projectName: 'Demo',
    })
  } finally {
    await act(async () => root.unmount())
    useProjectStore.setState(originalState)
    globalThis.WebSocket = originalSocket
    await window.happyDOM.close()
  }
})

test('focusing task messages probes the live socket without reconnecting or refreshing data', async (context) => {
  const { window } = installDomEnvironment()
  const originalSocket = globalThis.WebSocket
  let refreshes = 0
  let recoveries = 0
  const recovered = () => recoveries++
  context.mock.method(useProjectStore.getState(), 'refreshProjects', () => { refreshes++ })
  context.mock.method(useTaskStore.getState(), 'fetchTasks', async () => { refreshes++ })
  context.mock.method(useChatListStore.getState(), 'refreshSessions', () => { refreshes++ })
  globalThis.WebSocket = Socket as never
  Socket.instances = []
  window.addEventListener('workstep:reconnected', recovered)
  context.mock.timers.enable({ apis: ['setTimeout', 'setInterval'] })
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  function Harness() { useWebSocket(); return <button>任务消息</button> }
  const focus = async () => act(async () => {
    window.dispatchEvent(new window.Event('focus'))
    context.mock.timers.tick(1)
  })
  try {
    await act(async () => root.render(<Harness />))
    const socket = Socket.instances[0]
    await focus()
    assert.equal(Socket.instances.length, 1, 'focus preserves a connecting socket')
    await act(async () => socket.open())
    for (let i = 0; i < 3; i++) {
      await focus()
      assert.equal(Socket.instances.length, 1, 'returning from DevTools must preserve the connection')
      const ping = socket.sent.at(-1)!
      assert.equal(ping.type, 'ping')
      await act(async () => socket.receive({ type: 'pong', nonce: ping.nonce }))
      await act(async () => context.mock.timers.tick(3000))
    }
    assert.equal(refreshes, 0)
    assert.equal(recoveries, 0, 'healthy focus must not broadcast a global data refresh')
    await focus()
    await act(async () => context.mock.timers.tick(2000))
    await focus()
    await act(async () => context.mock.timers.tick(1000))
    assert.equal(Socket.instances.length, 2, 'repeated focus must not postpone recovery of a dead socket')
  } finally {
    await act(async () => root.unmount())
    context.mock.timers.reset()
    globalThis.WebSocket = originalSocket
    window.removeEventListener('workstep:reconnected', recovered)
    await window.happyDOM.close()
  }
})

test('remote metadata subscription merges snapshots with no catalog or single-project HTTP refresh', async (context) => {
  const { window } = installDomEnvironment()
  const originalSocket = globalThis.WebSocket
  const originalState = useProjectStore.getState()
  const originalSubscription = useWsSubscriptionStore.getState()
  const remote = { id: 'remote:metadata', name: 'Remote', type: 'remote' as const,
    path: '', steps: {}, workflows: [], connection_status: 'connected' as const }
  let catalogCalls = 0
  let snapshotCalls = 0
  useProjectStore.setState({ projects: [remote], activeProject: remote, activeWorkflowId: null,
    fetchProjects: async () => { catalogCalls++ }, fetchRemoteProject: async () => { snapshotCalls++ } })
  useWsSubscriptionStore.setState({ remoteProjectIds: [remote.id], chatProjectIds: ['remote:chat-pane'] })
  globalThis.WebSocket = Socket as never
  Socket.instances = []
  context.mock.timers.enable({ apis: ['setTimeout', 'setInterval'] })
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  function Harness() { useWebSocket(); return null }
  try {
    await act(async () => root.render(<Harness />))
    const socket = Socket.instances[0]
    await act(async () => socket.open())
    assert.deepEqual(socket.sent[0].remote_project_ids, [remote.id, 'remote:chat-pane'])
    await act(async () => useWsSubscriptionStore.setState({ chatProjectIds: [] }))
    assert.deepEqual(socket.sent.at(-1)?.remote_project_ids, [remote.id], 'closing remote chat panes preserves the sidebar subscription')
    await act(async () => socket.receive({ type: 'CUSTOM', name: 'workstep.remote_project_status', project_id: remote.id,
      value: { project_id: remote.id, status: 'updated', project: { ...remote,
        workflows: [{ id: 'flow', name: 'Updated flow', is_default: true, nodeCount: 1 }] } } }))
    assert.equal(useProjectStore.getState().activeProject?.workflows[0].id, 'flow')
    assert.equal(catalogCalls, 0)
    assert.equal(snapshotCalls, 0)
    await act(async () => socket.receive({ type: 'CUSTOM', name: 'workstep.remote_project_status',
      value: { project_id: 'remote:inactive', status: 'updated' } }))
    await act(async () => socket.receive({ type: 'CUSTOM', name: 'workstep.remote_project_status',
      value: { project_id: remote.id, status: 'updated' } }))
    assert.equal(snapshotCalls, 0, 'legacy status events wait for a manual project click')
    let taskCalls = 0
    let chatCalls = 0
    context.mock.method(useTaskStore.getState(), 'fetchTasks', async () => { taskCalls++ })
    context.mock.method(useChatListStore.getState(), 'refreshSessions', () => { chatCalls++ })
    await act(async () => socket.receive({ type: 'CUSTOM', name: 'workstep.remote_project_status',
      value: { project_id: remote.id, status: 'connected', project: remote } }))
    await act(async () => {
      window.dispatchEvent(new window.Event('workstep:resume'))
      context.mock.timers.tick(1)
      context.mock.timers.tick(3000)
    })
    await act(async () => Socket.instances[1].open())
    assert.equal(taskCalls, 0, 'remote reconnect does not load tasks automatically')
    assert.equal(chatCalls, 0, 'remote reconnect does not load conversations automatically')
  } finally {
    await act(async () => root.unmount())
    context.mock.timers.reset()
    globalThis.WebSocket = originalSocket
    useProjectStore.setState(originalState)
    useWsSubscriptionStore.setState(originalSubscription)
    await window.happyDOM.close()
  }
})

test('foreground recovery replaces stale sockets, restores subscriptions and refreshes data', async (context) => {
  const { window } = installDomEnvironment()
  const originalSocket = globalThis.WebSocket
  const originalTasks = useTaskStore.getState().fetchTasks
  const originalRefresh = useChatListStore.getState().refreshSessions
  const originalProject = useProjectStore.getState().activeProject
  const originalProjects = useProjectStore.getState().fetchProjects
  let refreshes = 0
  let recoveries = 0
  const recovered = () => recoveries++
  window.addEventListener('workstep:reconnected', recovered)
  globalThis.WebSocket = Socket as never
  Socket.instances = []
  useProjectStore.setState({ activeProject: { id: 'p' } as never })
  useProjectStore.setState({ fetchProjects: async () => {} })
  useTaskStore.setState({ fetchTasks: async () => {} })
  useChatListStore.setState({ refreshSessions: () => { refreshes++ } })
  useChatSessionStore.setState({ sessions: {} })
  useChatSessionStore.getState().newSession('channel-chat')
  context.mock.timers.enable({ apis: ['setTimeout', 'setInterval'] })
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  function Harness() { useWebSocket(); return null }
  try {
    await act(async () => root.render(<Harness />))
    const first = Socket.instances[0]
    await act(async () => first.open())
    assert.equal(refreshes, 0)
    await act(async () => {
      window.dispatchEvent(new window.Event('workstep:resume'))
      context.mock.timers.tick(1)
      context.mock.timers.tick(3000)
    })
    assert.equal(first.readyState, 3)
    assert.equal(Socket.instances.length, 2)
    const second = Socket.instances[1]
    await act(async () => second.open())
    assert.ok((second.sent[0].session_ids as string[]).includes('channel-chat'))
    assert.equal(refreshes, 1)
    assert.equal(recoveries, 1)
    await act(async () => second.receive({ type: 'CUSTOM', name: 'workstep.remote_project_status',
      value: { project_id: 'other', status: 'connected' } }))
    assert.equal(recoveries, 1, 'another remote project must not refresh the active conversation')
    await act(async () => second.receive({ type: 'CUSTOM', name: 'workstep.remote_project_status',
      value: { project_id: 'p', status: 'connecting' } }))
    assert.equal(recoveries, 1, 'wait until the remote connection is usable')
    await act(async () => second.receive({ type: 'CUSTOM', name: 'workstep.remote_project_status',
      value: { project_id: 'p', status: 'connected' } }))
    assert.equal(recoveries, 2, 'remote transport recovery must restore conversation history even when the browser socket stays open')
    assert.equal(refreshes, 2, 'remote transport recovery also refreshes independent chat sessions')
    // 会话事件按帧合并应用（见 useWebSocket 的 chatEventQueue），断言前先放行一帧。
    const nextFrame = () => new Promise<void>(resolve => requestAnimationFrame(() => resolve()))
    await act(async () => {
      second.receive({ type: 'TEXT_MESSAGE_CHUNK', channel: 'session_chat', session_id: 'channel-chat', messageId: 'm', delta: '实时正文' })
      first.onclose?.() // A delayed callback from the old socket must not reconnect again.
      context.mock.timers.tick(1000)
      await nextFrame()
    })
    assert.equal(Socket.instances.length, 2)
    assert.equal(useChatSessionStore.getState().sessions['channel-chat'].messages[0].content, '实时正文')
    await act(async () => {
      second.receive({ type: 'TEXT_MESSAGE_CHUNK', channel: 'channel_chat',
        session_id: 'channel-chat', messageId: 'channel-reply', delta: '渠道实时正文' })
      await nextFrame()
    })
    assert.equal(useChatSessionStore.getState().sessions['channel-chat'].messages[1]?.content, '渠道实时正文',
      'channel assistant events must reach the currently displayed conversation without reloading')
    await act(async () => context.mock.timers.tick(20000))
    const ping = second.sent.find((frame) => frame.type === 'ping')
    assert.ok(ping)
    await act(async () => second.receive({ type: 'pong', nonce: ping.nonce }))
    await act(async () => context.mock.timers.tick(10000))
    assert.equal(Socket.instances.length, 2)
    const previousPings = second.sent.filter((frame) => frame.type === 'ping').length
    await act(async () => flushWsSubscriptionNow())
    assert.equal(second.sent.filter((frame) => frame.type === 'ping').length, previousPings + 1,
      'sending after idle checks the socket immediately')
    await act(async () => context.mock.timers.tick(3000))
    assert.equal(Socket.instances.length, 3, 'send probe recovers a half-open socket without waiting for the periodic heartbeat')
    await act(async () => Socket.instances[2].open())
    await act(async () => context.mock.timers.tick(10000))
    await act(async () => context.mock.timers.tick(10000))
    await act(async () => context.mock.timers.tick(10000))
    assert.equal(Socket.instances.length, 4, 'missing heartbeat reply replaces a half-open connection')
    await act(async () => Socket.instances[3].open())
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' })
    await act(async () => {
      document.dispatchEvent(new window.Event('visibilitychange'))
      context.mock.timers.tick(1)
    })
    assert.equal(Socket.instances.length, 4)
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' })
    await act(async () => {
      document.dispatchEvent(new window.Event('visibilitychange'))
      window.dispatchEvent(new window.Event('online'))
      context.mock.timers.tick(1)
    })
    assert.equal(Socket.instances.length, 4, 'foreground and network notifications probe before reconnecting')
    await act(async () => context.mock.timers.tick(3000))
    assert.equal(Socket.instances.length, 5, 'foreground and network notifications coalesce into one recovery')
  } finally {
    await act(async () => root.unmount())
    context.mock.timers.reset()
    globalThis.WebSocket = originalSocket
    useTaskStore.setState({ fetchTasks: originalTasks })
    useChatListStore.setState({ refreshSessions: originalRefresh })
    useProjectStore.setState({ activeProject: originalProject })
    useProjectStore.setState({ fetchProjects: originalProjects })
    useChatSessionStore.setState({ sessions: {} })
    window.removeEventListener('workstep:reconnected', recovered)
    await window.happyDOM.close()
  }
})


test('recent cross-project targets receive status-only task and session subscriptions', async (context) => {
  const { window } = installDomEnvironment()
  const originalSocket = globalThis.WebSocket
  const originalGet = taskApi.get
  taskApi.get = async () => ({ status: 'ready' } as Task)
  globalThis.WebSocket = Socket as never
  Socket.instances = []
  context.mock.timers.enable({ apis: ['setTimeout', 'setInterval'] })
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  function Harness() { useWebSocket(); return null }
  try {
    useRecentActivityStore.getState().setTargets([
      { kind: 'task', projectId: 'other-project', id: 'recent-task' },
      { kind: 'session', projectId: 'other-project', id: 'recent-session' },
    ])
    await act(async () => root.render(<Harness />))
    const socket = Socket.instances[0]
    await act(async () => socket.open())
    const subscription = socket.sent[0]
    assert.ok((subscription.status_only_task_ids as string[]).includes('recent-task'))
    assert.ok((subscription.session_ids as string[]).includes('recent-session'))
    assert.ok(!(subscription.task_ids as string[]).includes('recent-task'))
    await act(async () => useRecentActivityStore.getState().setTargets([]))
    const updated = socket.sent.filter(item => item.type === 'subscribe').at(-1)!
    assert.ok(!(updated.status_only_task_ids as string[]).includes('recent-task'))
    assert.ok(!(updated.session_ids as string[]).includes('recent-session'))
  } finally {
    await act(async () => root.unmount())
    useRecentActivityStore.getState().setTargets([])
    context.mock.timers.reset()
    globalThis.WebSocket = originalSocket
    taskApi.get = originalGet
    await window.happyDOM.close()
  }
})

test('atlas accepts knowledge rows from a successful memory CLI call on its subscribed session', async () => {
  const {atlasToolEvent,trackAtlasCalls}=await import('../src/components/digital-person/atlasToolEvents')
  const {window}=installDomEnvironment()
  const original=globalThis.WebSocket
  globalThis.WebSocket=Socket as never
  Socket.instances=[]
  const root=createRoot(document.body.appendChild(document.createElement('div')))
  const results:string[][]=[]
  const accept=trackAtlasCalls('p','s',result=>results.push(result.ids))
  window.addEventListener(atlasToolEvent,event=>accept((event as unknown as CustomEvent).detail))
  function Harness(){useWebSocket();return null}
  try{
    await act(async()=>root.render(<Harness/>))
    const socket=Socket.instances[0]
    const scope={channel:'session_chat',project_id:'p',session_id:'s',messageId:'msg'}
    await act(async()=>{
      socket.open()
      for(const [id,cmd] of [['a','workstep memory search --query test'],['b','echo knowledge:9'],['c','workstep memory search']]){
        socket.receive({...scope,type:'TOOL_CALL_START',toolCallId:id,name:'Bash'})
        socket.receive({...scope,type:'TOOL_CALL_ARGS',toolCallId:id,args:{cmd}})
      }
      const event={...scope,type:'TOOL_CALL_RESULT',output:'knowledge:2 | title\nsee knowledge:9 in prose\nknowledge:4 | second'}
      socket.receive({...event,toolCallId:'a',session_id:'elsewhere'})
      socket.receive({...event,toolCallId:'b'})
      socket.receive({...event,toolCallId:'c',isError:true})
      socket.receive({...event,toolCallId:'a'})
      socket.receive({...event,toolCallId:'a'})
    })
    assert.deepEqual(results,[['knowledge:2','knowledge:4']])
  }finally{
    await act(async()=>root.unmount())
    globalThis.WebSocket=original
    await window.happyDOM.close()
  }
})


test('an open roundtable subscribes and receives public chunks through the real WebSocket hook', async () => {
  const { window } = installDomEnvironment()
  const originalSocket = globalThis.WebSocket
  const originalFetch = globalThis.fetch
  const originalProject = useProjectStore.getState()
  const originalList = useChatListStore.getState()
  useProjectStore.setState({ activeProject: null })
  useChatListStore.setState({ sessionsByProject: {} })
  globalThis.WebSocket = Socket as never
  Socket.instances = []
  const sessionId = 'socket-roundtable'
  globalThis.fetch = async input => Response.json(String(input).includes('/roundtable') ? {
    session_id: sessionId, members: [], topic: null, rounds: [], messages: [], drafts: [],
  } : {})
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  function Harness() { useWebSocket(); useRoundtable('fixture', sessionId, () => {}); return null }
  try {
    await act(async () => root.render(<Harness />))
    const socket = Socket.instances[0]
    await act(async () => socket.open())
    assert.equal(socket.sent.some(frame => frame.type === 'subscribe'
      && Array.isArray(frame.session_ids) && frame.session_ids.includes(sessionId)), true)
    const event = { project_id: 'fixture', session_id: sessionId, channel: 'roundtable',
      messageId: 'live', actor: { id: 'dev', name: '开发' } }
    await act(async () => {
      socket.receive({ ...event, type: 'TEXT_MESSAGE_START', role: 'assistant' })
      socket.receive({ ...event, type: 'TEXT_MESSAGE_CHUNK', delta: '正文正在流式显示。' })
    })
    assert.equal(useRoundtableMessages.getState().sessions[sessionId].messages[0].content, '正文正在流式显示。')
    await act(async () => socket.receive({ ...event, project_id: 'other', type: 'TEXT_MESSAGE_CHUNK', delta: 'wrong project' }))
    assert.equal(useRoundtableMessages.getState().sessions[sessionId].messages[0].content, '正文正在流式显示。')
  } finally {
    await act(async () => root.unmount())
    globalThis.WebSocket = originalSocket
    globalThis.fetch = originalFetch
    useProjectStore.setState(originalProject)
    useChatListStore.setState(originalList)
    await window.happyDOM.close()
  }
})
