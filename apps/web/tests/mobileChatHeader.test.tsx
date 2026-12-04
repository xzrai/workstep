import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import MobileHeaderActions, { MobileHeaderActionsProvider, MobileHeaderActionsSlot } from '../src/components/MobileHeaderActions'
import RoundtableTitleActions from '../src/components/roundtable/RoundtableTitleActions'
import { I18nProvider, useLocaleStore } from '../src/i18n'
import { projectApi, type Project } from '../src/api/client'
import { MemoryRouter } from 'react-router-dom'

test('header handoff renders one action set and ignores the previous owner cleanup', async () => {
  const { window } = installDomEnvironment()
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  const previous = <MobileHeaderActions key="old"><button>previous</button></MobileHeaderActions>
  const next = <MobileHeaderActions key="next"><button>current</button></MobileHeaderActions>
  const render = (old: boolean, current: boolean) => root.render(<MobileHeaderActionsProvider>
    <div className="mobile-header-session-actions"><MobileHeaderActionsSlot /></div>
    {old && previous}{current && next}
  </MobileHeaderActionsProvider>)
  try {
    await act(async () => render(true, false))
    assert.equal(document.querySelector('.mobile-header-session-actions')!.textContent, 'previous')
    await act(async () => render(true, true))
    assert.equal(document.querySelectorAll('button').length, 1, 'overlapping publishers never duplicate controls')
    assert.equal(document.querySelector('button')!.textContent, 'current')
    await act(async () => render(false, true))
    assert.equal(document.querySelector('button')!.textContent, 'current', 'stale cleanup cannot clear the current controls')
    await act(async () => render(false, false))
    assert.equal(document.querySelectorAll('button').length, 0)
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('mobile roundtable uses the shared top header menu without a second title action row', async () => {
  const { window } = installDomEnvironment()
  const historyDescriptor = Object.getOwnPropertyDescriptor(globalThis, 'history')
  Object.defineProperty(globalThis, 'history', { configurable: true, value: window.history })
  window.happyDOM.setWindowSize({ width: 390, height: 844 })
  useLocaleStore.getState().setLocale('zh-CN')
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  const settings = projectApi.settings
  const project = { id: 'roundtable-mobile', name: '项目' } as Project
  projectApi.settings = async () => ({ name: project.name } as Awaited<ReturnType<typeof settings>>)
  try {
    await act(async () => root.render(<MemoryRouter><I18nProvider><MobileHeaderActionsProvider>
      <div className="mobile-header"><MobileHeaderActionsSlot beforeNew /><MobileHeaderActionsSlot /></div>
      <div className="assistant-chat-header" hidden><RoundtableTitleActions project={project} sessionId="roundtable-1" title="会话标题" onSessionChange={() => {}} /></div>
    </MobileHeaderActionsProvider></I18nProvider></MemoryRouter>))
    assert.equal(document.querySelectorAll('.conversation-title-actions').length, 0)
    assert.equal(document.querySelectorAll('.mobile-header .mobile-session-kebab').length, 1)
    assert.equal(document.querySelectorAll('.mobile-header .mobile-session-link').length, 1)
    await act(async () => document.querySelector<HTMLButtonElement>('.mobile-session-kebab')!.click())
    assert.ok(document.querySelector('.mobile-sheet[aria-label="会话菜单"]'))
    assert.ok([...document.querySelectorAll('.mobile-sheet button')].some(button => button.textContent?.includes('重命名')))
    const configure = [...document.querySelectorAll<HTMLButtonElement>('.mobile-sheet button')].find(button => button.textContent?.trim() === '配置')
    assert.ok(configure)
    await act(async () => configure.click())
    const dialog = document.querySelector('.settings-dialog-panel')
    assert.ok(dialog)
    assert.equal(Boolean(dialog.closest('[hidden]')), false)
    await act(async () => dialog.querySelector<HTMLButtonElement>('button[aria-label="关闭"]')!.click())
    assert.equal(Boolean(document.querySelector('.settings-dialog-panel')), false)
  } finally {
    projectApi.settings = settings
    await act(async () => root.unmount())
    if (historyDescriptor) Object.defineProperty(globalThis, 'history', historyDescriptor)
    else Reflect.deleteProperty(globalThis, 'history')
    await window.happyDOM.close()
  }
})
