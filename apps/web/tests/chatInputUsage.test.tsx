import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import ChatInputUsage from '../src/components/ChatInputUsage'
import EngineQuotaPopover from '../src/components/EngineQuotaPopover'
import { I18nProvider, useLocaleStore } from '../src/i18n'
import { ApiError, engineApi } from '../src/api/client'

test('quota trigger keeps its icon and drops the short label when the selected engine has no quota', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const previousLocale = useLocaleStore.getState().locale
  const entries = [{engine_id: 'codex_sdk', supported: true, quota: {engine_id: 'codex_sdk',
    primary: {used_percent: 25, remaining_percent: 75}}}, {engine_id: 'antigravity', supported: true, quota: null}]
  try {
    useLocaleStore.getState().setLocale('zh-CN')
    await act(async () => root.render(<I18nProvider><EngineQuotaPopover entries={entries}
      selectedEngine="antigravity" /></I18nProvider>))
    const trigger = container.querySelector<HTMLButtonElement>('.engine-quota-trigger')!
    assert.equal(trigger.textContent, '')
    assert.ok(trigger.querySelector('svg[aria-hidden="true"]'), 'the trigger keeps its quota icon instead of the short label')
    assert.equal(trigger.getAttribute('aria-label'), '额度')
    await act(async () => trigger.click())
    assert.ok(container.querySelector('.chat-input-quota-heading'))
    assert.equal(container.querySelector('.chat-input-quota-heading strong') === null, true)
    await act(async () => trigger.click())
    await act(async () => root.render(<I18nProvider><EngineQuotaPopover entries={entries.slice(0, 1)}
      selectedEngine="pydantic_ai" /></I18nProvider>))
    assert.equal(trigger.textContent, '')
    assert.equal(trigger.getAttribute('aria-label'), '额度')
    await act(async () => trigger.click())
    assert.equal(container.querySelector('[data-quota-engine="codex_sdk"] [role="progressbar"]')?.getAttribute('aria-valuenow'), '75')
    assert.equal(trigger.textContent, '')
    await act(async () => trigger.click())
    await act(async () => root.render(<I18nProvider><EngineQuotaPopover entries={entries}
      selectedEngine="codex_sdk" /></I18nProvider>))
    assert.equal(trigger.textContent, '75%')
  } finally {
    await act(async () => root.unmount())
    useLocaleStore.getState().setLocale(previousLocale)
    await window.happyDOM.close()
  }
})

