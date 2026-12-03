import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { startSessionTouchGesture, reorderSessionIds } from '../src/utils/sidebarSessionTouch'

test('reorder supports both insertion edges and rejects foreign or missing sessions', () => {
  const ids = ['a', 'b', 'c', 'd']
  assert.deepEqual(reorderSessionIds(ids, 'a', 'c', false), ['b', 'c', 'a', 'd'])
  assert.deepEqual(reorderSessionIds(ids, 'd', 'b', true), ['a', 'd', 'b', 'c'])
  assert.deepEqual(reorderSessionIds(ids, 'foreign', 'c', true), ids)
  assert.deepEqual(reorderSessionIds(ids, 'a', 'missing', true), ids)
  assert.deepEqual(reorderSessionIds(ids, 'a', 'a', false), ids)
  assert.deepEqual(ids, ['a', 'b', 'c', 'd'])
})

test('long press opens menu, continued movement reorders and suppresses scrolling', async () => {
  const { window } = installDomEnvironment()
  const row = document.body.appendChild(document.createElement('div'))
  const events: string[] = []
  const cancel = startSessionTouchGesture({ pointerId: 1, clientX: 20, clientY: 20, currentTarget: row }, {
    delay: 5, onMenu: () => events.push('menu'), onDrag: (_x, y) => events.push(`drag:${y}`),
    onDrop: () => events.push('drop'), onFinish: () => events.push('finish'), onSuppressClick: () => events.push('suppress'),
  })
  const move = (y: number) => {
    const event = new window.Event('touchmove', { bubbles: true, cancelable: true })
    Object.defineProperty(event, 'touches', { value: [{ clientX: 20, clientY: y }] })
    row.dispatchEvent(event)
    return event.defaultPrevented
  }
  await new Promise(resolve => setTimeout(resolve, 15))
  assert.deepEqual(events, ['suppress', 'menu'])
  assert.equal(move(50), true)
  const end = new window.Event('touchend', { bubbles: true, cancelable: true })
  row.dispatchEvent(end)
  assert.equal(end.defaultPrevented, true, 'release must not generate a menu-closing mouse click')
  assert.deepEqual(events, ['suppress', 'menu', 'drag:50', 'drop', 'suppress', 'finish'])
  cancel()
})

test('scroll before long press cancels the gesture without preventing scrolling', async () => {
  const { window } = installDomEnvironment()
  const row = document.body.appendChild(document.createElement('div'))
  const events: string[] = []
  startSessionTouchGesture({ pointerId: 1, clientX: 20, clientY: 20, currentTarget: row }, {
    delay: 5, onMenu: () => events.push('menu'), onDrag: () => events.push('drag'),
    onDrop: () => events.push('drop'), onFinish: () => {}, onSuppressClick: () => {},
  })
  const event = new window.Event('touchmove', { bubbles: true, cancelable: true })
  Object.defineProperty(event, 'touches', { value: [{ clientX: 20, clientY: 60 }] })
  row.dispatchEvent(event)
  await new Promise(resolve => setTimeout(resolve, 15))
  assert.equal(event.defaultPrevented, false)
  assert.deepEqual(events, [])
})

test('quick taps keep their native click and cleanup cancels a pending hold', async () => {
  const { window } = installDomEnvironment()
  const row = document.body.appendChild(document.createElement('div'))
  let menus = 0
  const options = { delay: 5, onMenu: () => menus++, onDrag: () => {}, onDrop: () => {}, onFinish: () => {}, onSuppressClick: () => {} }
  startSessionTouchGesture({ pointerId: 1, clientX: 20, clientY: 20, currentTarget: row }, options)
  const end = new window.Event('touchend', { bubbles: true, cancelable: true })
  row.dispatchEvent(end)
  assert.equal(end.defaultPrevented, false)
  const cancel = startSessionTouchGesture({ pointerId: 2, clientX: 20, clientY: 20, currentTarget: row }, options)
  cancel()
  await new Promise(resolve => setTimeout(resolve, 15))
  assert.equal(menus, 0)
})

test('stationary release keeps menu; cancellation during drag never saves', async () => {
  const { window } = installDomEnvironment()
  for (const dragging of [false, true]) {
    const row = document.body.appendChild(document.createElement('div'))
    const events: string[] = []
    startSessionTouchGesture({ pointerId: 1, clientX: 20, clientY: 20, currentTarget: row }, {
      delay: 5, onMenu: () => events.push('menu'), onDrag: () => events.push('drag'),
      onDrop: () => events.push('drop'), onFinish: () => {}, onSuppressClick: () => {},
    })
    await new Promise(resolve => setTimeout(resolve, 15))
    if (dragging) {
      const move = new window.Event('touchmove', { bubbles: true, cancelable: true })
      Object.defineProperty(move, 'touches', { value: [{ clientX: 20, clientY: 60 }] })
      row.dispatchEvent(move)
    }
    row.dispatchEvent(new window.Event(dragging ? 'touchcancel' : 'touchend', { bubbles: true }))
    assert.deepEqual(events, dragging ? ['menu', 'drag'] : ['menu'])
  }
})
