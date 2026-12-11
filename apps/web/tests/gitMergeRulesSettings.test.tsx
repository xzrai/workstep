import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { I18nProvider, useLocaleStore } from '../src/i18n'
import { gitApi } from '../src/api/git'
import GitMergeRulesSettings from '../src/components/git/GitMergeRulesSettings'

test('Git merge rules load, add, edit and save the repository rule list', async () => {
  const { window } = installDomEnvironment()
  const original = { mergeRules: gitApi.mergeRules, setMergeRules: gitApi.setMergeRules }
  useLocaleStore.setState({ locale: 'zh-CN' })
  const sent: unknown[] = []
  let stored = [{ source: 'dev', target: 'feature/*' }]
  gitApi.mergeRules = async () => ({ rules: stored })
  gitApi.setMergeRules = async (_id, rules) => { sent.push(rules); stored = rules; return { rules } }
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const change = async (input: HTMLInputElement, value: string) => act(async () => {
    Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')!.set!.call(input, value)
    input.dispatchEvent(new Event('input', { bubbles: true }))
  })
  const button = (text: string) => [...container.querySelectorAll('button')].find(item => item.textContent === text)!
  const removeRule = () => container.querySelector<HTMLButtonElement>('button[aria-label="删除这条规则"]')!
  try {
    await act(async () => root.render(<I18nProvider><GitMergeRulesSettings id="repo" /></I18nProvider>))
    assert.match(container.textContent!, /合并规则/)
    assert.equal(container.querySelectorAll('.git-repository-settings__row').length, 1)
    assert.equal(container.querySelector<HTMLInputElement>('input[name="gitMergeRuleSource0"]')!.value, 'dev')
    assert.equal(button('保存').hasAttribute('disabled'), true, '保存 stays disabled until something changes')

    await act(async () => button('添加规则').click())
    await change(container.querySelector<HTMLInputElement>('input[name="gitMergeRuleSource1"]')!, ' hotfix ')
    await change(container.querySelector<HTMLInputElement>('input[name="gitMergeRuleTarget1"]')!, 'main')
    await act(async () => button('保存').click())
    assert.deepEqual(sent, [[{ source: 'dev', target: 'feature/*' }, { source: 'hotfix', target: 'main' }]])
    assert.match(container.textContent!, /合并规则已保存/)
    assert.equal(button('保存').hasAttribute('disabled'), true)

    await act(async () => removeRule().click())
    assert.equal(container.querySelectorAll('.git-repository-settings__row').length, 1)
    await act(async () => button('保存').click())
    assert.deepEqual(sent.at(-1), [{ source: 'hotfix', target: 'main' }])
  } finally {
    await act(async () => root.unmount())
    Object.assign(gitApi, original)
    container.remove()
    await window.happyDOM.close()
  }
})

test('Git merge rules surface a rejected save and keep the draft editable', async () => {
  const { window } = installDomEnvironment()
  const original = { mergeRules: gitApi.mergeRules, setMergeRules: gitApi.setMergeRules }
  useLocaleStore.setState({ locale: 'zh-CN' })
  gitApi.mergeRules = async () => ({ rules: [] })
  gitApi.setMergeRules = async () => { throw new Error('Merge rules cannot be read, please check repository metadata.') }
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  try {
    await act(async () => root.render(<I18nProvider><GitMergeRulesSettings id="repo" /></I18nProvider>))
    await act(async () => [...container.querySelectorAll('button')].find(item => item.textContent === '添加规则')!.click())
    await act(async () => [...container.querySelectorAll('button')].find(item => item.textContent === '保存')!.click())
    assert.equal(container.querySelector('[role="alert"]')!.textContent!.includes('Merge rules cannot be read'), true)
    assert.equal(container.querySelectorAll('.git-repository-settings__row').length, 1)
  } finally {
    await act(async () => root.unmount())
    Object.assign(gitApi, original)
    container.remove()
    await window.happyDOM.close()
  }
})

test('Git merge rules stay hidden without the git.config permission', async () => {
  const { window } = installDomEnvironment()
  const { GitApiContext } = await import('../src/components/git/GitApiContext')
  let reads = 0
  const api = { ...gitApi, mergeRules: async () => { reads++; return { rules: [] } } }
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  try {
    await act(async () => root.render(<I18nProvider>
      <GitApiContext.Provider value={{ api, shared: false, readOnly: false, permissionCheck: () => false, browseWorkspace: async () => { throw new Error('unused') } }}>
        <GitMergeRulesSettings id="repo" />
      </GitApiContext.Provider>
    </I18nProvider>))
    assert.equal(reads, 0)
    assert.equal(container.innerHTML, '')
  } finally {
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})