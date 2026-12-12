import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { I18nProvider } from '../src/i18n'
import WorkspaceSpotlight from '../src/components/WorkspaceSpotlight'

test('spotlight advances on its target, reports the pause, and skips unavailable actions', async () => {
  const { window, document } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  let exits = 0
  for (const target of ['providers', 'engines', 'close-settings', 'project']) {
    const button = document.body.appendChild(document.createElement('button'))
    button.dataset.tour = target
    button.style.visibility = 'visible'
    button.getBoundingClientRect = () => new window.DOMRect(40, 60, 80, 24)
  }
  const render = (paused: boolean) => act(async () => {
    root.render(<I18nProvider><WorkspaceSpotlight paused={paused} onExit={() => exits++} /></I18nProvider>)
  })
  const click = (selector: string) => act(async () => {
    const button = document.querySelector<HTMLElement>(selector)
    assert.ok(Boolean(button), selector)
    button!.click()
  })
  const progress = () => document.querySelector('.workspace-tour-card small')?.textContent
  try {
    await render(false)
    await click('[data-tour="project"]')
    assert.match(progress() || '', /1 \/ 6/)
    for (const target of ['providers', 'engines', 'close-settings', 'project']) {
      await click(`[data-tour="${target}"]`)
    }
    // 弹框打开时导览让位，但必须留下可见的暂停状态和退出入口
    await render(true)
    const paused = document.querySelector('.workspace-tour-paused')
    assert.ok(Boolean(paused))
    assert.match(paused!.textContent || '', /\/ 6/)
    assert.equal(Boolean(document.querySelector('.workspace-tour-card')), false)
    await click('.workspace-tour-paused button')
    assert.equal(exits, 1)
    await render(false)
    assert.match(progress() || '', /5 \/ 6/)
    await click('.workspace-tour-card footer button')
    assert.match(progress() || '', /6 \/ 6/)
    await click('.workspace-tour-card footer button')
    assert.equal(exits, 2)
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('a lost target keeps the card readable instead of dimming the whole screen', async () => {
  const { window, document } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  for (const target of ['providers', 'engines']) {
    const button = document.body.appendChild(document.createElement('button'))
    button.dataset.tour = target
    button.style.visibility = 'visible'
    button.getBoundingClientRect = () => new window.DOMRect(40, 60, 80, 24)
  }
  const clickTarget = (target: string) => act(async () => {
    document.querySelector<HTMLElement>(`[data-tour="${target}"]`)!.click()
  })
  try {
    await act(async () => root.render(<I18nProvider><WorkspaceSpotlight onExit={() => {}} /></I18nProvider>))
    await clickTarget('providers')
    await clickTarget('engines')
    // 关闭设置后当前目标已不在页面上，且没有可回退的入口
    assert.match(document.querySelector('.workspace-tour-card small')?.textContent || '', /3 \/ 6/)
    assert.equal(Boolean(document.querySelector('.workspace-tour > svg')), false)
    const skip = document.querySelector<HTMLElement>('.workspace-tour-card footer button')
    assert.ok(Boolean(skip))
    await act(async () => skip!.click())
    assert.match(document.querySelector('.workspace-tour-card small')?.textContent || '', /4 \/ 6/)
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('clicking a fallback highlight advances the tour', async () => {
  const { window, document } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  // 只有第 5 步的候选入口，目标不可用时导览会回退到它
  const toggle = document.body.appendChild(document.createElement('button'))
  toggle.className = 'layout-sidebar-nested-label'
  toggle.dataset.open = 'false'
  toggle.setAttribute('aria-label', '展开项目')
  toggle.style.visibility = 'visible'
  toggle.getBoundingClientRect = () => new window.DOMRect(40, 60, 80, 24)
  try {
    await act(async () => root.render(<I18nProvider><WorkspaceSpotlight onExit={() => {}} /></I18nProvider>))
    // 前四步的目标都不存在，靠跳过推进到第五步
    for (let step = 0; step < 4; step++) {
      await act(async () => document.querySelector<HTMLElement>('.workspace-tour-card footer button')!.click())
    }
    assert.match(document.querySelector('.workspace-tour-card small')?.textContent || '', /5 \/ 6/)
    assert.equal(Boolean(document.querySelector('.workspace-tour-ring')), true)
    // 卡片说「点击高亮处继续」，点回退入口必须能前进
    await act(async () => toggle.click())
    assert.match(document.querySelector('.workspace-tour-card small')?.textContent || '', /6 \/ 6/)
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})