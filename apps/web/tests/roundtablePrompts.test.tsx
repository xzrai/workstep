import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import RoundtableChat from '../src/components/roundtable/RoundtableChat'
import RoundtableMemberDialog from '../src/components/roundtable/RoundtableMemberDialog'
import { I18nProvider, useLocaleStore } from '../src/i18n'
import { useUserSettingsStore } from '../src/stores/userSettingsStore'

const product = { id: 'product', name: '产品规划', role: '界定功能范围', prompt: '**当前设定**', version: 2 }

test('each roundtable message opens its own captured model input in the task prompt viewer', async () => {
  const { window } = installDomEnvironment()
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  const fetchBefore = globalThis.fetch
  const settingsBefore = useUserSettingsStore.getState()
  useLocaleStore.getState().setLocale('zh-CN')
  useUserSettingsStore.setState({ openMode: true, loaded: true })
  const inputs = ['当时的协调指令', '<roundtable_rules>\n规则\n</roundtable_rules>\n\n<member_role>\n当时的产品指令\n</member_role>']
  const snapshot = { session_id: 'prompt-history', members: [product], rounds: [], drafts: [], topic: null,
    messages: inputs.map((prompt, index) => ({ id: String(index), agent_id: index ? 'product' : 'host',
      role: 'assistant', status: 'succeeded', content: '答复', prompt, created_at: '2026-12-01T10:00:00Z' })) }
  globalThis.fetch = async input => String(input).includes('/roundtable') ? Response.json(snapshot)
    : Response.json({ buttons: [], runs: [], active_action_ids: [], assistants: [], providers: [] })
  try {
    await act(async () => root.render(<MemoryRouter><I18nProvider>
      <RoundtableChat sessionId="prompt-history" projectId="fixture" readOnly />
    </I18nProvider></MemoryRouter>))
    const buttons = document.querySelectorAll<HTMLButtonElement>('.chat-message-action--prompt')
    assert.equal(buttons.length, inputs.length)
    for (const [index, button] of Array.from(buttons).entries()) {
      await act(async () => button.click())
      const dialog = document.querySelector('[role="dialog"]')!
      assert.equal(dialog.getAttribute('aria-label'), '完整提示词')
      assert.equal(dialog.querySelector('.prompt-viewer-markdown')?.textContent?.trim().replace(/\n+/g, '\n'), inputs[index].replace(/\n+/g, '\n'))
      await act(async () => dialog.querySelector<HTMLButtonElement>('[aria-label="关闭提示词"]')!.click())
    }
  } finally {
    await act(async () => root.unmount())
    globalThis.fetch = fetchBefore
    useUserSettingsStore.setState(settingsBefore)
    await window.happyDOM.close()
  }
})

test('member settings show the assigned role and edit the current member prompt in Markdown', async () => {
  const { window } = installDomEnvironment()
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  useLocaleStore.getState().setLocale('zh-CN')
  let modelOpens = 0
  try {
    await act(async () => root.render(<I18nProvider><RoundtableMemberDialog
      member={product} canConfigure saving={false} onClose={() => {}} onReset={() => {}} onSave={async () => true}
      onModelSettings={() => { modelOpens++ }}
    /></I18nProvider>))
    const dialog = document.querySelector('[role="dialog"]')!
    assert.equal(dialog.getAttribute('aria-label'), product.name)
    assert.ok(dialog.textContent?.includes(product.role))
    const editor = dialog.querySelector<HTMLTextAreaElement>('.markdown-editor-input')!
    assert.equal(editor.value, product.prompt)
    const modelSettings = [...dialog.querySelectorAll('button')].find(item => item.textContent === '模型设置')!
    await act(async () => {
      Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value')!.set!.call(editor, '改动未保存')
      editor.dispatchEvent(new window.Event('input', { bubbles: true }))
    })
    await act(async () => modelSettings.click())
    assert.equal(modelOpens, 0)
    const discardDialog = () => document.querySelectorAll('[role="dialog"]')[1]
    const action = (label: string) => [...discardDialog().querySelectorAll('button')].find(item => item.textContent === label)!
    await act(async () => action('取消').click())
    assert.equal(editor.value, '改动未保存')
    await act(async () => modelSettings.click())
    await act(async () => action('放弃').click())
    assert.equal(modelOpens, 1)
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})
