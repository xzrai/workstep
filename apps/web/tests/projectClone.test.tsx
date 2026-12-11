import './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { installDomEnvironment } from './helpers/domEnv'
import { I18nProvider, useLocaleStore } from '../src/i18n'
import ProjectConnectionDialog from '../src/components/ProjectConnectionDialog'
import { useProjectStore } from '../src/stores/projectStore'
import { useUserSettingsStore } from '../src/stores/userSettingsStore'
import { useManagedModeStore } from '../src/stores/managedModeStore'
import { projectApi } from '../src/api/project'

test('clone locks form and close, prevents duplicate submission, and recovers after failure', async () => {
  const { document, window } = installDomEnvironment()
  useLocaleStore.setState({ locale: 'zh-CN' })
  const originalFetch = globalThis.fetch
  const settings = useUserSettingsStore.getState()
  const managed = useManagedModeStore.getState()
  const originalInit = useProjectStore.getState().initProject
  useManagedModeStore.setState({ managed: false, loading: false })
  useUserSettingsStore.setState({ loaded: true, load: async () => {} })
  globalThis.fetch = async () => Response.json({ path: '/demo', parent: '/', entries: [{ name: 'project', path: '/demo/project', type: 'directory' }] })
  const calls: unknown[][] = []
  let reject!: (reason: Error) => void
  let closed = 0
  let connected = 0
  useProjectStore.setState({ initProject: async (...args) => {
    calls.push(args)
    if (calls.length === 1) return new Promise((_resolve, rejectPromise) => { reject = rejectPromise })
    return { id: 'new', name: 'project', path: '/demo/project', steps: [], workflows: [] }
  } })
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  try {
    await act(async () => root.render(<I18nProvider><ProjectConnectionDialog open onClose={() => { closed++ }} onConnected={() => { connected++ }} /></I18nProvider>))
    const url = container.querySelector<HTMLInputElement>('#project-git-url')!
    assert.ok(Boolean(url))
    await act(async () => {
      Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')!.set!.call(url, 'https://example.com/team/repo.git')
      url.dispatchEvent(new window.Event('input', { bubbles: true }))
      container.querySelector<HTMLElement>('[role="option"]')!.click()
    })
    const submit = () => [...container.querySelectorAll('button')].find(button => button.textContent === '克隆并添加' || button.textContent === '正在克隆…')!
    await act(async () => { submit().click(); submit().click() })
    assert.equal(calls.length, 1)
    assert.deepEqual(calls[0].slice(0, 4), ['/demo/project', undefined, true, 'https://example.com/team/repo.git'])
    assert.match(String(calls[0][4]), /^[0-9a-f-]{36}$/)
    assert.equal(url.disabled, true)
    assert.ok(Boolean(container.querySelector('[aria-busy="true"] .spinner')))
    await act(async () => {
      container.querySelector<HTMLElement>('.modal-overlay')!.click()
    })
    assert.equal(closed, 0)
    await act(async () => reject(new Error('认证失败，请检查 Git 凭据后重试')))
    assert.match(container.textContent ?? '', /认证失败/)
    assert.equal(url.disabled, false)
    assert.equal(url.value, 'https://example.com/team/repo.git')
    assert.equal(container.querySelector('[role="option"]')!.getAttribute('aria-selected'), 'true')
    await act(async () => submit().click())
    assert.equal(calls.length, 2)
    assert.equal(closed, 1)
    assert.equal(connected, 1)
    assert.equal(url.value, '')
  } finally {
    await act(async () => root.unmount())
    container.remove()
    globalThis.fetch = originalFetch
    useProjectStore.setState({ initProject: originalInit })
    useUserSettingsStore.setState(settings, true)
    useManagedModeStore.setState(managed, true)
    await window.happyDOM.close()
  }
})

test('project API forwards optional git URL and retains directory-only requests', async () => {
  const originalFetch = globalThis.fetch
  const bodies: Record<string, unknown>[] = []
  globalThis.fetch = async (_input, init) => {
    bodies.push(JSON.parse(String(init?.body)))
    return Response.json({ id: 'new', name: 'project', path: '/demo/project', steps: [], workflows: [] })
  }
  try {
    await projectApi.init('/demo/project')
    await projectApi.init('/demo/project', undefined, false, 'git@example.com:team/repo.git', 'clone-id')
    await projectApi.cancelClone('clone-id')
    assert.deepEqual(bodies, [
      { path: '/demo/project', follow_project: true },
      { path: '/demo/project', follow_project: false, git_url: 'git@example.com:team/repo.git', clone_id: 'clone-id' },
      { clone_id: 'clone-id' },
    ])
  } finally { globalThis.fetch = originalFetch }
})

