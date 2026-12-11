import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { scheduleApi, type Project, type Task } from '../src/api/client'
import { I18nProvider, useLocaleStore } from '../src/i18n'
import TaskList from '../src/pages/TaskList'
import { useProjectStore } from '../src/stores/projectStore'
import { useTaskStore } from '../src/stores/taskStore'
import { useManagedModeStore } from '../src/stores/managedModeStore'

test('mobile archived board restores selected tasks through the current project store action', async () => {
  const { window } = installDomEnvironment()
  useLocaleStore.setState({ locale: 'zh-CN' })
  Object.assign(globalThis, { history: window.history })
  window.matchMedia = (() => ({ matches: true, addEventListener() {}, removeEventListener() {} })) as any
  const projectState = useProjectStore.getState(), taskState = useTaskStore.getState(), managedState = useManagedModeStore.getState()
  const originalList = scheduleApi.list
  const calls: string[][] = []
  scheduleApi.list = async () => ({ schedules: [] })
  useProjectStore.setState({ activeProject: { id: 'demo', name: 'Demo', path: '/demo', steps: {}, workflows: [{ id: 'flow', name: 'Flow' }] } as unknown as Project, activeWorkflowId: 'flow' })
  useTaskStore.setState({ tasks: [{ id: 'archived-task', title: 'Archived task', status: 'completed', archived: true, workflow_id: 'flow', steps: [], created_at: '2026-10-01' } as unknown as Task],
    loading: false, listQuery: { projectId: 'demo', workflowId: 'flow', archived: true }, fetchTasks: async () => {},
    unarchiveTask: async (...args) => { calls.push(args); useTaskStore.setState({ tasks: [] }) },
  })
  useManagedModeStore.setState({ load: async () => {} })
  const container = document.body.appendChild(document.createElement('div')), root = createRoot(container)
  try {
    await act(async () => root.render(<MemoryRouter><I18nProvider><TaskList /></I18nProvider></MemoryRouter>))
    await act(async () => container.querySelector<HTMLButtonElement>('.mobile-task-toolbar .mobile-toolbar-icon-button')!.click())
    await act(async () => [...document.querySelectorAll<HTMLButtonElement>('.mobile-task-menu button')].find(button => button.textContent === '已归档任务')!.click())
    const row = container.querySelector<HTMLButtonElement>('.mobile-task-row')!
    await act(async () => {
      row.dispatchEvent(new window.PointerEvent('pointerdown', { bubbles: true, pointerType: 'touch', button: 0 }))
      await new Promise(resolve => setTimeout(resolve, 520))
      row.dispatchEvent(new window.PointerEvent('pointerup', { bubbles: true })); row.click()
    })
    await act(async () => document.querySelector<HTMLButtonElement>('[data-task-action="select"]')!.click())
    await act(async () => container.querySelector<HTMLButtonElement>('[data-task-action="restore"]')!.click())
    assert.deepEqual(calls, [['archived-task', 'demo']])
    assert.equal(container.querySelectorAll('.mobile-task-row').length, 0)
    assert.equal(container.querySelector<HTMLButtonElement>('[data-task-action="restore"]')!.disabled, true)
  } finally {
    await act(async () => root.unmount())
    useProjectStore.setState(projectState, true); useTaskStore.setState(taskState, true); useManagedModeStore.setState(managedState, true)
    scheduleApi.list = originalList
    await window.happyDOM.close()
  }
})

