import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { I18nProvider, useLocaleStore } from '../src/i18n'
import { roleCenterApi } from '../src/api/roleCenter'
import { roundtableApi } from '../src/api/roundtable'
import { ApiError } from '../src/api/transport'
import RoundtableTeamImport from '../src/components/roundtable/RoundtableTeamImport'

const role = { id: 'architect', name: '架构师', category: 'engineering', description: '', prompt: '核对架构', builtin: false, source: null, revision: '', updated_at: '' }
const team = { id: 'reviewers', name: '交付专家团', description: '架构与验收', prompt: '先核实再实施', members: [{ role_id: role.id, duty: '负责架构' }], revision: '', updated_at: '' }

test('expert team picker previews a team and creates its members immediately, with retry and duplicate feedback', async () => {
  const { window } = installDomEnvironment()
  useLocaleStore.getState().setLocale('zh-CN')
  const original = { ...roleCenterApi }, oldImport = roundtableApi.importTeam, oldSend = roundtableApi.send
  const container = document.body.appendChild(document.createElement('div')), root = createRoot(container)
  let attempts = 0, refreshed = 0
  let release: () => void = () => {}
  const payloads: unknown[] = []
  const messages: unknown[] = []
  roleCenterApi.catalog = async () => ({ roles: [role], teams: [team], categories: [], warnings: [] })
  roleCenterApi.getTeam = async () => team
  roleCenterApi.getRole = async () => role
  roundtableApi.importTeam = async (sid, pid, id) => {
    attempts++
    payloads.push([sid, pid, id])
    if (attempts === 1) throw new ApiError('Try again', 503)
    if (attempts === 3) throw new ApiError('Roundtable expert team already imported', 409)
    await new Promise<void>(resolve => { release = resolve })
    return { created_member_ids: ['architect'], members: [
      { id: 'host', name: '协调', role: 'host' }, { id: 'architect', name: '架构师', role: '负责架构' },
    ] } as unknown as Awaited<ReturnType<typeof roundtableApi.importTeam>>
  }
  roundtableApi.send = async (sid, pid, payload, key) => { messages.push({ sid, pid, payload, key }); return { round_id: 'models', message_id: 'request' } }
  const button = (label: string) => {
    const found = [...document.querySelectorAll<HTMLButtonElement>('button')].find(item => item.textContent?.trim() === label || item.getAttribute('aria-label') === label)
    assert.ok(found, label)
    return found
  }
  const choose = async () => {
    await act(async () => button('引入专家团').click())
    assert.equal(document.querySelectorAll('[role="tab"]').length, 0)
    assert.equal(Boolean(document.querySelector('[aria-label="选择角色：架构师"]')), false)
    await act(async () => button('选择专家团：交付专家团').click())
    assert.match(document.querySelector('.chat-role-picker-preview')?.textContent ?? '', /负责架构.*核对架构/)
    assert.doesNotMatch(document.querySelector('.chat-role-picker-footer')?.textContent ?? '', /当前模型统一使用/)
  }
  const confirm = () => document.querySelector<HTMLButtonElement>('.chat-role-picker-footer .btn-primary')!
  try {
    await act(async () => root.render(<I18nProvider><RoundtableTeamImport projectId="project" sessionId="table" onImported={() => { refreshed++ }} /></I18nProvider>))
    await choose()
    await act(async () => confirm().click())
    assert.match(document.querySelector('.chat-role-picker-error')?.textContent ?? '', /Try again/)
    assert.equal(button('选择专家团：交付专家团').getAttribute('aria-pressed'), 'true')
    await act(async () => { confirm().click(); confirm().click() })
    assert.equal(attempts, 2)
    assert.equal(confirm().disabled, true)
    await act(async () => button('取消').click())
    assert.equal(Boolean(document.querySelector('.chat-role-picker')), true)
    await act(async () => release())
    assert.equal(refreshed, 1)
    assert.equal(messages.length, 0, 'Import alone must not trigger model configuration')
    assert.equal(Boolean(document.querySelector('.chat-role-picker')), false)
    assert.match(document.querySelector('.confirm-dialog-message')?.textContent ?? '', /协调.*模型/)
    await act(async () => button('配置成员模型').click())
    assert.equal(refreshed, 2)
    assert.equal(messages.length, 1)
    const delivery = messages[0] as { sid: string; pid: string; payload: { content: string; target_agent_id: string; immediate: boolean }; key: string }
    assert.equal(delivery.sid, 'table')
    assert.equal(delivery.pid, 'project')
    assert.equal(delivery.payload.target_agent_id, 'host')
    assert.equal(delivery.payload.immediate, true)
    assert.match(delivery.payload.content, /架构师/)
    assert.match(delivery.payload.content, /模型/)
    assert.ok(delivery.key)
    assert.equal(Boolean(document.querySelector('.chat-role-picker')), false)
    await choose()
    await act(async () => confirm().click())
    assert.match(document.querySelector('.chat-role-picker-error')?.textContent ?? '', /该专家团已引入/)
    assert.equal(refreshed, 2)
    assert.equal(messages.length, 1, 'Repeated import cannot send another configuration request')
    assert.deepEqual(payloads, Array.from({ length: 3 }, () => ['table', 'project', 'reviewers']))
  } finally {
    await act(async () => root.unmount())
    Object.assign(roleCenterApi, original)
    roundtableApi.importTeam = oldImport
    roundtableApi.send = oldSend
    await window.happyDOM.close()
  }
})

