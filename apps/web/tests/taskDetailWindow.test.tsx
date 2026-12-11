import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { I18nProvider } from '../src/i18n'
import TaskDetailWindow from '../src/components/TaskDetailWindow'

test('task window moves, resizes from its edges, and persists bounded geometry', async () => {
  const { window } = installDomEnvironment()
  window.innerWidth = 1200
  window.innerHeight = 800
  window.sessionStorage.setItem('workstep:task-detail-bounds', JSON.stringify({
    x: 100, y: 80, width: 800, height: 600,
  }))
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  try {
    await act(async () => root.render(<I18nProvider><TaskDetailWindow title="Build" onClose={() => {}}>
      {({ onHeaderPointerDown, onHeaderKeyDown, onHeaderDoubleClick }) =>
        <div className="test-task-header" tabIndex={0}
          onPointerDown={onHeaderPointerDown} onKeyDown={onHeaderKeyDown}
          onDoubleClick={onHeaderDoubleClick}>
          <span className="task-detail-title">Build</span>
        </div>}
    </TaskDetailWindow></I18nProvider>))
    const dialog = container.querySelector<HTMLElement>('.task-detail-window')!
    assert.equal(dialog.style.left, '100px')
    assert.equal(dialog.querySelectorAll('[role="separator"]').length, 8)
    const east = dialog.querySelector<HTMLElement>('.task-detail-resize-e')!
    await act(async () => east.dispatchEvent(new window.KeyboardEvent('keydown', {
      key: 'ArrowRight', bubbles: true,
    })))
    assert.equal(dialog.style.width, '812px')
    const header = dialog.querySelector<HTMLElement>('.test-task-header')!
    await act(async () => {
      header.dispatchEvent(new window.PointerEvent('pointerdown', {
        bubbles: true, clientX: 200, clientY: 100,
      }))
      window.dispatchEvent(new window.PointerEvent('pointermove', { clientX: 240, clientY: 120 }))
      window.dispatchEvent(new window.PointerEvent('pointerup'))
    })
    assert.equal(dialog.style.left, '140px')
    assert.equal(dialog.style.top, '100px')
    assert.deepEqual(JSON.parse(window.sessionStorage.getItem('workstep:task-detail-bounds')!), {
      x: 140, y: 100, width: 812, height: 600,
    })
    await act(async () => {
      header.querySelector<HTMLElement>('.task-detail-title')!.dispatchEvent(new window.PointerEvent('pointerdown', {
        bubbles: true, clientX: 200, clientY: 100,
      }))
      window.dispatchEvent(new window.PointerEvent('pointermove', { clientX: 300, clientY: 300 }))
      window.dispatchEvent(new window.PointerEvent('pointerup'))
    })
    assert.equal(dialog.style.left, '140px')
    await act(async () => header.dispatchEvent(new window.MouseEvent('dblclick', { bubbles: true })))
    assert.equal(dialog.style.left, '180px')
    assert.equal(dialog.style.top, '0px')
    assert.equal(dialog.style.width, '1020px')
  } finally {
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})

test('compact task window hides resize handles and header drag actions', async () => {
  const { window } = installDomEnvironment()
  window.innerWidth = 390
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  let hasHeaderDrag = true
  try {
    await act(async () => root.render(<I18nProvider><TaskDetailWindow title="Build" onClose={() => {}}>
      {({ onHeaderPointerDown }) => {
        hasHeaderDrag = Boolean(onHeaderPointerDown)
        return <div>Build</div>
      }}
    </TaskDetailWindow></I18nProvider>))
    assert.equal(hasHeaderDrag, false)
    assert.equal(container.querySelectorAll('.task-detail-resize-handle').length, 0)
  } finally {
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})


test('desktop modal traps focus, closes with Escape and restores its opener', async () => {
  const { window } = installDomEnvironment()
  window.innerWidth = 1440
  const host = document.body.appendChild(document.createElement('div')), root = createRoot(host)
  const opener = document.body.appendChild(document.createElement('button'))
  opener.focus()
  let closes = 0
  try {
    await act(async () => root.render(<I18nProvider><TaskDetailWindow modal title="委派任务" onClose={() => { closes++ }}>
      {() => <button className="close">关闭</button>}
    </TaskDetailWindow></I18nProvider>))
    assert.equal(Boolean(host.querySelector('[role="dialog"]')?.contains(document.activeElement)), true)
    host.querySelector<HTMLButtonElement>('.close')!.focus()
    document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true }))
    assert.equal(document.activeElement?.classList.contains('task-detail-resize-n'), true)
    document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    assert.equal(closes, 1)
    await act(async () => root.unmount())
    assert.equal(document.activeElement === opener, true)
  } finally { await act(async () => root.unmount()); await window.happyDOM.close() }
})


test('mobile modal Back closes only the task and keeps its URL', async () => {
  const { window } = installDomEnvironment()
  window.innerWidth = 390
  Object.assign(globalThis, { history: window.history })
  const host = document.body.appendChild(document.createElement('div')), root = createRoot(host)
  const url = window.location.href
  function App() {
    const [open, setOpen] = useState(true)
    return open ? <TaskDetailWindow modal title="移动任务" onClose={() => setOpen(false)}>
      {() => <button>关闭</button>}
    </TaskDetailWindow> : <p>委派列表</p>
  }
  try {
    await act(async () => root.render(<I18nProvider><App/></I18nProvider>))
    assert.equal(document.querySelectorAll('.task-detail-resize-handle').length, 0)
    await act(async () => { window.history.back(); await new Promise(resolve => setTimeout(resolve, 25)) })
    assert.equal(Boolean(host.querySelector('[role="dialog"]')), false)
    assert.equal(host.textContent, '委派列表'); assert.equal(window.location.href, url)
  } finally { await act(async () => root.unmount()); await window.happyDOM.close() }
})
