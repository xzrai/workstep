import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { I18nProvider, useLocaleStore } from '../src/i18n'
import SidebarSessionGroups from '../src/components/SidebarSessionGroups'
import { chatGroupApi, type GroupMutation } from '../src/api/chatGroups'

test('touch session moves use the desktop group API, reject protected sessions, and surface failures', async () => {
  const { window } = installDomEnvironment()
  useLocaleStore.setState({ locale: 'zh-CN', language: null })
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  const original = { ...chatGroupApi }
  const groups = [{ id: 'first', name: '第一组', source: 'chat' as const, session_ids: ['s1'] }, { id: 'second', name: '第二组', source: 'chat' as const, session_ids: [] }]
  const calls: GroupMutation[] = []
  let touch!: { over: (x: number, y: number, sessionId: string) => boolean; drop: () => void; clear: () => void }
  chatGroupApi.list = async () => ({ groups })
  chatGroupApi.mutate = async (_pid, request) => { calls.push(request); return { groups, removed: [], skipped: [] } }
  try {
    await act(async () => root.render(<I18nProvider><SidebarSessionGroups projectId="touch" source="chat" canManage
      sessions={[{ id: 's1', title: '一' }, { id: 's2', title: '二' }, { id: 'hub', title: '管家', lifecycle_protected: true }] as never}
      renderSession={(s, _create, handlers) => { touch = handlers; return <div key={s.id} data-id={s.id}>{s.title}</div> }} /></I18nProvider>))
    const header = document.querySelector('[data-session-group="second"] .sidebar-session-group-header')!
    document.elementsFromPoint = () => [header] as never
    await act(async () => { assert.equal(touch.over(20, 20, 's2'), true); touch.drop() })
    assert.deepEqual(calls[0], { action: 'move', group_id: 'second', session_id: 's2' })
    await act(async () => { touch.clear(); assert.equal(touch.over(20, 20, 'hub'), false); touch.drop() })
    assert.equal(calls.length, 1)
    document.elementsFromPoint = () => [document.querySelector('.sidebar-session-group-ungrouped')!] as never
    await act(async () => { assert.equal(touch.over(20, 20, 's1'), true); touch.drop() })
    assert.deepEqual(calls[1], { action: 'move', group_id: null, session_id: 's1' })
    document.elementsFromPoint = () => [document.body] as never
    await act(async () => { assert.equal(touch.over(20, 20, 's1'), false); touch.drop() })
    assert.equal(calls.length, 2, 'foreign targets must not save a stale group destination')
    chatGroupApi.mutate = async () => { throw new Error('保存失败') }
    document.elementsFromPoint = () => [header] as never
    await act(async () => { touch.over(20, 20, 's1'); touch.drop() })
    assert.equal(document.querySelector('.sidebar-session-group-error')?.textContent?.includes('保存失败'), true)
  } finally { Object.assign(chatGroupApi, original); await act(async () => root.unmount()); await window.happyDOM.close() }
})

test('long-pressed groups reorder or nest exactly like desktop and reject a parent dropped into its child', async () => {
  const { window } = installDomEnvironment()
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  const original = { ...chatGroupApi }
  const groups = [{ id: 'a', name: 'A', source: 'chat' as const, session_ids: [] }, { id: 'b', name: 'B', source: 'chat' as const, session_ids: [] }, { id: 'child', name: '子组', source: 'chat' as const, session_ids: [], parent_id: 'a' }]
  const calls: GroupMutation[] = []
  chatGroupApi.list = async () => ({ groups })
  chatGroupApi.mutate = async (_pid, request) => { calls.push(request); return { groups, removed: [], skipped: [] } }
  const timeout = window.setTimeout.bind(window)
  window.setTimeout = ((fn: TimerHandler, delay?: number) => timeout(fn, delay === 500 ? 1 : delay)) as typeof window.setTimeout
  const header = (id: string) => document.querySelector<HTMLElement>(`[data-session-group="${id}"] > .sidebar-session-group-header`)!
  try {
    await act(async () => root.render(<I18nProvider><SidebarSessionGroups projectId="touch-group" source="chat" canManage sessions={[]} renderSession={() => null} /></I18nProvider>))
    const drag = async (source: string, target: string, y: number, cancel = false) => {
      const start = new window.PointerEvent('pointerdown', { bubbles: true, pointerType: 'touch', isPrimary: true, pointerId: 1, clientX: 10, clientY: 10 })
      await act(async () => { header(source).dispatchEvent(start); await new Promise(resolve => setTimeout(resolve, 15)) })
      assert.equal(document.querySelectorAll('.sidebar-action-menu').length, 1, 'hold opens the group menu')
      header(target).getBoundingClientRect = () => ({ top: 100, height: 40 }) as DOMRect
      document.elementsFromPoint = () => [header(target)] as never
      const move = new window.Event('touchmove', { bubbles: true, cancelable: true })
      Object.defineProperty(move, 'touches', { value: [{ clientX: 20, clientY: y }] })
      await act(async () => document.dispatchEvent(move))
      await act(async () => document.dispatchEvent(new window.Event(cancel ? 'touchcancel' : 'touchend', { bubbles: true, cancelable: true })))
    }
    await drag('b', 'a', 102)
    assert.deepEqual(calls[0], { action: 'reorder', group_id: 'b', target_group_id: 'a', before: true })
    await drag('b', 'a', 138)
    assert.deepEqual(calls[1], { action: 'reorder', group_id: 'b', target_group_id: 'a', before: false })
    await drag('b', 'a', 120)
    assert.deepEqual(calls[2], { action: 'move_group', group_id: 'b', parent_id: 'a' })
    await drag('a', 'child', 120)
    assert.equal(calls.length, 3)
    await drag('b', 'a', 120, true)
    assert.equal(calls.length, 3, 'cancel never saves')
  } finally { Object.assign(chatGroupApi, original); await act(async () => root.unmount()); await window.happyDOM.close() }
})