test('disabled expert team entry cannot open the catalog', async () => {
  const { window } = installDomEnvironment()
  const old = roleCenterApi.catalog
  let reads = 0
  roleCenterApi.catalog = async () => { reads++; return { roles: [], teams: [], categories: [], warnings: [] } }
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  try {
    await act(async () => root.render(<I18nProvider><RoundtableTeamImport projectId="project" sessionId="table" disabled onImported={() => {}} /></I18nProvider>))
    const entry = document.querySelector<HTMLButtonElement>('button')!
    assert.equal(entry.disabled, true)
    await act(async () => entry.click())
    assert.equal(reads, 0)
  } finally {
    await act(async () => root.unmount())
    roleCenterApi.catalog = old
    await window.happyDOM.close()
  }
})

for (const hostEnabled of [true, false]) test(`team model notification retries without importing again; host enabled=${hostEnabled}`, async () => {
  const { window } = installDomEnvironment()
  useLocaleStore.getState().setLocale('zh-CN')
  const original = { ...roleCenterApi }, oldImport = roundtableApi.importTeam, oldSend = roundtableApi.send
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  let imports = 0, refreshed = 0
  const keys: string[] = []
  roleCenterApi.catalog = async () => ({ roles: [role], teams: [team], categories: [], warnings: [] })
  roleCenterApi.getTeam = async () => team
  roleCenterApi.getRole = async () => role
  roundtableApi.importTeam = async () => {
    imports++
    return { created_member_ids: ['architect'], members: [
      { id: 'host', role: 'host', enabled: hostEnabled }, { id: 'architect', name: '架构师' },
    ] } as unknown as Awaited<ReturnType<typeof roundtableApi.importTeam>>
  }
  roundtableApi.send = async (_sid, _pid, _payload, key) => {
    keys.push(key)
    if (keys.length === 1) throw new ApiError('Delivery failed', 503)
    return { round_id: 'models', message_id: 'request' }
  }
  const button = (label: string) => {
    const found = [...document.querySelectorAll<HTMLButtonElement>('button')].find(item => item.textContent?.trim() === label || item.getAttribute('aria-label') === label)
    assert.ok(found, label)
    return found
  }
  try {
    await act(async () => root.render(<I18nProvider><RoundtableTeamImport projectId="project" sessionId="table" onImported={() => { refreshed++ }} /></I18nProvider>))
    await act(async () => button('引入专家团').click())
    await act(async () => button('选择专家团：交付专家团').click())
    const confirm = () => document.querySelector<HTMLButtonElement>('.chat-role-picker-footer .btn-primary')!
    await act(async () => confirm().click())
    if (hostEnabled) {
      assert.equal(keys.length, 0)
      assert.equal(refreshed, 1)
      await act(async () => { button('配置成员模型').click(); button('配置成员模型').click() })
      assert.equal(keys.length, 1)
      assert.match(document.querySelector('.confirm-dialog-body [role="alert"]')?.textContent ?? '', /Delivery failed/)
      assert.equal(imports, 1)
      await act(async () => button('配置成员模型').click())
      assert.equal(keys.length, 2)
      assert.equal(keys[0], keys[1], 'Notification retries use the same idempotency key')
    } else assert.equal(keys.length, 0, 'Disabled coordinator must not be mentioned')
    assert.equal(imports, 1)
    assert.equal(refreshed, hostEnabled ? 2 : 1)
    assert.equal(Boolean(document.querySelector('.chat-role-picker')), false)
    assert.equal(Boolean(document.querySelector('.confirm-dialog-panel')), false)
  } finally {
    await act(async () => root.unmount())
    Object.assign(roleCenterApi, original)
    roundtableApi.importTeam = oldImport
    roundtableApi.send = oldSend
    await window.happyDOM.close()
  }
})


