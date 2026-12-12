import { ApiError } from '../src/api/transport'
import ChatInput from '../src/components/ChatInput'
import CoordinatorConfigBar from '../src/components/CoordinatorConfigBar'
import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import MessageResponseFooter from '../src/components/MessageResponseFooter'
import { I18nProvider, useLocaleStore } from '../src/i18n'
import Settings from '../src/pages/ModelPricingSettings'
import { engineApi, systemSettingsApi } from '../src/api/client'
import { modelOrchestrationApi } from '../src/api/modelOrchestration'

/* 编排回合的消息页脚：徽标、切换标签与链路径浮层的真实渲染。 */

const SYNTHETIC_CHAIN = {
  revision: 1,
  entries: [
    { engine_id: 'claude', providers: [{ provider_id: 'provider-a', enabled: true, quota_threshold: 0 }] },
    { engine_id: 'codex_sdk', providers: [{ provider_id: 'provider-b', enabled: true, quota_threshold: 0 }] },
  ],
}

test('orchestration footer uses the input quota icon and shows switch reasons only in the popover', async (context) => {
  const { document } = installDomEnvironment()
  useLocaleStore.setState({ locale: 'zh-CN' })
  const read = context.mock.method(modelOrchestrationApi, 'getConfig', async () => SYNTHETIC_CHAIN)

  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  await act(async () => {
    root.render(
      <I18nProvider>
        <MessageResponseFooter
          content=""
          engine="codex_sdk"
          model="gpt-5"
          orchestration={{
            authorized: true,
            path: [
              { engine_id: 'claude', provider_id: 'archived-account', reason: 'quota' },
              { engine_id: 'codex_sdk', provider_id: 'provider-b', reason: 'selected' },
            ],
            switch: {
              from_engine: 'claude',
              from_provider: 'provider-a',
              to_engine: 'codex_sdk',
              to_provider: 'provider-b',
              reason: 'quota',
            },
          }}
        />
      </I18nProvider>,
    )
  })
  try {
    const badge = container.querySelector<HTMLButtonElement>('.message-response-orchestration-badge')
    assert.ok(badge, 'orchestration badge must render')
    assert.ok(container.querySelector('.footer-usage-summary + .message-response-orchestration'))
    assert.ok(badge.querySelector('svg.lucide-circle-dollar-sign'))
    assert.equal(badge.textContent, '')
    assert.equal(badge.getAttribute('aria-label'), '查看模型调用路径')

    assert.doesNotMatch(container.textContent ?? '', /额度不足|已切换/)

    // 点击徽标展开链路径浮层，当前端点高亮。
    await act(async () => { badge?.click() })
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)) })
    const popover = container.querySelector('.message-response-chain-popover')
    assert.ok(popover, 'chain popover must open on badge click')
    assert.match(popover.textContent ?? '', /模型调用路径.*gpt-5.*额度不足/)
    const current = container.querySelector('.message-response-chain-popover-item.is-current')
    assert.equal(read.mock.callCount(), 0)
    assert.match(container.textContent ?? '', /archived-account/)
    assert.ok(current, 'current engine entry must be highlighted')
    assert.equal(badge?.getAttribute('aria-expanded'), 'true')
  } finally {
    await act(async () => { root.render(null) })
  }
})

test('fixed-model message footer renders no orchestration segment', async () => {
  const { document } = installDomEnvironment()
  useLocaleStore.setState({ locale: 'zh-CN' })
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  await act(async () => {
    root.render(
      <I18nProvider>
        <MessageResponseFooter content="" engine="claude" model="claude-x" />
      </I18nProvider>,
    )
  })
  try {
    assert.equal(container.querySelector('.message-response-orchestration'), null)
  } finally {
    await act(async () => { root.render(null) })
  }
})

