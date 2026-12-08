import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { I18nProvider, useLocaleStore } from '../src/i18n'
import { TaskDetailStart } from '../src/components/TaskStartControls'
import { canStartUnstartedTask } from '../src/pages/taskDetailChat'

test('start is available only for eligible unstarted tasks', () => {
  const task = { status: 'ready', steps: [{ status: 'pending', started_at: null }] }
  assert.equal(canStartUnstartedTask(task), true)
  for (const state of [
    { status: 'running' }, { status: 'queued' }, { archived: true }, { steps: [] },
    { steps: [{ status: 'pending', started_at: '2026-12-08' }] },
  ]) assert.equal(canStartUnstartedTask({ ...task, ...state }), false)
})

test('detail start confirms, guards an in-flight request and allows retry after failure', async () => {
  const { window } = installDomEnvironment()
  Object.assign(globalThis, { history: window.history })
  useLocaleStore.setState({ locale: 'zh-CN' })
  const host = document.body.appendChild(document.createElement('div'))
  const root = createRoot(host)
  let calls = 0
  let finish: () => void = () => {}
  const click = (selector: string) => act(async () => document.querySelector<HTMLButtonElement>(selector)!.click())
  try {
    await act(async () => root.render(<I18nProvider><TaskDetailStart title="检查结账页" onStart={async () => {
      calls++
      if (calls === 1) throw new Error('启动被拒绝')
      await new Promise<void>(resolve => { finish = resolve })
    }} /></I18nProvider>))
    await click('.task-detail-start [data-task-action="start"]')
    assert.match(document.querySelector('[role="dialog"]')!.textContent!, /检查结账页/)
    await click('.confirm-dialog-footer .btn-ghost')
    assert.equal(calls, 0)
    await click('.task-detail-start [data-task-action="start"]')
    await click('.confirm-dialog-confirm')
    assert.equal(calls, 1)
    assert.match(host.querySelector('[role="alert"]')!.textContent!, /启动被拒绝/)
    await click('.task-detail-start [data-task-action="start"]')
    await click('.confirm-dialog-confirm')
    assert.equal(document.querySelector<HTMLButtonElement>('.confirm-dialog-confirm')!.disabled, true)
    await click('.confirm-dialog-confirm')
    assert.equal(calls, 2)
    await act(async () => finish())
    assert.equal(Boolean(host.querySelector('.task-detail-start')), false)
    assert.equal(Boolean(document.querySelector('[role="dialog"]')), false)
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})