for (const dismiss of ['button', 'backdrop', 'configure-at-limit'] as const) test(`post-import model choice: ${dismiss}`, async () => {
  const { window } = installDomEnvironment()
  useLocaleStore.getState().setLocale('zh-CN')
  const original = { ...roleCenterApi }, oldImport = roundtableApi.importTeam, oldSend = roundtableApi.send
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  let imports = 0, refreshed = 0, sends = 0
  roleCenterApi.catalog = async () => ({ roles: [role], teams: [team], categories: [], warnings: [] })
  roleCenterApi.getTeam = async () => team
  roleCenterApi.getRole = async () => role
  roundtableApi.importTeam = async () => {
    imports++
    return { created_member_ids: ['architect'], members: [
      { id: 'host', role: 'host' }, { id: 'architect', name: '架构师' },
    ] } as unknown as Awaited<ReturnType<typeof roundtableApi.importTeam>>
  }
  roundtableApi.send = async () => { sends++; return { round_id: 'models', message_id: 'request' } }
  const button = (label: string) => {
    const found = [...document.querySelectorAll<HTMLButtonElement>('button')].find(item => item.textContent?.trim() === label || item.getAttribute('aria-label') === label)
    assert.ok(found, label)
    return found
  }
  try {
    await act(async () => root.render(<I18nProvider><RoundtableTeamImport projectId="project" sessionId="table" onImported={() => { refreshed++ }} /></I18nProvider>))
    await act(async () => button('引入专家团').click())
    await act(async () => button('选择专家团：交付专家团').click())
    await act(async () => document.querySelector<HTMLButtonElement>('.chat-role-picker-footer .btn-primary')!.click())
    assert.equal(imports, 1)
    assert.equal(refreshed, 1, 'Members are refreshed before the optional choice')
    assert.equal(sends, 0)
    assert.equal(Boolean(document.querySelector('.confirm-dialog-panel')), true)
    if (dismiss === 'configure-at-limit') {
      await act(async () => root.render(<I18nProvider><RoundtableTeamImport projectId="project" sessionId="table" disabled onImported={() => { refreshed++ }} /></I18nProvider>))
      assert.equal(button('引入专家团').disabled, true)
      await act(async () => button('配置成员模型').click())
    } else await act(async () => dismiss === 'button' ? button('暂不配置').click() : document.querySelector<HTMLDivElement>('.confirm-dialog-backdrop')!.click())
    assert.equal(sends, dismiss === 'configure-at-limit' ? 1 : 0)
    assert.equal(imports, 1)
    assert.equal(refreshed, dismiss === 'configure-at-limit' ? 2 : 1)
    assert.equal(Boolean(document.querySelector('.confirm-dialog-panel')), false)
  } finally {
    await act(async () => root.unmount())
    Object.assign(roleCenterApi, original)
    roundtableApi.importTeam = oldImport
    roundtableApi.send = oldSend
    await window.happyDOM.close()
  }
})