test('compact account rows save independent checked model lists and move disabled engines last', async context => {
  const { document } = installDomEnvironment()
  useLocaleStore.setState({ locale: 'zh-CN' })
  const config = { ...SYNTHETIC_CHAIN, enabled_default: false, version: 1,
    entries: SYNTHETIC_CHAIN.entries.map(entry => ({ ...entry, enabled: true })) }
  context.mock.method(modelOrchestrationApi, 'getConfig', async () => config)
  context.mock.method(modelOrchestrationApi, 'providerOptions', async (id: string) => ({
    options: [{ provider_id: id === 'claude' ? 'provider-a' : 'provider-b', name: id, kind: id === 'claude' ? 'account' : 'api' }],
  }))
  context.mock.method(engineApi, 'list', async () => ({ engines: config.entries.map(e => ({
    id: e.engine_id, installed: true, supports_coordinator: true, verified: true,
  })) }))
  context.mock.method(engineApi, 'models', async () => ({ models: [{ id: 'main' }, { id: 'plan' }, ...Array.from({ length: 20 }, (_, i) => ({ id: 'other-' + i }))] }))
  context.mock.method(systemSettingsApi, 'modelSettings', async () => ({
    providers: [], engines: [], standalone_models: [], prices: [], notes: [], currency: "USD", usd_to_cny_rate: 7,
  }))
  context.mock.method(engineApi, 'quotas', async () => ({ engines: [
    { engine_id: 'claude', provider_id: 'provider-a', quota: { primary: { remaining_percent: 0 } } },
  ] }))
  const save = context.mock.method(modelOrchestrationApi, 'saveConfig', async () => config)
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  try {
    await act(async () => root.render(<I18nProvider><Settings /></I18nProvider>))
    const tabs = container.querySelectorAll<HTMLButtonElement>('[role=tab]')
    assert.deepEqual(Array.from(tabs, tab => tab.textContent), ['基本设置', '编排设置'])
    await act(async () => tabs[1].click())
    const guide = container.querySelector('.orch-settings > .orch-guide:first-child')
    assert.ok(guide?.querySelector('img')?.src.endsWith('orchestration-welcome.webp'))
    assert.match(guide.textContent ?? '', /额度不足.*供应商.*引擎/)
    assert.ok(container.querySelector('.orch-meta')?.textContent?.includes('无可用供应商'))
    assert.ok(container.querySelector('.orch-quota')?.textContent?.includes('额度不足'))
    assert.deepEqual(Array.from(container.querySelectorAll('.orch-kind'), item => item.textContent), ['账号', 'API'])
    assert.equal(container.querySelectorAll('.orch-selected').length, 2)
    const add = container.querySelectorAll<HTMLButtonElement>('.orch-add-model')
    for (const button of add) {
      await act(async () => button.click())
      const choices = () => document.querySelectorAll<HTMLInputElement>('.orch-choices input[type=checkbox]')
      assert.equal(choices().length, 21)
      const search = document.querySelector<HTMLInputElement>('.orch-picker input[type=search]')!
      await act(async () => {
        Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')!.set!.call(search, 'PLAN')
        search.dispatchEvent(new window.Event('input', { bubbles: true }))
      })
      assert.equal(choices().length, 1)
      await act(async () => choices()[0].click())
      await act(async () => {
        Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')!.set!.call(search, '')
        search.dispatchEvent(new window.Event('input', { bubbles: true }))
      })
      assert.ok(choices()[0].checked)
      await act(async () => choices()[1].click())
      await act(async () => document.querySelector<HTMLButtonElement>('.orch-confirm')?.click())
      await act(async () => button.closest('.orch-provider')?.querySelectorAll<HTMLButtonElement>('.orch-remove-model')[2].click())
    }
    const boxes = container.querySelectorAll<HTMLButtonElement>('.orch-remove-model')
    assert.equal(boxes.length, 4)
    await act(async () => container.querySelectorAll<HTMLButtonElement>('.orch-prefer')[1].click())
    await act(async () => container.querySelector<HTMLButtonElement>('.orch-add')?.click())
    assert.equal(container.querySelectorAll('.orch-chain').length, 2)
    const headings = () => Array.from(container.querySelectorAll('.orch-chain h2'), node => node.textContent)
    assert.deepEqual(headings(), ['默认链', '链 2'])
    await act(async () => container.querySelector<HTMLButtonElement>('.orch-rename')?.click())
    const name = container.querySelector<HTMLInputElement>('.orch-chain-title input')!
    await act(async () => {
      Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')!.set!.call(name, '备用链')
      name.dispatchEvent(new window.Event('input', { bubbles: true }))
    })
    await act(async () => name.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Enter', bubbles: true })))
    assert.deepEqual(headings(), ['默认链', '备用链'])
    await act(async () => boxes[0].click())
    assert.ok(!boxes[0].isConnected && boxes[2].isConnected)
    await act(async () => container.querySelector<HTMLButtonElement>('.orch-engine-head [role=switch]')?.click())
    assert.ok(boxes[1].disabled)
    await act(async () => container.querySelector<HTMLButtonElement>('.orch-actions button')?.click())
    assert.equal(save.mock.callCount(), 1)
    const payload = save.mock.calls[0].arguments[0]
    assert.equal(payload.expected_revision, 1)
    assert.equal(payload.chains.length, 1)
    assert.equal(payload.chains[0].name, '备用链')
    assert.equal(payload.chains[0].entries[0].providers[0].model, 'plan')
    assert.equal(payload.chains[0].entries[0].engine_id, 'claude')
    assert.deepEqual(payload.chains[0].entries[0].providers[0].models, ['main', 'plan'])
    assert.equal(payload.entries[1].engine_id, 'claude')
    assert.deepEqual(payload.entries[1].providers[0].models, ['plan'])
    assert.deepEqual(payload.entries[0].providers[0].models, ['main', 'plan'])

    save.mock.mockImplementationOnce(async () => { throw new ApiError('Conflict', 409) })
    await act(async () => container.querySelector<HTMLButtonElement>('.orch-add')?.click())
    await act(async () => container.querySelector<HTMLButtonElement>('.orch-actions button')?.click())
    assert.match(container.querySelector('.orch-actions [role=alert]')?.textContent ?? '', /配置已在别处修改/)
    assert.equal(container.querySelectorAll('.orch-chain').length, 2)
  } finally {
    await act(async () => root.unmount())
  }
})

test('named chain only lists its selected models and follows defaults when cleared', async context => {
  const { document } = installDomEnvironment()
  useLocaleStore.setState({ locale: 'zh-CN' })
  const group = (id: string) => ({ engine_id: 'claude', enabled: true,
    providers: [{ enabled: true, provider_id: 'p', models: [id] }] })
  context.mock.method(modelOrchestrationApi, 'getConfig', async () => ({
    entries: [group('primary-only')], chains: [{ id: 'second', name: '备用链', entries: [group('secondary-only')] }],
  }))
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  try {
    await act(async () => root.render(<I18nProvider>
      <CoordinatorConfigBar variant="menu" engines={[]} defaultEngine="claude" engine="" model="" fastModel=""
        modelSource="orchestration:second" onModelSourceChange={() => {}} onEngineChange={() => {}} onModelChange={() => {}} />
    </I18nProvider>))
    const rows = Array.from(container.querySelectorAll<HTMLElement>('.chat-input-config-row'))
    assert.ok(rows[0].textContent?.includes('备用链'))
    const follow = rows.find(row => row.textContent?.includes('默认跟随'))
    assert.ok(follow)
    await act(async () => follow.click())
    assert.ok(document.body.textContent?.includes('secondary-only'))
    assert.ok(!document.body.textContent?.includes('primary-only'))
  } finally {
    await act(async () => root.unmount())
  }
})

test('composer shows the selected chain and follow mode instead of the fixed fallback engine', async context => {
  const { document } = installDomEnvironment()
  useLocaleStore.setState({ locale: 'zh-CN' })
  context.mock.method(modelOrchestrationApi, 'getConfig', async () => ({
    entries: [], chains: [{ id: 'second', name: '备用链', entries: [] }],
  }))
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  try {
    await act(async () => root.render(<I18nProvider>
      <ChatInput value="" onChange={() => {}} onSend={() => {}}
        config={{ engines: [], engine: 'claude', defaultEngine: 'claude', model: '', fastModel: '',
          modelSource: 'orchestration:second', onModelSourceChange: () => {},
          onEngineChange: () => {}, onModelChange: () => {}, onFastModelChange: () => {} }} />
    </I18nProvider>))
    assert.equal(container.querySelector('.chat-input-config-engine')?.textContent, '备用链')
    assert.equal(container.querySelector('.chat-input-config-model')?.textContent, '默认跟随')
  } finally {
    await act(async () => root.unmount())
  }
})
