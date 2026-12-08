import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { I18nProvider, useLocaleStore } from '../src/i18n'
import type { Task } from '../src/api/client'
import MobileTaskSelection from '../src/components/MobileTaskSelection'
import MobileTaskRow from '../src/components/MobileTaskRow'
import { useTaskStore } from '../src/stores/taskStore'

const tasks = ['one', 'two', 'running'].map(id => ({
  id, title: id, status: id === 'running' ? 'running' : 'ready', steps: [],
})) as Task[]

test('archived selection restores selected tasks with permissions, execution lock and failure retry', async () => {
  const { window } = installDomEnvironment()
  useLocaleStore.setState({ locale: 'zh-CN' })
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  const calls: string[] = [], errors: string[] = []
  let fail = true, finish!: () => void
  const render = async (archived = true, canArchive = true, readOnly = false) => act(async () => root.render(<I18nProvider>
    <MobileTaskSelection tasks={tasks} showArchived={archived} canArchive={canArchive} readOnly={readOnly}
      canDelete canCleanWorkspace={false} onArchiveTask={async () => {}} onDeleteTask={async () => {}}
      onRestoreTask={async id => {
        calls.push(id)
        if (!fail) return
        if (id === 'one') throw new Error('restore denied')
        await new Promise<void>(resolve => { finish = resolve })
      }} onError={message => errors.push(message)}>
      {selection => <button data-select disabled={selection.disabled} onClick={() => {
        selection.select('one'); selection.select('two')
      }}>select</button>}
    </MobileTaskSelection>
  </I18nProvider>))
  const restore = () => document.querySelector<HTMLButtonElement>('[data-task-action="restore"]')!
  try {
    await render()
    await act(async () => document.querySelector<HTMLButtonElement>('[data-select]')!.click())
    assert.equal(restore().textContent, '恢复到看板')
    await render(false)
    assert.equal(Boolean(restore()), false)
    await render(true, false)
    assert.equal(Boolean(restore()), false)
    await render(true, true, true)
    assert.equal(restore().disabled, true)
    await act(async () => restore().click())
    assert.equal(calls.length, 0)
    await render()
    await act(async () => { restore().click(); restore().click() })
    assert.deepEqual(calls, ['one', 'two'])
    assert.equal(restore().disabled, true)
    assert.equal(document.querySelector<HTMLButtonElement>('.mobile-task-delete')!.disabled, true)
    assert.equal(document.querySelector<HTMLButtonElement>('[data-selection-action="cancel"]')!.disabled, true)
    assert.equal(errors.length, 0)
    await act(async () => finish())
    assert.match(errors[0], /restore denied/)
    assert.match(document.querySelector('[role="status"]')!.textContent!, /2/)
    fail = false
    await act(async () => restore().click())
    assert.deepEqual(calls, ['one', 'two', 'one', 'two'])
    assert.match(document.querySelector('[role="status"]')!.textContent!, /0/)
    assert.equal(restore().disabled, true)
    assert.equal(Boolean(document.querySelector('[role="dialog"]')), false)
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('mobile selection toggles, selects actionable tasks, prunes invisible tasks and resets on scope change', async () => {
  const { window } = installDomEnvironment()
  Object.assign(globalThis, { history: window.history })
  useLocaleStore.setState({ locale: 'zh-CN' })
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  let opens = 0
  const calls: [string, boolean | undefined][] = []
  const render = async (scope = 'active', list = tasks) => act(async () => root.render(<I18nProvider>
    <MobileTaskSelection key={scope} tasks={list} showArchived={false} canArchive canDelete canCleanWorkspace={false}
      onArchiveTask={async (id, clean) => { calls.push([id, clean]) }}
      onDeleteTask={async () => {}} onError={() => {}}>
      {selection => <div className="mobile-task-list">{list.map(task => <MobileTaskRow
        key={task.id} taskId={task.id} title={task.title} status={task.status} archived={false} canArchive canDelete
        selectionMode={selection.active} selected={selection.selectedIds.includes(task.id)}
        selectionDisabled={selection.disabled || task.status === 'running'} onSelect={() => selection.select(task.id)}
        onOpen={() => opens++} onArchive={() => {}} onRestore={() => {}} onDelete={() => {}}>{task.title}</MobileTaskRow>)}</div>}
    </MobileTaskSelection>
  </I18nProvider>))
  const row = (id: string) => document.querySelector<HTMLButtonElement>(`[data-board-task-id="${id}"]`)!
  const button = (text: string) => [...document.querySelectorAll<HTMLButtonElement>('button')].find(b => b.textContent === text)!
  try {
    await render()
    await act(async () => {
      row('one').dispatchEvent(new window.PointerEvent('pointerdown', { bubbles: true, pointerType: 'touch', button: 0 }))
      await new Promise(resolve => setTimeout(resolve, 520))
      row('one').dispatchEvent(new window.PointerEvent('pointerup', { bubbles: true })); row('one').click()
    })
    await act(async () => button('选择任务').click())
    assert.match(document.querySelector('[role="status"]')!.textContent!, /1/)
    await act(async () => row('two').click())
    assert.match(document.querySelector('[role="status"]')!.textContent!, /2/)
    await act(async () => row('one').click())
    assert.match(document.querySelector('[role="status"]')!.textContent!, /1/)
    await act(async () => button('全选').click())
    assert.deepEqual([...document.querySelectorAll('[aria-pressed="true"][data-board-task-id]')].map(r => r.getAttribute('data-board-task-id')), ['one', 'two'])
    assert.equal(opens, 0)
    await render('active', tasks.slice(1))
    assert.match(document.querySelector('[role="status"]')!.textContent!, /1/)
    await act(async () => button('批量归档').click())
    await act(async () => document.querySelector<HTMLButtonElement>('.confirm-dialog-confirm')!.click())
    assert.deepEqual(calls, [['two', false]])
    assert.equal(button('批量归档').disabled, true)
    await act(async () => button('取消').click())
    await act(async () => row('two').click())
    assert.equal(opens, 1)
    await render('archived')
    assert.equal(Boolean(document.querySelector('[role="toolbar"]')), false)
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('archive/delete permissions, confirmation cancellation, failures and in-flight duplicate protection share PC rules', async () => {
  const { window } = installDomEnvironment()
  useLocaleStore.setState({ locale: 'zh-CN' })
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  const calls: [string, boolean][] = []
  const errors: string[] = []
  let fail = true
  let finish: (() => void) | undefined
  const render = async (canDelete = true) => act(async () => root.render(<I18nProvider>
    <MobileTaskSelection tasks={tasks} showArchived canArchive={false} canDelete={canDelete} canCleanWorkspace={false}
      onArchiveTask={async () => { throw new Error('unexpected archive') }}
      onDeleteTask={async (id, clean) => {
        calls.push([id, clean])
        if (!fail) return
        if (id === 'one') throw new Error('403 Forbidden')
        await new Promise<void>(resolve => { finish = resolve })
      }} onError={message => errors.push(message)}>
      {selection => <button data-select onClick={() => { selection.select('one'); selection.select('two') }}>select</button>}
    </MobileTaskSelection>
  </I18nProvider>))
  const click = async (selector: string) => act(async () => document.querySelector<HTMLButtonElement>(selector)!.click())
  try {
    await render()
    await click('[data-select]')
    assert.equal(Boolean(document.querySelector('.mobile-task-bulk-actions button:not(.mobile-task-delete)')), false)
    await click('.mobile-task-delete')
    await click('.confirm-dialog-footer .btn-ghost')
    assert.equal(calls.length, 0)
    await click('.mobile-task-delete')
    await render(false)
    await click('.confirm-dialog-confirm')
    assert.equal(calls.length, 0, 'permission revoked while confirming')
    await render()
    await act(async () => {
      document.querySelector<HTMLButtonElement>('.confirm-dialog-confirm')!.click()
      document.querySelector<HTMLButtonElement>('.confirm-dialog-confirm')!.click()
    })
    assert.deepEqual(calls, [['one', true], ['two', true]])
    assert.equal(errors.length, 0, 'wait for remaining requests before unlocking retry')
    assert.equal(document.querySelector<HTMLButtonElement>('.mobile-task-delete')!.disabled, true)
    await click('.confirm-dialog-footer .btn-ghost')
    assert.equal(Boolean(document.querySelector('[role="dialog"]')), true)
    await act(async () => finish!())
    assert.match(errors[0], /403 Forbidden/)
    assert.equal(Boolean(document.querySelector('[role="dialog"]')), true)
    assert.match(document.querySelector('[role="status"]')!.textContent!, /2/)
    await click('.confirm-dialog-footer .btn-ghost')
    assert.equal(Boolean(document.querySelector('[role="dialog"]')), false)
    fail = false
    await click('.mobile-task-delete')
    await click('.confirm-dialog-confirm')
    assert.equal(calls.length, 4)
    assert.equal(Boolean(document.querySelector('[role="dialog"]')), false)
    assert.match(document.querySelector('[role="status"]')!.textContent!, /0/)
    assert.equal(document.querySelector<HTMLButtonElement>('.mobile-task-delete')!.disabled, true)
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})


test('board long press exposes start and preserves selection through the action menu', async () => {
  const { window } = installDomEnvironment()
  Object.assign(globalThis, { history: window.history })
  useLocaleStore.setState({ locale: 'zh-CN' })
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  const calls: string[] = []
  const originalCopy = useTaskStore.getState().copyTask
  useTaskStore.setState({ copyTask: async id => { calls.push('copy:' + id) } })
  const render = async (archived = false, canArchive = true) => act(async () => root.render(<I18nProvider>
    <MobileTaskSelection key={String(archived) + String(canArchive)} tasks={tasks.slice(0, 1)} showArchived={archived}
      canArchive={canArchive} canDelete canCleanWorkspace onArchiveTask={async () => {}} onDeleteTask={async () => {}} onError={() => {}}>
      {selection => <div className="mobile-task-list"><MobileTaskRow
        title="组合任务" status="ready" archived={archived} canArchive={canArchive} canDelete canStart
        projectId="project" taskId="one" selectionMode={selection.active} selected={selection.selectedIds.includes('one')}
        onSelect={() => selection.select('one')} onOpen={() => calls.push('open')} onStart={() => calls.push('start')}
        onArchive={() => calls.push('archive')} onRestore={() => calls.push('restore')} onDelete={() => calls.push('delete')}>
        <span className="mobile-task-row-title">组合任务</span>
      </MobileTaskRow></div>}
    </MobileTaskSelection>
  </I18nProvider>))
  const click = async (selector: string) => act(async () => document.querySelector<HTMLButtonElement>(selector)!.click())
  const menuAction = async (text: string) => act(async () => {
    [...document.querySelectorAll<HTMLButtonElement>('.mobile-task-menu button')].find(button => button.textContent === text)!.click()
  })
  try {
    await render()
    assert.equal(Boolean(document.querySelector('.mobile-task-row-more')), false)
    for (const [label, expected] of [['开始任务', 'start'], ['复制任务', 'copy:one'], ['归档任务', 'archive'], ['删除', 'delete']]) {
      await act(async () => document.querySelector('.mobile-task-row')!.dispatchEvent(new window.MouseEvent('contextmenu', { bubbles: true, cancelable: true })))
      assert.equal(Boolean(document.querySelector('[role="dialog"]')), true)
      assert.equal(Boolean(document.querySelector('.mobile-task-selection-header')), false)
      await menuAction(label)
      assert.equal(calls.at(-1), expected)
      assert.equal(Boolean(document.querySelector('[role="dialog"]')), false)
    }
    assert.equal(calls.includes('open'), false)
    await render(true)
    await act(async () => document.querySelector('.mobile-task-row')!.dispatchEvent(new window.MouseEvent('contextmenu', { bubbles: true, cancelable: true })))
    assert.equal(Boolean(document.querySelector('[data-task-action="start"]')), false)
    await menuAction('恢复到看板')
    assert.equal(calls.at(-1), 'restore')
    await render(true, false)
    await act(async () => document.querySelector('.mobile-task-row')!.dispatchEvent(new window.MouseEvent('contextmenu', { bubbles: true, cancelable: true })))
    assert.equal(document.querySelector('.mobile-task-menu')!.textContent!.includes('恢复到看板'), false)
    await act(async () => document.querySelector<HTMLButtonElement>('.mobile-sheet header button')!.click())
    await render()
    const row = document.querySelector<HTMLButtonElement>('.mobile-task-row')!
    await act(async () => {
      row.dispatchEvent(new window.PointerEvent('pointerdown', { bubbles: true, pointerType: 'touch', button: 0 }))
      await new Promise(resolve => setTimeout(resolve, 520))
      row.dispatchEvent(new window.PointerEvent('pointerup', { bubbles: true })); row.click()
    })
    assert.equal(Boolean(document.querySelector('.mobile-task-row-more')), false)
    assert.equal(Boolean(document.querySelector('[role="dialog"]')), true)
    await menuAction('开始任务')
    assert.equal(calls.at(-1), 'start')
    await act(async () => row.dispatchEvent(new window.MouseEvent('contextmenu', { bubbles: true, cancelable: true })))
    await menuAction('选择任务')
    assert.equal(row.getAttribute('aria-pressed'), 'true')
    await click('.mobile-task-selection-header [data-selection-action="cancel"]')
    await act(async () => row.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'F10', shiftKey: true, bubbles: true })))
    assert.equal(Boolean(document.querySelector('[role="dialog"]')), true)
    await menuAction('开始任务')
    assert.equal(calls.at(-1), 'start')
    await click('.mobile-task-row')
    assert.equal(calls.at(-1), 'open')
    assert.equal(Boolean(document.querySelector('.mobile-task-row-more')), false)
  } finally {
    useTaskStore.setState({ copyTask: originalCopy })
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('selection copy reuses the PC single-task action, disables multi-selection and retains errors for retry', async () => {
  const { window } = installDomEnvironment()
  useLocaleStore.setState({ locale: 'zh-CN' })
  const originalCopy = useTaskStore.getState().copyTask
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  const calls: string[][] = []
  let fail = true
  let pendingCopy: Promise<void> | undefined
  useTaskStore.setState({ copyTask: async (...args) => {
    calls.push(args)
    if (fail) throw new Error('copy denied')
    await pendingCopy
  } })
  try {
    await act(async () => root.render(<I18nProvider><MobileTaskSelection projectId="demo" tasks={tasks} showArchived={false}
      canArchive canDelete canCleanWorkspace onArchiveTask={async () => {}} onDeleteTask={async () => {}} onError={() => {}}>
      {selection => <div><button data-one onClick={() => selection.select('one')}>one</button>
        <button data-two onClick={() => selection.select('two')}>two</button></div>}
    </MobileTaskSelection></I18nProvider>))
    const click = async (selector: string) => act(async () => document.querySelector<HTMLButtonElement>(selector)!.click())
    const copy = () => document.querySelector<HTMLButtonElement>('.mobile-task-bulk-actions [data-task-action="copy"]')!
    await click('[data-one]')
    assert.equal(copy().disabled, false)
    await click('[data-two]')
    assert.equal(copy().disabled, true)
    await act(async () => copy().click())
    assert.equal(calls.length, 0)
    await click('[data-two]')
    await act(async () => copy().click())
    assert.deepEqual(calls, [['one', 'one（副本）', 'demo']])
    assert.match(document.querySelector('.task-copy-error')!.textContent!, /copy denied/)
    fail = false
    let finish!: () => void
    pendingCopy = new Promise<void>(resolve => { finish = resolve })
    await act(async () => { copy().click(); copy().click() })
    assert.equal(calls.length, 2)
    assert.equal(document.querySelector<HTMLButtonElement>('.mobile-task-selection-header button')!.disabled, true)
    assert.equal(document.querySelector<HTMLButtonElement>('.mobile-task-delete')!.disabled, true)
    await act(async () => finish())
    assert.equal(Boolean(document.querySelector('.task-copy-error')), false)
    assert.match(document.querySelector('.mobile-task-selection-header [role="status"]')!.textContent!, /1/)
    await click('[data-one]')
    assert.equal(copy().disabled, true)
  } finally {
    useTaskStore.setState({ copyTask: originalCopy })
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})
