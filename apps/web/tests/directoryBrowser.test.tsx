import './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { installDomEnvironment } from './helpers/domEnv'
import { I18nProvider, useLocaleStore } from '../src/i18n'
import { fsApi } from '../src/api/client'
import DirectoryBrowser from '../src/components/DirectoryBrowser'

for (const fails of [false, true]) {
  test(`creating a folder ${fails ? 'preserves selection on failure' : 'automatically selects the returned directory'}`, async () => {
    const { document, window } = installDomEnvironment()
    useLocaleStore.setState({ locale: 'zh-CN' })
    const originalBrowse = fsApi.browse
    const originalMkdir = fsApi.mkdir
    let created = false
    const selections: string[] = []
    fsApi.browse = async () => ({
      path: '/workspace', parent: '/', entries: [
        { name: 'existing', path: '/workspace/existing', type: 'directory' },
        ...(created ? [{ name: 'new', path: '/workspace/new', type: 'directory' as const }] : []),
      ],
    })
    fsApi.mkdir = async (parent, name) => {
      assert.equal(parent, '/workspace')
      assert.equal(name, 'new')
      if (fails) throw new Error('创建失败')
      created = true
      return { path: '/workspace/new', name: 'new' }
    }
    function Harness() {
      const [path, setPath] = useState('/workspace/existing')
      return <DirectoryBrowser selectedPath={path} onSelect={value => { selections.push(value); setPath(value) }} />
    }
    const root = createRoot(document.body.appendChild(document.createElement('div')))
    try {
      await act(async () => root.render(<I18nProvider><Harness /></I18nProvider>))
      await act(async () => [...document.querySelectorAll('button')].find(b => b.textContent?.includes('新建文件夹'))!.click())
      await act(async () => {
        const input = document.querySelector('input')!
        Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')!.set!.call(input, 'new')
        input.dispatchEvent(new window.Event('input', { bubbles: true }))
      })
      await act(async () => [...document.querySelectorAll('button')].find(b => b.textContent === '创建')!.click())
      assert.deepEqual(selections, fails ? [] : ['/workspace/new'])
      assert.equal(document.querySelector('[aria-selected="true"] .directory-browser-name')?.textContent, fails ? 'existing' : 'new')
      if (fails) assert.match(document.body.textContent || '', /创建失败/)
      else assert.equal(document.querySelector('input'), null)
    } finally {
      await act(async () => root.unmount())
      fsApi.browse = originalBrowse
      fsApi.mkdir = originalMkdir
      await window.happyDOM.close()
    }
  })
}

test('selection toggles independently of navigation and navigation clears the previous selection', async () => {
  const { document, window } = installDomEnvironment()
  useLocaleStore.setState({ locale: 'zh-CN' })
  const originalBrowse = fsApi.browse
  const browsed: string[] = []
  fsApi.browse = async path => ({ path: path || '/workspace', parent: '/', entries: [
    { name: 'child', path: `${path || '/workspace'}/child`, type: 'directory' },
  ] })
  function Harness() {
    const [path, setPath] = useState('')
    return <DirectoryBrowser selectedPath={path} onSelect={setPath} onBrowse={path => browsed.push(path)} />
  }
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  try {
    await act(async () => root.render(<I18nProvider><Harness /></I18nProvider>))
    const option = () => document.querySelector<HTMLElement>('[role="option"]')!
    await act(async () => option().click())
    assert.equal(option().getAttribute('aria-selected'), 'true')
    await act(async () => option().click())
    assert.equal(option().getAttribute('aria-selected'), 'false')
    await act(async () => option().click())
    await act(async () => document.querySelector<HTMLButtonElement>('[aria-label="进入目录：child"]')!.click())
    assert.equal(browsed.at(-1), '/workspace/child')
    assert.equal(option().getAttribute('aria-selected'), 'false')
    await act(async () => {
      option().click()
      option().dispatchEvent(new window.MouseEvent('click', { bubbles: true, detail: 2 }))
      option().dispatchEvent(new window.MouseEvent('dblclick', { bubbles: true, detail: 2 }))
    })
    assert.equal(browsed.at(-1), '/workspace/child/child')
    assert.equal(option().getAttribute('aria-selected'), 'false')
    await act(async () => document.querySelector<HTMLButtonElement>('[aria-label="上级目录"]')!.click())
    assert.equal(browsed.at(-1), '/')
  } finally {
    await act(async () => root.unmount())
    fsApi.browse = originalBrowse
    await window.happyDOM.close()
  }
})

test('pending navigation clears the usable path and a failed browse can be retried', async () => {
  const { document, window } = installDomEnvironment()
  useLocaleStore.setState({ locale: 'zh-CN' })
  const originalBrowse = fsApi.browse
  let rejectBrowse!: (reason: Error) => void
  let attempts = 0
  const paths: string[] = []
  fsApi.browse = async path => {
    if (path === '/workspace/child' && ++attempts === 1) return new Promise((_resolve, reject) => { rejectBrowse = reject })
    return { path: path || '/workspace', parent: '/', entries: [{ name: 'child', path: '/workspace/child', type: 'directory' }] }
  }
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  try {
    await act(async () => root.render(<I18nProvider><DirectoryBrowser onSelect={() => {}} onBrowse={path => paths.push(path)} /></I18nProvider>))
    await act(async () => document.querySelector<HTMLButtonElement>('[aria-label="进入目录：child"]')!.click())
    assert.equal(paths.at(-1), '')
    assert.equal(document.querySelector('[role="listbox"]')?.getAttribute('aria-busy'), 'true')
    await act(async () => rejectBrowse(new Error('目录暂不可用')))
    assert.equal(paths.at(-1), '')
    assert.match(document.querySelector('[role="alert"]')?.textContent || '', /目录暂不可用/)
    await act(async () => [...document.querySelectorAll('button')].find(button => button.textContent === '重试')!.click())
    assert.equal(paths.at(-1), '/workspace/child')
    assert.equal(attempts, 2)
  } finally {
    await act(async () => root.unmount())
    fsApi.browse = originalBrowse
    await window.happyDOM.close()
  }
})
