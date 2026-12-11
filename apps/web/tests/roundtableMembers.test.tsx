import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { I18nProvider, useLocaleStore } from '../src/i18n'
import RoundtableCreateMemberDialog from '../src/components/roundtable/RoundtableCreateMemberDialog'
import RoundtableMemberDialog from '../src/components/roundtable/RoundtableMemberDialog'
import { roleCenterApi, type RoleDocument } from '../src/api/roleCenter'
import { roundtableApi } from '../src/api/roundtable'

test('manual member creation keeps a draft, configures models, retries and saves name and prompt', async () => {
  const { window } = installDomEnvironment()
  useLocaleStore.getState().setLocale('zh-CN')
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const originalFetch = globalThis.fetch
  const requests: Record<string, unknown>[] = []
  let created = ''
  globalThis.fetch = async (input, options) => {
    if (options?.method === 'POST' && String(input).includes('/members')) {
      const body = JSON.parse(String(options.body))
      requests.push(body)
      return requests.length === 1 ? Response.json({ detail: 'Try again' }, { status: 500 })
        : Response.json({ members: [{ id: 'new-member', name: body.name }] })
    }
    return Response.json({ models: [{ id: 'review-model', label: 'Review model' }], providers: [] })
  }
  const button = (text: string) => [...document.querySelectorAll<HTMLButtonElement>('button')].find(item => item.textContent?.trim() === text)!
  try {
    await act(async () => root.render(<I18nProvider><RoundtableCreateMemberDialog projectId="fixture" sessionId="table"
      defaults={{ id: 'host', name: '协调', role: 'host', prompt: '', version: 0, engine: 'codex' }}
      memberNames={['协调', '开发']} engines={[
        { id: 'codex', name: 'Codex', installed: true, configured: true, verified: true, supports_coordinator: true, permission_modes: ['read-only', 'workspace-write'] },
        { id: 'antigravity', name: 'Antigravity', installed: true, configured: true, verified: true, supports_coordinator: true, permission_modes: ['ask', 'danger-full-access'] },
      ]}
      providers={[]} onCreated={id => { created = id }} onClose={() => {}} /></I18nProvider>))
    assert.equal(document.querySelectorAll('.roundtable-shape-options button').length, 0)
    await act(async () => document.querySelector<HTMLButtonElement>('.roundtable-appearance-trigger')!.click())
    assert.equal(document.querySelectorAll('.roundtable-shape-options button').length, 20)
    assert.equal(document.querySelectorAll('.roundtable-color-options button').length, 10)
    assert.equal(document.querySelectorAll('.roundtable-shape-options svg[data-ambient="true"]').length, 20)
    assert.equal(document.querySelector('.roundtable-appearance-preview svg')?.getAttribute('data-ambient'), 'true')
    const random = Math.random
    try {
      Math.random = () => 0
      await act(async () => document.querySelector<HTMLButtonElement>('.roundtable-appearance-random')!.click())
      assert.equal(document.querySelector('.roundtable-shape-options button[aria-pressed="true"]')?.getAttribute('aria-label'), '圆角方')
      assert.equal(document.querySelector('.roundtable-color-options button[aria-pressed="true"]')?.getAttribute('aria-label'), '蓝色')
    } finally { Math.random = random }

    await act(async () => document.querySelector<HTMLButtonElement>('.roundtable-shape-options button[aria-label="小云朵"]')!.click())
    await act(async () => document.querySelector<HTMLButtonElement>('.roundtable-color-options button[aria-label="紫色"]')!.click())
    await act(async () => document.querySelector<HTMLButtonElement>('.roundtable-appearance-dialog .confirm-dialog-header > button')!.click())
    assert.equal(document.querySelector('.roundtable-appearance-dialog') === null, true)
    assert.equal(button('添加').disabled, true)
    assert.equal(document.querySelector('.roundtable-member-model-summary')?.textContent, 'Codex CLI · 默认')
    const name = document.querySelector<HTMLInputElement>('input[maxlength="40"]')!
    const prompt = document.querySelector<HTMLTextAreaElement>('textarea')!
    const enter = async (element: HTMLInputElement | HTMLTextAreaElement, value: string) => act(async () => {
      Object.getOwnPropertyDescriptor(element instanceof window.HTMLTextAreaElement ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype, 'value')!.set!.call(element, value)
      element.dispatchEvent(new window.Event('input', { bubbles: true }))
      element.dispatchEvent(new window.Event('change', { bubbles: true }))
    })
    await enter(name, ' 开发 ')
    assert.equal(button('添加').disabled, true)
    await enter(name, '界面验收')
    await enter(prompt, '检查移动端界面并执行验收。')
    await act(async () => button('模型设置').click())
    const engineRow = [...document.querySelectorAll<HTMLElement>('.chat-input-config-row')].find(row => row.textContent?.startsWith('引擎'))!
    await act(async () => engineRow.click())
    const antigravity = [...document.querySelectorAll<HTMLElement>('.chat-input-menu-item')].find(item => item.textContent?.includes('Antigravity'))!
    await act(async () => antigravity.click())
    assert.equal(document.querySelector('.roundtable-member-model-summary')?.textContent, 'Antigravity · 默认')
    const modelRow = [...document.querySelectorAll<HTMLElement>('.chat-input-config-row')].find(row => row.textContent?.startsWith('推理'))!
    await act(async () => modelRow.click())
    const model = [...document.querySelectorAll<HTMLElement>('.chat-input-menu-item')].find(item => item.textContent?.includes('Review model'))!
    await act(async () => model.click())
    assert.equal(document.querySelector('.roundtable-member-model-summary')?.textContent, 'Antigravity · review-model')
    await act(async () => button('模型设置').click())
    assert.equal(document.querySelector('.roundtable-member-model-summary')?.textContent, 'Antigravity · review-model')
    await act(async () => button('添加').click())
    assert.equal(name.value, '界面验收')
    assert.equal(created, '')
    await act(async () => button('添加').click())
    assert.equal(created, 'new-member')
    assert.equal(requests[0].avatar_shape, 'cloud')
    assert.equal(requests[1].avatar_color, 'purple')
    assert.equal(requests[1].name, '界面验收')
    assert.equal(requests[1].prompt, '检查移动端界面并执行验收。')
    assert.equal(requests[1].model, 'review-model')
    assert.equal(requests[1].engine, 'antigravity')
  } finally {
    await act(async () => root.unmount())
    globalThis.fetch = originalFetch
    await window.happyDOM.close()
  }
})