test('mobile board confirms start, uses the selected project, and exposes failures; copy can retry', async () => {
  const { window } = installDomEnvironment()
  Object.assign(globalThis, { history: window.history })
  window.matchMedia = (() => ({ matches: true, addEventListener() {}, removeEventListener() {} })) as any
  const projectState = useProjectStore.getState(), taskState = useTaskStore.getState(), managedState = useManagedModeStore.getState()
  const originalList = scheduleApi.list
  const calls: unknown[][] = []
  let failStart = false, failCopy = true
  scheduleApi.list = async () => ({ schedules: [] })
  useProjectStore.setState({ activeProject: { id: 'demo', name: 'Demo', path: '/demo', steps: {}, workflows: [{ id: 'flow', name: 'Flow' }] } as unknown as Project, activeWorkflowId: 'flow' })
  const task = { id: 'task', title: 'Demo task', status: 'ready', workflow_id: 'flow', steps: [{ step_key: 'do', status: 'pending', started_at: null }], created_at: '2026-10-01' } as Task
  useTaskStore.setState({ tasks: [task], loading: false, listQuery: { projectId: 'demo', workflowId: 'flow', archived: false }, fetchTasks: async () => {},
    runTask: async (...args) => { calls.push(args); if (failStart) throw new Error('start failed demo') },
    copyTask: async (...args) => { calls.push(args); if (failCopy) throw new Error('copy failed demo'); return task },
  })
  useManagedModeStore.setState({ load: async () => {} })
  const container = document.body.appendChild(document.createElement('div')), root = createRoot(container)
  const openMenu = async () => {
    await act(async () => container.querySelector('.mobile-task-row')!.dispatchEvent(new window.MouseEvent('contextmenu', { bubbles: true, cancelable: true })))
    assert.ok(document.querySelector('.mobile-task-menu'))
    assert.equal(Boolean(container.querySelector('.mobile-task-selection-header')), false)
  }
  try {
    await act(async () => root.render(<MemoryRouter><I18nProvider><TaskList /></I18nProvider></MemoryRouter>))
    assert.equal(Boolean(container.querySelector('.mobile-task-row-more')), false)
    assert.equal(Boolean(container.querySelector('.mobile-task-toolbar .mobile-toolbar-icon-button')), true)
    await act(async () => container.querySelector<HTMLButtonElement>('.mobile-task-toolbar .mobile-toolbar-icon-button')!.click())
    assert.ok(document.querySelector('.mobile-task-menu select'))
    await act(async () => document.querySelector<HTMLButtonElement>('.mobile-sheet header button')!.click())
    await openMenu()
    await act(async () => document.querySelector<HTMLButtonElement>('.mobile-task-menu [data-task-action="start"]')!.click())
    assert.ok(document.querySelector('.mobile-task-menu') === null)
    assert.ok(document.querySelector('.confirm-dialog-panel'))
    assert.deepEqual(calls, [])
    await act(async () => document.querySelector<HTMLButtonElement>('.confirm-dialog-confirm')!.click())
    assert.deepEqual(calls, [['task', '', 'demo']])
    failStart = true
    await openMenu()
    await act(async () => document.querySelector<HTMLButtonElement>('.mobile-task-menu [data-task-action="start"]')!.click())
    await act(async () => document.querySelector<HTMLButtonElement>('.confirm-dialog-confirm')!.click())
    assert.match(container.querySelector('.mobile-task-notice')!.textContent || '', /start failed demo/)
    await openMenu()
    await act(async () => document.querySelector<HTMLButtonElement>('.mobile-task-menu [data-task-action="copy"]')!.click())
    assert.match(document.querySelector('.mobile-task-menu [role="alert"]')!.textContent || '', /copy failed demo/)
    failCopy = false
    await act(async () => document.querySelector<HTMLButtonElement>('.mobile-task-menu [data-task-action="copy"]')!.click())
    assert.ok(document.querySelector('.mobile-task-menu') === null)
    assert.equal(calls[2][0], 'task')
    assert.equal(calls[2][2], 'demo')
    await act(async () => useTaskStore.setState({ tasks: [{ ...task, status: 'waiting', status_reason: 'tool_approval',
      steps: [{ ...task.steps[0], status: 'running', waiting_reason: 'tool_approval' }] }] }))
    await openMenu()
    const menu = document.querySelector('.mobile-task-menu')!
    assert.doesNotMatch(menu.textContent || '', /Archive task|Delete|归档|删除/)
  } finally {
    await act(async () => root.unmount())
    useProjectStore.setState(projectState, true); useTaskStore.setState(taskState, true); useManagedModeStore.setState(managedState, true)
    scheduleApi.list = originalList
    await window.happyDOM.close()
  }
})
