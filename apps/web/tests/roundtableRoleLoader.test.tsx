import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { I18nProvider, useLocaleStore } from '../src/i18n'
import { roleCenterApi, type RoleDocument } from '../src/api/roleCenter'
import RoundtableRoleLoader from '../src/components/roundtable/RoundtableRoleLoader'
import { useGatewaySessionStore } from '../src/stores/gatewaySessionStore'

test('role load failure and cancellation retain the draft, retries preserve the coordinator name', async () => {
  const { window } = installDomEnvironment()
  useLocaleStore.getState().setLocale('zh-CN')
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  const original = { ...roleCenterApi }
  const role: RoleDocument = { id: 'architect', name: '架构师', prompt: '架构角色的完整提示词', description: '', category: '',
    source: null, builtin: false, revision: '1', updated_at: '' }
  let fail = true, reads = 0
  const changes: Array<{ name: string; prompt: string }> = []
  roleCenterApi.catalog = async () => ({ roles: [role], teams: [], categories: [], warnings: [] })
  roleCenterApi.getRole = async () => { reads++; if (fail) throw new Error('读取失败'); return role }
  const button = (text: string) => [...document.querySelectorAll<HTMLButtonElement>('button')].find(item => item.textContent?.trim() === text)!
  try {
    await act(async () => root.render(<I18nProvider><RoundtableRoleLoader value={{ name: '协调', prompt: '协调的手写规则' }}
      disabled={false} rename={false} onChange={value => changes.push(value)} /></I18nProvider>))
    await act(async () => button('载入角色').click())
    await act(async () => document.querySelector<HTMLButtonElement>('[aria-label="选择角色：架构师"]')!.click())
    assert.equal(changes.length, 0)
    assert.equal(document.querySelector('.chat-role-picker-error')?.textContent, '')
    assert.equal([...document.querySelectorAll<HTMLButtonElement>('.chat-role-picker-footer button')].at(-1)!.disabled, true)
    await act(async () => button('取消').click())
    assert.equal(changes.length, 0)
    assert.equal(Boolean(button('还原')), false)
    await act(async () => button('载入角色').click())
    await act(async () => document.querySelector<HTMLButtonElement>('[aria-label="选择角色：架构师"]')!.click())
    fail = false
    await act(async () => button('重试').click())
    await act(async () => [...document.querySelectorAll<HTMLButtonElement>('.chat-role-picker-footer button')].at(-1)!.click())
    assert.deepEqual(changes, [{ name: '协调', prompt: role.prompt }])
    assert.equal(reads, 3)
    await act(async () => button('还原').click())
    assert.deepEqual(changes[1], { name: '协调', prompt: '协调的手写规则' })
  } finally {
    await act(async () => root.unmount())
    Object.assign(roleCenterApi, original)
    await window.happyDOM.close()
  }
})

test('role names beyond the member limit leave the draft intact and loading is disabled while saving', async () => {
  const { window } = installDomEnvironment()
  useLocaleStore.getState().setLocale('zh-CN')
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  const original = { ...roleCenterApi }
  const role: RoleDocument = { id: 'long', name: '架构专家'.repeat(11), prompt: '完整规则', description: '', category: '',
    source: null, builtin: false, revision: '1', updated_at: '' }
  let changed = false
  roleCenterApi.catalog = async () => ({ roles: [role], teams: [], categories: [], warnings: [] })
  roleCenterApi.getRole = async () => role
  const button = (text: string) => [...document.querySelectorAll<HTMLButtonElement>('button')].find(item => item.textContent?.trim() === text)!
  const render = async (disabled: boolean) => act(async () => root.render(<I18nProvider><RoundtableRoleLoader
    value={{ name: '手写名字', prompt: '手写规则' }} disabled={disabled} onChange={() => { changed = true }} /></I18nProvider>))
  try {
    await render(true)
    assert.equal(button('载入角色').disabled, true)
    await render(false)
    await act(async () => button('载入角色').click())
    await act(async () => document.querySelector<HTMLButtonElement>(`[aria-label="选择角色：${role.name}"]`)!.click())
    await act(async () => [...document.querySelectorAll<HTMLButtonElement>('.chat-role-picker-footer button')].at(-1)!.click())
    assert.equal(changed, false)
    assert.match(document.querySelector('.chat-role-picker-error')!.textContent!, /40/)
    assert.equal(Boolean(document.querySelector('.chat-role-picker')), true)
  } finally {
    await act(async () => root.unmount())
    Object.assign(roleCenterApi, original)
    await window.happyDOM.close()
  }
})

test('project-scoped access keeps the host role library entry hidden', async () => {
  const { window } = installDomEnvironment()
  window.happyDOM.setURL('http://d-device.localhost:8700/chat')
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  const previous = useGatewaySessionStore.getState()
  useGatewaySessionStore.setState({ session: { device_id: 'device', device_name: 'PC', username: 'user', gateway_url: '',
    project_id: 'published', host_project_id: 'fixture', access_level: 'edit', task_create: true, share_create: false } })
  try {
    await act(async () => root.render(<I18nProvider><RoundtableRoleLoader value={{ name: '开发', prompt: '原稿' }} disabled={false} onChange={() => {}} /></I18nProvider>))
    assert.equal(document.querySelectorAll('button').length, 0)
  } finally {
    await act(async () => root.unmount())
    useGatewaySessionStore.setState(previous)
    await window.happyDOM.close()
  }
})