for (const wonBySuccess of [false, true]) {
  test(`clone cancellation retries failures and waits for original request; success race=${wonBySuccess}`, async () => {
    const { document, window } = installDomEnvironment()
    useLocaleStore.setState({ locale: 'zh-CN' })
    const originalFetch = globalThis.fetch
    const settings = useUserSettingsStore.getState()
    const managed = useManagedModeStore.getState()
    const originalInit = useProjectStore.getState().initProject
    const originalCancel = projectApi.cancelClone
    const cryptoUuid = Object.getOwnPropertyDescriptor(globalThis.crypto, 'randomUUID')
    if (!wonBySuccess) Object.defineProperty(globalThis.crypto, 'randomUUID', { configurable: true, value: undefined })
    useManagedModeStore.setState({ managed: false, loading: false })
    useUserSettingsStore.setState({ loaded: true, load: async () => {} })
    globalThis.fetch = async () => Response.json({ path: '/demo', parent: '/', entries: [{ name: 'project', path: '/demo/project', type: 'directory' }] })
    const ids: (string | undefined)[] = []
    const cancelIds: string[] = []
    let reject!: (reason: Error) => void
    let resolve!: (project: any) => void
    let rejectCancel!: (reason: Error) => void
    let closed = 0
    let connected = 0
    const project = { id: 'new', name: 'project', path: '/demo/project', steps: [], workflows: [] }
    useProjectStore.setState({ initProject: async (_path, _name, _follow, _url, id) => {
      ids.push(id)
      return new Promise((resolvePromise, rejectPromise) => { resolve = resolvePromise; reject = rejectPromise })
    } })
    projectApi.cancelClone = async id => {
      cancelIds.push(id)
      if (cancelIds.length === 1) return new Promise((_resolve, rejectPromise) => { rejectCancel = rejectPromise })
      return { cancelled: !wonBySuccess }
    }
    const container = document.body.appendChild(document.createElement('div'))
    const root = createRoot(container)
    const button = (text: string) => [...container.querySelectorAll('button')].find(button => button.textContent === text)!
    try {
      await act(async () => root.render(<I18nProvider><ProjectConnectionDialog open onClose={() => { closed++ }} onConnected={() => { connected++ }} /></I18nProvider>))
      const url = container.querySelector<HTMLInputElement>('#project-git-url')!
      await act(async () => {
        Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')!.set!.call(url, 'https://example.com/team/repo.git')
        url.dispatchEvent(new window.Event('input', { bubbles: true }))
        container.querySelector<HTMLElement>('[role="option"]')!.click()
      })
      await act(async () => button('克隆并添加').click())
      assert.match(String(ids[0]), /^[0-9a-f-]{36}$/)
      assert.equal(button('取消').disabled, false)
      await act(async () => { button('取消').click(); button('取消').click() })
      assert.equal(cancelIds.length, 1)
      assert.deepEqual(cancelIds, ids)
      assert.equal(button('正在取消…').disabled, true)
      assert.ok(Boolean(button('正在取消…').querySelector('.spinner')))
      await act(async () => rejectCancel(new Error('取消请求失败，请重试')))
      assert.match(container.textContent ?? '', /取消请求失败/)
      assert.equal(button('取消').disabled, false)
      assert.equal(button('正在克隆…').disabled, true)
      await act(async () => button('取消').click())
      assert.equal(cancelIds.length, 2)
      assert.equal(url.disabled, true)
      assert.equal(connected, 0)
      assert.equal(closed, 0)
      if (wonBySuccess) {
        await act(async () => resolve(project))
        assert.equal(connected, 1)
        assert.equal(closed, 1)
      } else {
        await act(async () => reject(new Error('Git clone cancelled.')))
        assert.equal(url.disabled, false)
        assert.equal(url.value, 'https://example.com/team/repo.git')
        assert.equal(connected, 0)
        assert.equal(closed, 0)
        await act(async () => button('克隆并添加').click())
        assert.equal(ids.length, 2)
        assert.notEqual(ids[0], ids[1])
        await act(async () => resolve(project))
        assert.equal(connected, 1)
      }
    } finally {
      await act(async () => root.unmount())
      container.remove()
      globalThis.fetch = originalFetch
      projectApi.cancelClone = originalCancel
      if (!wonBySuccess) {
        if (cryptoUuid) Object.defineProperty(globalThis.crypto, 'randomUUID', cryptoUuid)
        else Reflect.deleteProperty(globalThis.crypto, 'randomUUID')
      }
      useProjectStore.setState({ initProject: originalInit })
      useUserSettingsStore.setState(settings, true)
      useManagedModeStore.setState(managed, true)
      await window.happyDOM.close()
    }
  })
}
