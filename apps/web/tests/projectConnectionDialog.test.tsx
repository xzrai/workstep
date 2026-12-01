import './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { installDomEnvironment } from './helpers/domEnv'
import { I18nProvider, useLocaleStore } from '../src/i18n'
import { fsApi } from '../src/api/client'
import ProjectConnectionDialog from '../src/components/ProjectConnectionDialog'
import { useProjectStore } from '../src/stores/projectStore'
import { useUserSettingsStore } from '../src/stores/userSettingsStore'
import { useManagedModeStore } from '../src/stores/managedModeStore'

test('local and remote tabs preserve drafts, collapse storage and submit the displayed target', async () => {
  const { document, window } = installDomEnvironment()
  useLocaleStore.setState({ locale: 'zh-CN' })
  const settings = useUserSettingsStore.getState()
  const managed = useManagedModeStore.getState()
  const projects = useProjectStore.getState()
  const originalBrowse = fsApi.browse
  useManagedModeStore.setState({ managed: false, loading: false })
  useUserSettingsStore.setState({ loaded: true, defaultProjectDirectory: '/workspace', load: async () => {} })
  fsApi.browse = async path => ({ path: path || '/workspace', parent: '/', entries: [
    { name: 'repo', path: `${path || '/workspace'}/repo`, type: 'directory' },
  ] })
  const calls: unknown[][] = []
  useProjectStore.setState({ initProject: async (...args) => {
    calls.push(args)
    return { id: 'repo', name: 'repo', path: String(args[0]), workflows: [], steps: [] }
  } })
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const button = (label: string) => [...container.querySelectorAll('button')].find(node => node.textContent === label)!
  const input = async (selector: string, text: string) => act(async () => {
    const node = container.querySelector<HTMLInputElement | HTMLTextAreaElement>(selector)!
    const prototype = node.tagName === 'TEXTAREA' ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype
    Object.getOwnPropertyDescriptor(prototype, 'value')!.set!.call(node, text)
    node.dispatchEvent(new window.Event('input', { bubbles: true }))
  })
  try {
    await act(async () => root.render(<I18nProvider><ProjectConnectionDialog open onClose={() => {}} onConnected={() => {}} /></I18nProvider>))
    assert.equal(container.querySelectorAll('[role="tab"]').length, 2)
    assert.equal(container.querySelector('.project-connection-target-path')?.textContent, '/workspace')
    assert.equal(Boolean(container.querySelector('[role="switch"]')), false)
    await act(async () => button('存储设置跟随项目').click())
    assert.equal(container.querySelector('[role="switch"]')?.getAttribute('aria-checked'), 'true')
    await act(async () => container.querySelector<HTMLButtonElement>('[role="switch"]')!.click())
    await input('#project-git-url', 'https://example.com/team/repo.git')
    await act(async () => container.querySelector<HTMLElement>('[role="option"]')!.click())
    assert.equal(container.querySelector('.project-connection-target-path')?.textContent, '/workspace/repo')
    await act(async () => button('远程项目').click())
    assert.equal(Boolean(container.querySelector('.project-connection-target-path')), false)
    assert.equal(container.querySelector<HTMLElement>('#project-local-panel')?.hidden, true)
    await input('#remote-share-string', 'workstep://remote-project/v1/sample')
    await act(async () => button('本地项目').click())
    assert.equal(container.querySelector<HTMLInputElement>('#project-git-url')?.value, 'https://example.com/team/repo.git')
    assert.equal(container.querySelector('.project-connection-target-path')?.textContent, '/workspace/repo')
    await act(async () => container.querySelector<HTMLButtonElement>('[aria-label="进入目录：repo"]')!.click())
    assert.equal(Boolean(container.querySelector('[role="option"][aria-selected="true"]')), false)
    assert.equal(container.querySelector('.project-connection-target-path')?.textContent, '/workspace/repo')
    await act(async () => button('克隆并添加').click())
    assert.deepEqual(calls[0].slice(0, 4), ['/workspace/repo', undefined, false, 'https://example.com/team/repo.git'])
  } finally {
    await act(async () => root.unmount())
    fsApi.browse = originalBrowse
    useProjectStore.setState(projects, true)
    useUserSettingsStore.setState(settings, true)
    useManagedModeStore.setState(managed, true)
    await window.happyDOM.close()
  }
})