test('quota popover remains inside the visible viewport when the keyboard shrinks and offsets it', async () => {
  const { window } = installDomEnvironment()
  window.happyDOM.setWindowSize({width: 390, height: 740})
  const viewport = new window.EventTarget()
  Object.assign(viewport, {width: 390, height: 420, offsetTop: 30, offsetLeft: 0})
  Object.defineProperty(window, 'visualViewport', {value: viewport, configurable: true})
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  try {
    await act(async () => root.render(<I18nProvider><ChatInputUsage compact quota={{engine_id: 'codex_sdk',
      primary: {used_percent: 10, remaining_percent: 90}}} /></I18nProvider>))
    const wrapper = container.querySelector<HTMLElement>('.chat-input-quota')!
    wrapper.getBoundingClientRect = () => new window.DOMRect(100, 390, 60, 32)
    await act(async () => wrapper.querySelector<HTMLButtonElement>('button')!.click())
    const panel = wrapper.querySelector<HTMLElement>('.engine-quota-panel')!
    assert.equal(panel.style.bottom, '358px')
    assert.equal(panel.style.maxHeight, '336px')
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('account quota displays named windows, classified failures, and the server refresh time', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const original = engineApi.quotas
  const collectedAt = 1795737600
  engineApi.quotas = async (_project, refresh) => ({
    engines: [
      {engine_id: 'codex_sdk', supported: true, status: refresh ? 'unavailable' : 'ok',
        reason: refresh ? 'timeout' : undefined, quota: refresh ? null : {engine_id: 'codex_sdk',
        primary: {window_duration_mins: 10080, used_percent: 0, remaining_percent: 100},
        secondary: {window_duration_mins: 300, used_percent: 5, remaining_percent: 95}}},
      {engine_id: 'antigravity', supported: true, status: 'unavailable', reason: 'invalid_report', quota: null},
    ],
    cached: !refresh, collected_at: collectedAt + (refresh ? 60 : 0), expires_at: collectedAt + 300,
  })
  const render = (conversationKey: string) => <I18nProvider><ChatInputUsage managed compact={false}
    selectedEngine="codex_sdk" projectId="project" conversationKey={conversationKey} /></I18nProvider>
  const refreshTime = () => container.querySelector('.engine-quota-updated')?.getAttribute('datetime')
  try {
    await act(async () => root.render(render('first')))
    await act(async () => container.querySelector<HTMLButtonElement>('.engine-quota-trigger')!.click())
    assert.match(container.textContent || '', /Weekly|每周/)
    assert.match(container.textContent || '', /5.hour|5 小时/i)
    assert.doesNotMatch(container.textContent || '', /10080/)
    assert.equal(refreshTime(), new Date(collectedAt * 1000).toISOString())
    await act(async () => root.render(render('second')))
    assert.equal(refreshTime(), new Date(collectedAt * 1000).toISOString())
    await act(async () => container.querySelector<HTMLButtonElement>('[data-quota-all]')!.click())
    assert.match(container.querySelector('[data-quota-engine="antigravity"]')?.textContent || '', /report.*format|报告格式/i)
    await act(async () => container.querySelector<HTMLButtonElement>('[data-quota-refresh]')!.click())
    assert.equal(refreshTime(), new Date((collectedAt + 60) * 1000).toISOString())
    const codex = container.querySelector('[data-quota-engine="codex_sdk"]')!
    assert.match(codex.textContent || '', /timed out|超时/i)
    assert.ok(!codex.querySelector('[role="progressbar"]'), 'a failed refresh must not display a previous quota meter')
  } finally {
    engineApi.quotas = original
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('quota clears old values on malformed responses and explicit invalidation', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const original = engineApi.quotas
  let response = {} as Awaited<ReturnType<typeof engineApi.quotas>>
  let invalidated = false
  engineApi.quotas = async () => {
    if (invalidated) throw new ApiError('Engine quota query invalidated', 409)
    return response
  }
  const refresh = async () => act(async () => container.querySelector<HTMLButtonElement>('[data-quota-refresh]')!.click())
  const status = () => container.querySelector('[role="status"]')?.textContent || ''
  const emptyMessage = /No engines support quota checks|暂无支持额度查询的引擎/
  try {
    await act(async () => root.render(<I18nProvider><ChatInputUsage managed compact={false} selectedEngine="codex_sdk" /></I18nProvider>))
    await act(async () => container.querySelector<HTMLButtonElement>('.engine-quota-trigger')!.click())
    assert.match(status(), /unavailable|暂时无法查询/i)
    assert.doesNotMatch(status(), emptyMessage)
    response = {cached: false, collected_at: 100, expires_at: 400, engines: [{engine_id: 'codex_sdk', supported: true,
      status: 'ok', quota: {engine_id: 'codex_sdk', primary: {used_percent: 25, remaining_percent: 75}}}]}
    await refresh()
    response = {} as typeof response
    await refresh()
    assert.match(status(), /unavailable|暂时无法查询/i)
    assert.ok(!container.querySelector('[role="progressbar"]'), 'a malformed response must not display a previous quota meter')
    invalidated = true
    await refresh()
    assert.match(status(), /unavailable|暂时无法查询/i)
    assert.doesNotMatch(status(), emptyMessage)
    assert.ok(!container.querySelector('[role="progressbar"]'), 'an invalidated snapshot must not display a quota meter')
    invalidated = false
    response = {cached: false, collected_at: 200, expires_at: 500, engines: []}
    await refresh()
    assert.match(status(), emptyMessage)
    assert.ok(!container.querySelector('[role="progressbar"]'), 'an empty catalog must not display a quota meter')
  } finally {
    engineApi.quotas = original
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('balance-only engines display actual credit balance without inventing a percentage', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  try {
    await act(async () => root.render(<I18nProvider><ChatInputUsage compact quota={{
      engine_id: 'custom', credits: { balance: '12.50', unit: 'USD', unlimited: false },
    }} /></I18nProvider>))
    const quota = container.querySelector<HTMLElement>('.chat-input-quota')
    assert.ok(quota)
    assert.match(quota.textContent || '', /12.50 USD/)
    assert.doesNotMatch(quota.textContent || '', /%/)
    for (const [balance, displayed] of [['875.93000004', '875.93'], ['900', '900.00']]) {
      await act(async () => root.render(<I18nProvider><ChatInputUsage compact quota={{
        engine_id: 'codebuddy', credits: { balance, unlimited: false },
      }} /></I18nProvider>))
      const rendered = container.querySelector('.engine-quota-balance')?.textContent
      assert.equal(rendered?.trim().split(' ').at(-1), displayed)
    }
    await act(async () => root.render(<I18nProvider><ChatInputUsage compact quota={null} /></I18nProvider>))
    assert.ok(container.querySelector('.chat-input-quota') === null)
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('balance-only quota trigger shows the icon with the balance truncated to the ones digit', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const cases: Array<[Record<string, unknown>, string]> = [
    [{ balance: '667.55', unlimited: false }, '667'],
    [{ balance: '12.50', unit: 'USD', unlimited: false }, '12 USD'],
    [{ balance: '900', unlimited: false }, '900'],
    [{ balance: '0', unlimited: true }, ''],
  ]
  try {
    for (const [credits, shown] of cases) {
      await act(async () => root.render(<I18nProvider><ChatInputUsage compact={false} selectedEngine="codebuddy" quota={{
        engine_id: 'codebuddy', credits,
      }} /></I18nProvider>))
      const trigger = container.querySelector('.engine-quota-trigger')
      assert.ok(trigger)
      assert.ok(trigger.querySelector('svg[aria-hidden="true"]'), 'the balance trigger keeps the quota icon')
      assert.equal(trigger.textContent, shown)
    }
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('Antigravity quota shows each model group and native time window', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  try {
    const weekly = {kind:'weekly',used_percent:73.2019931078,remaining_percent:26.7980068922,resets_at:1796181626}
    await act(async () => root.render(<I18nProvider><ChatInputUsage compact={false} selectedEngine="antigravity" quota={{
      engine_id:'antigravity',primary:weekly,
      groups:[{name:'Gemini Models',windows:[weekly]},
        {name:'Claude and GPT models',windows:[{kind:'weekly',used_percent:27,remaining_percent:73},
          {kind:'five-hour',used_percent:13.333940506,remaining_percent:86.666059494}]}],
    }} /></I18nProvider>))
    assert.deepEqual([...container.querySelectorAll('.chat-input-quota-group > strong')].map(e=>e.textContent), ['Gemini Models','Claude and GPT models'])
    assert.deepEqual([...container.querySelectorAll('.engine-quota-meter-row > strong')].map(e => e.textContent), ['27%', '73%', '87%'])
    assert.match(container.querySelector('.chat-input-quota')?.getAttribute('aria-label') || '', /27%/)
    assert.equal(container.querySelector('[role="progressbar"]')?.getAttribute('aria-valuenow'), String(weekly.remaining_percent))
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('quota trigger uses one icon and percentage on desktop and mobile while retaining an accessible label and details', async () => {
  const { window } = installDomEnvironment()
  const container = window.document.body.appendChild(window.document.createElement('div'))
  const root = createRoot(container as never)
  try {
    const render = (compact: boolean) => <I18nProvider><ChatInputUsage
      compact={compact}
      selectedEngine="codex_sdk"
      quota={{ engine_id: 'codex_sdk', primary: { used_percent: 25.4, remaining_percent: 74.6 } }}
    /></I18nProvider>
    await act(async () => root.render(render(true)))
    const quota = container.querySelector('.chat-input-quota') as HTMLElement
    const label = quota.cloneNode(true) as HTMLElement
    label.querySelector('.chat-input-quota-tip')?.remove()
    assert.equal(label.textContent, '75%')
    assert.ok(label.querySelector('svg[aria-hidden="true"]'))
    assert.match(quota.getAttribute('aria-label') || '', /75%/)
    await act(async () => quota.click())
    assert.ok(quota.classList.contains('is-tip-open'))
    assert.ok(quota.querySelector('.engine-quota-top-row'))

    await act(async () => root.render(render(false)))
    const desktopLabel = quota.cloneNode(true) as HTMLElement
    desktopLabel.querySelector('.chat-input-quota-tip')?.remove()
    assert.equal(desktopLabel.textContent, '75%')
    assert.ok(desktopLabel.querySelector('svg[aria-hidden="true"]'))
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('chat usage owns quota and context details in toolbar order', async () => {
  const { window } = installDomEnvironment()
  const container = window.document.body.appendChild(window.document.createElement('div'))
  const root = createRoot(container as never)
  try {
    await act(async () => {
      root.render(<I18nProvider><ChatInputUsage
        compact={false}
        quota={{
          engine_id: 'codex_sdk',
          primary: { used_percent: 25, remaining_percent: 75 },
          secondary: { used_percent: 50, remaining_percent: 50 },
          individual_limit: { used: 2, limit: 10, remaining_percent: 79.6 },
        }}
        context={{ used: 250, total: 1000, percent: 25 }}
      /></I18nProvider>)
    })
    const quota = container.querySelector('.chat-input-quota') as HTMLElement
    const context = container.querySelector('.chat-input-context-breakdown-wrap') as HTMLElement
    assert.ok(quota)
    assert.ok(context)
    assert.ok(quota.compareDocumentPosition(context) & window.Node.DOCUMENT_POSITION_FOLLOWING)
    assert.match(quota.textContent || '', /75/)
    assert.match(quota.textContent || '', /50/)
    assert.match(quota.querySelector('.engine-quota-balance')?.textContent || '', /80%/)
    assert.equal(context.querySelector('.chat-input-context-ring-value')?.getAttribute('stroke-dasharray'), '25 100')

    await act(async () => quota.click())
    assert.ok(quota.classList.contains('is-tip-open'))
    await act(async () => context.click())
    assert.ok(context.classList.contains('is-tip-open'))
    await act(async () => window.document.body.click())
    assert.equal(quota.classList.contains('is-tip-open'), false)
    assert.equal(context.classList.contains('is-tip-open'), false)
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})


test('unified quota cards keep failures visible, show remaining meters and filter to the selected engine', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  try {
    await act(async () => root.render(<I18nProvider><ChatInputUsage compact={false} selectedEngine="custom" entries={[
      {engine_id: 'custom', name: 'Custom', supported: true, status: 'ok', quota: {engine_id: 'custom', groups: [
        {name: 'Gemini', windows: [{kind: 'weekly', remaining_percent: 83, used_percent: 17}]},
      ]}},
      {engine_id: 'other', supported: true, status: 'unauthenticated', quota: null},
    ]} /></I18nProvider>))
    await act(async () => (container.querySelector('.chat-input-quota') as HTMLElement).click())
    assert.equal(container.querySelectorAll('[data-quota-engine]').length, 1)
    assert.equal(container.querySelector('[role="progressbar"]')?.getAttribute('aria-valuenow'), '83')
    await act(async () => (container.querySelector('[data-quota-all]') as HTMLButtonElement).click())
    assert.equal(container.querySelectorAll('[data-quota-engine]').length, 2)
    assert.match(container.textContent || '', /Sign in required|登录/)
    assert.equal(container.querySelector('.chat-input-quota')?.classList.contains('is-tip-open'), true)
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('switching selected engine refocuses the quota popover while keeping all-engine view available', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const entries = [
    { engine_id: 'codex_sdk', supported: true, status: 'ok' as const, quota: { engine_id: 'codex_sdk', primary: { remaining_percent: 82, used_percent: 18 } } },
    { engine_id: 'antigravity', supported: true, status: 'ok' as const, quota: { engine_id: 'antigravity', primary: { remaining_percent: 61, used_percent: 39 } } },
  ]
  try {
    await act(async () => root.render(<I18nProvider><ChatInputUsage compact={false} selectedEngine="codex_sdk" entries={entries} /></I18nProvider>))
    await act(async () => (container.querySelector('.engine-quota-trigger') as HTMLButtonElement).click())
    assert.deepEqual([...container.querySelectorAll('[data-quota-engine]')].map(n => n.getAttribute('data-quota-engine')), ['codex_sdk'])
    await act(async () => (container.querySelector('[data-quota-all]') as HTMLButtonElement).click())
    assert.deepEqual([...container.querySelectorAll('[data-quota-engine]')].map(n => n.getAttribute('data-quota-engine')), ['codex_sdk', 'antigravity'])
    await act(async () => root.render(<I18nProvider><ChatInputUsage compact={false} selectedEngine="antigravity" entries={entries} /></I18nProvider>))
    assert.deepEqual([...container.querySelectorAll('[data-quota-engine]')].map(n => n.getAttribute('data-quota-engine')), ['antigravity'])
    // Non-quota selected engine falls back to showing all eligible engines.
    await act(async () => root.render(<I18nProvider><ChatInputUsage compact={false} selectedEngine="pydantic_ai" entries={entries} /></I18nProvider>))
    assert.deepEqual([...container.querySelectorAll('[data-quota-engine]')].map(n => n.getAttribute('data-quota-engine')), ['codex_sdk', 'antigravity'])
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('shared ChatInput exposes the unified quota button for session, task creation, and task detail while skipping share projects', async () => {
  const { window } = installDomEnvironment()
  const { default: ChatInput } = await import('../src/components/ChatInput')
  const { engineApi } = await import('../src/api/client')
  const originalQuotas = engineApi.quotas
  const fetched: Array<[string, boolean]> = []
  engineApi.quotas = async (project = '', refresh = false) => {
    fetched.push([project, refresh])
    return {
      engines: [
        { engine_id: 'codex_sdk', supported: true, status: 'ok', quota: { engine_id: 'codex_sdk', primary: { remaining_percent: 78, used_percent: 22 } } },
        { engine_id: 'antigravity', supported: true, status: 'ok', quota: { engine_id: 'antigravity', primary: { remaining_percent: 65, used_percent: 35 } } },
      ],
      cached: false, collected_at: 1, expires_at: 301,
    }
  }
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  try {
    // 1. Task creation composer (projectId only, no sessionId/taskId)
    await act(async () => root.render(<I18nProvider><ChatInput value="" onChange={() => {}} onSend={() => {}} projectId="proj-create" /></I18nProvider>))
    assert.ok(container.querySelector('.chat-input-quota') !== null)
    // 2. Task detail composer (projectId + taskId + selected step engine)
    await act(async () => root.render(<I18nProvider><ChatInput value="" onChange={() => {}} onSend={() => {}} projectId="proj-detail" taskId="task-1" skillEngine="antigravity" /></I18nProvider>))
    assert.ok(container.querySelector('.chat-input-quota') !== null)
    assert.match(container.querySelector('.engine-quota-trigger')?.textContent || '', /65%/)
    // 3. Shared task composer must not query host quotas
    const countBeforeShare = fetched.length
    await act(async () => root.render(<I18nProvider><ChatInput value="" onChange={() => {}} onSend={() => {}} projectId="share:tok-1" taskId="task-1" /></I18nProvider>))
    assert.equal(fetched.length, countBeforeShare)
    assert.ok(container.querySelector('.chat-input-quota') === null)
  } finally {
    engineApi.quotas = originalQuotas
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('ChatInput without an engine configuration keeps the only returned quota in the dialog', async () => {
  const { window } = installDomEnvironment()
  const { default: ChatInput } = await import('../src/components/ChatInput')
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const originalQuotas = engineApi.quotas
  const previousLocale = useLocaleStore.getState().locale
  engineApi.quotas = async () => ({
    engines: [{engine_id: 'codex_sdk', supported: true, status: 'ok', quota: {engine_id: 'codex_sdk',
      primary: {used_percent: 25, remaining_percent: 75}}}],
    cached: false, collected_at: 1, expires_at: 301,
  })
  try {
    useLocaleStore.getState().setLocale('zh-CN')
    for (const width of [1440, 390]) {
      await act(async () => {
        window.happyDOM.setWindowSize({width, height: 740})
        root.render(<I18nProvider><ChatInput key={width} value="" onChange={() => {}}
          onSend={() => {}} projectId="proj-no-engine" sessionId="session-no-engine" /></I18nProvider>)
      })
      const trigger = container.querySelector<HTMLButtonElement>('.engine-quota-trigger')!
      assert.equal(trigger.textContent, '')
      assert.equal(trigger.getAttribute('aria-label'), '额度')
      assert.ok(trigger.querySelector('svg[aria-hidden="true"]'), 'the quota icon shows at every composer width')
      await act(async () => trigger.click())
      assert.equal(trigger.getAttribute('aria-expanded'), 'true')
      assert.equal(container.querySelector('[data-quota-engine="codex_sdk"] [role="progressbar"]')?.getAttribute('aria-valuenow'), '75')
    }
  } finally {
    engineApi.quotas = originalQuotas
    await act(async () => root.unmount())
    useLocaleStore.getState().setLocale(previousLocale)
    await window.happyDOM.close()
  }
})

test('quota engine filter is an accessible tablist with roving focus, arrow keys and a linked panel', async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const entries = [
    { engine_id: 'codex_sdk', supported: true, status: 'ok' as const, quota: { engine_id: 'codex_sdk', primary: { remaining_percent: 82, used_percent: 18 } } },
    { engine_id: 'antigravity', supported: true, status: 'ok' as const, quota: { engine_id: 'antigravity', primary: { remaining_percent: 61, used_percent: 39 } } },
  ]
  try {
    await act(async () => root.render(<I18nProvider><ChatInputUsage compact={false} selectedEngine="codex_sdk" entries={entries} /></I18nProvider>))
    await act(async () => (container.querySelector('.engine-quota-trigger') as HTMLButtonElement).click())
    const list = container.querySelector('[role="tablist"].engine-quota-tabs') as HTMLElement
    assert.ok(list)
    const tabs = [...list.querySelectorAll<HTMLButtonElement>('[role="tab"]')]
    assert.equal(tabs.length, 2)
    assert.deepEqual(tabs.map(tab => tab.getAttribute('aria-selected')), ['true', 'false'])
    assert.deepEqual(tabs.map(tab => tab.tabIndex), [0, -1])
    assert.ok(list.querySelector('[aria-pressed]') === null)
    const panel = container.querySelector('.engine-quota-cards') as HTMLElement
    assert.equal(panel.getAttribute('role'), 'tabpanel')
    assert.equal(tabs[0].getAttribute('aria-controls'), panel.id)
    assert.equal(panel.getAttribute('aria-labelledby'), tabs[0].id)

    await act(async () => { tabs[0].dispatchEvent(new window.KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true })) })
    const after = [...container.querySelectorAll<HTMLButtonElement>('.engine-quota-tabs [role="tab"]')]
    assert.deepEqual(after.map(tab => tab.getAttribute('aria-selected')), ['false', 'true'])
    assert.equal(container.querySelectorAll('[data-quota-engine]').length, 2)
    assert.equal(panel.getAttribute('aria-labelledby'), after[1].id)
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})


test('account quota follows the selected provider without re-querying per provider', async () => {
  const {window} = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const original = engineApi.quotas
  const accounts = [
    {engine_id: 'codex', provider_id: 'prov_work', name: '工作', supported: true,
      quota: {engine_id: 'codex', primary: {used_percent: 25, remaining_percent: 75}}},
    {engine_id: 'codex', provider_id: 'prov_personal', name: '个人', supported: true,
      quota: {engine_id: 'codex', primary: {used_percent: 65, remaining_percent: 35}}},
  ]
  const requests: Array<string | undefined> = []
  engineApi.quotas = async (_project, _refresh, target) => {
    requests.push(target?.all ? 'all' : target?.providerId)
    return {engines: target?.all ? accounts : accounts.filter(account => account.provider_id === target?.providerId),
      cached: true, collected_at: 1, expires_at: 301}
  }
  try {
    const render = async (selectedProvider: string) => act(async () => root.render(
      <I18nProvider><ChatInputUsage compact managed selectedEngine="codex" selectedProvider={selectedProvider} /></I18nProvider>
    ))
    await render('prov_work')
    assert.match(container.querySelector('.engine-quota-trigger')?.textContent || '', /75%/)
    await render('prov_personal')
    assert.match(container.querySelector('.engine-quota-trigger')?.textContent || '', /35%/)
    await act(async () => container.querySelector<HTMLButtonElement>('.engine-quota-trigger')!.click())
    await act(async () => container.querySelector<HTMLButtonElement>('[data-quota-all]')!.click())
    // A single full-set request serves every provider switch and the 全部 tab.
    // Narrowing per provider used to cost one upstream round trip each time.
    assert.deepEqual(requests, ['all'])
    assert.deepEqual(Array.from(container.querySelectorAll('[role="progressbar"]'))
      .map(item => item.getAttribute('aria-valuenow')), ['75', '35'])
  } finally {
    engineApi.quotas = original
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})


test('inline and chat quota show only remaining reset units before the percentage', async (context) => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const previousLocale = useLocaleStore.getState().locale
  const now = 1796000000
  context.mock.method(Date, 'now', () => now * 1000)
  const remaining = [26 * 3600 + 3 * 60, 4 * 3600 + 7 * 60, 17 * 60, 27, -1, null]
  const entries = [{ engine_id: 'codex', supported: true, status: 'ok' as const, quota: {
    engine_id: 'codex',
    groups: [{ name: 'Codex', windows: remaining.map((seconds, i) => ({
      label: `Window ${i}`, remaining_percent: 75, used_percent: 25,
      resets_at: seconds === null ? null : now + seconds,
    })) }],
  } }]
  try {
    useLocaleStore.getState().setLocale('zh-CN')
    for (const inline of [false, true]) {
      await act(async () => root.render(<I18nProvider><EngineQuotaPopover entries={entries}
        selectedEngine="codex" inline={inline} /></I18nProvider>))
      if (!inline) await act(async () => container.querySelector<HTMLButtonElement>('.engine-quota-trigger')!.click())
      const resets = [...container.querySelectorAll('.engine-quota-window-info')].map(row => {
        const reset = row.querySelector('.engine-quota-reset')
        // The percentage sits on the bar's own row; the info row keeps only the
        // window name and its compact countdown.
        if (reset) {
          assert.equal(row.parentElement?.querySelector('.engine-quota-meter-row > strong')?.textContent, '75%')
        }
        return reset?.textContent || ''
      })
      assert.deepEqual(resets, ['1天 2小时 3分后重置', '4小时 7分后重置', '17分后重置', '不到 1 分钟后重置', '', ''])
    }
  } finally {
    await act(async () => root.unmount())
    useLocaleStore.getState().setLocale(previousLocale)
    container.remove()
    await window.happyDOM.close()
  }
})