test('only a silent member has a delete action and deletion needs confirmation', async () => {
  const { window } = installDomEnvironment()
  useLocaleStore.getState().setLocale('zh-CN')
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  let deleted = 0
  const render = async (canDelete: boolean) => act(async () => root.render(<I18nProvider><RoundtableMemberDialog
    member={{ id: 'dev', name: '开发', role: 'engineering', prompt: '', version: 0, can_delete: canDelete, has_spoken: !canDelete }}
    projectId="fixture" canConfigure saving={false} onSave={async () => true} onReset={() => {}} onClose={() => {}}
    onDelete={async () => { deleted++; return true }} /></I18nProvider>))
  const buttons = () => [...document.querySelectorAll<HTMLButtonElement>('button')].filter(item => item.getAttribute('aria-label') === '删除成员' || item.textContent === '删除成员')
  try {
    await render(false)
    assert.equal(buttons().length, 0)
    assert.equal(Boolean(document.querySelector('[role="switch"]')), true)
    await render(true)
    await act(async () => buttons()[0].click())
    assert.equal(deleted, 0)
    await act(async () => buttons().at(-1)!.click())
    assert.equal(deleted, 1)
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('member editing saves a new name while retaining the member identity', async () => {
  const { window } = installDomEnvironment()
  useLocaleStore.getState().setLocale('zh-CN')
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  const saved: Array<Record<string, unknown>> = []
  try {
    await act(async () => root.render(<I18nProvider><RoundtableMemberDialog projectId="fixture" canConfigure saving={false}
      member={{ id: 'dev', name: '开发', role: 'engineering', prompt: '', version: 2, engine: 'codex', model: 'dev-model' }}
      onSave={async (member, patch) => { saved.push({ id: member.id, ...patch }); return true }} onReset={() => {}} onClose={() => {}} onModelSettings={() => {}} /></I18nProvider>))
    assert.equal(document.querySelector('.roundtable-member-model-summary')?.textContent, 'Codex CLI · dev-model')
    const name = document.querySelector<HTMLInputElement>('input[maxlength="40"]')!
    await act(async () => {
      Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')!.set!.call(name, '客户端开发')
      name.dispatchEvent(new window.Event('input', { bubbles: true }))
    })
    await act(async () => document.querySelector<HTMLButtonElement>('.roundtable-appearance-trigger')!.click())
    await act(async () => document.querySelector<HTMLButtonElement>('.roundtable-shape-options button[aria-label="小水滴"]')!.click())
    await act(async () => document.querySelector<HTMLButtonElement>('.roundtable-color-options button[aria-label="绿色"]')!.click())
    await act(async () => document.querySelector<HTMLButtonElement>('.roundtable-appearance-dialog .confirm-dialog-header > button')!.click())
    assert.equal(document.querySelector('.roundtable-appearance-dialog') === null, true)
    await act(async () => [...document.querySelectorAll<HTMLButtonElement>('button')].find(button => button.textContent === '保存')!.click())
    assert.equal(saved[0].id, 'dev')
    assert.equal(saved[0].name, '客户端开发')
    assert.equal(saved[0].avatar_shape, 'drop')
    assert.equal(saved[0].avatar_color, 'green')
    assert.equal(Object.hasOwn(saved[0], 'engine'), false)
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

for (const mode of ['create', 'edit'] as const) test(`${mode} member loads full role content and restores the draft before the first load`, async () => {
  const { window } = installDomEnvironment()
  useLocaleStore.getState().setLocale('zh-CN')
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  const original = { catalog: roleCenterApi.catalog, getRole: roleCenterApi.getRole, create: roundtableApi.createMember }
  const role = (id: string): RoleDocument => ({ id, name: id === 'a' ? '架构师' : '验收专家', prompt: `${id} 专业规则。\n`.repeat(300),
    description: '负责实现与验收', category: 'engineering', builtin: false, source: null, revision: '1', updated_at: '' })
  const roles = [role('a'), role('b')]
  const reads: string[] = []
  const saved: Array<Record<string, unknown>> = []
  roleCenterApi.catalog = async () => ({ roles, teams: [], categories: [], warnings: [] })
  roleCenterApi.getRole = async id => { reads.push(id); return role(id) }
  roundtableApi.createMember = async (_session, _project, body) => {
    saved.push(body)
    return { members: [{ id: 'new', name: body.name }] } as Awaited<ReturnType<typeof roundtableApi.createMember>>
  }
  const button = (label: string) => [...document.querySelectorAll<HTMLButtonElement>('button')].find(item => item.textContent?.trim() === label)!
  const name = () => document.querySelector<HTMLInputElement>('input[maxlength="40"]')!
  const prompt = () => document.querySelector<HTMLTextAreaElement>('textarea')!
  const enter = async (element: HTMLInputElement | HTMLTextAreaElement, value: string) => act(async () => {
    Object.getOwnPropertyDescriptor(element instanceof window.HTMLTextAreaElement ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype, 'value')!.set!.call(element, value)
    element.dispatchEvent(new window.Event('input', { bubbles: true }))
  })
  const load = async (id: string) => {
    await act(async () => button('载入角色').click())
    assert.equal(document.querySelectorAll('[role="tab"]').length, 0, 'A member imports a single role, not an expert team')
    await act(async () => document.querySelector<HTMLButtonElement>(`[aria-label="选择角色：${role(id).name}"]`)!.click())
    await act(async () => [...document.querySelectorAll<HTMLButtonElement>('.chat-role-picker-footer button')].at(-1)!.click())
  }
  try {
    const member = { id: 'dev', name: '开发', role: 'engineering', prompt: '原始规则', version: 2, engine: 'codex' }
    await act(async () => root.render(<I18nProvider>{mode === 'create'
      ? <RoundtableCreateMemberDialog projectId="fixture" sessionId="table" defaults={member} engines={[]} providers={[]} memberNames={[]}
        onCreated={() => {}} onClose={() => {}} />
      : <RoundtableMemberDialog projectId="fixture" member={member} canConfigure saving={false}
        onSave={async (current, patch) => { saved.push({ id: current.id, ...patch }); return true }} onReset={() => {}} onClose={() => {}} />
    }</I18nProvider>))
    assert.equal(Boolean(button('还原')), false)
    await enter(name(), '手写成员')
    await enter(prompt(), '载入前的手写规则')
    await load('a')
    assert.equal(name().value, role('a').name)
    assert.equal(prompt().value, role('a').prompt)
    assert.equal(reads.length, 1, 'Selection reuses the document already loaded for preview')
    await load('b')
    assert.equal(name().value, role('b').name)
    await act(async () => button('还原').click())
    assert.equal(name().value, '手写成员')
    assert.equal(prompt().value, '载入前的手写规则')
    assert.equal(Boolean(button('还原')), false)
    await load('a')
    await act(async () => button(mode === 'create' ? '添加' : '保存').click())
    assert.equal(saved[0].name, role('a').name)
    assert.equal(saved[0].prompt, role('a').prompt)
    if (mode === 'create') assert.equal(saved[0].engine, 'codex')
    else assert.equal(saved[0].id, 'dev')
  } finally {
    await act(async () => root.unmount())
    roleCenterApi.catalog = original.catalog; roleCenterApi.getRole = original.getRole; roundtableApi.createMember = original.create
    await window.happyDOM.close()
  }
})
