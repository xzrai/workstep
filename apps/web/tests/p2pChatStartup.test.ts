import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { holdChatStartup, finishChatStartup } from '../src/webrtc/chatStartup'

function setup(path = '/p2p/demo/chat?project=Demo&session=sample') {
  const { window } = installDomEnvironment()
  window.happyDOM.setURL('https://gateway.example' + path)
  document.head.innerHTML = '<style id="rtc-bootstrap-style">:root{color:black}.modal-overlay{position:fixed}</style>'
  document.body.innerHTML = '<div id="root"><div class="webrtc-pair-overlay"><input type="text" /></div></div>'
  return document.getElementById('root')!
}

test('direct chat startup retains the existing pairing surface through project and history loading', () => {
  const root = setup()
  const overlay = root.firstElementChild
  holdChatStartup(root)
  root.innerHTML = '<div>Welcome</div>'
  document.getElementById('rtc-bootstrap-style')?.remove()
  const cover = document.querySelector('workstep-chat-startup')
  assert.equal(cover?.shadowRoot?.querySelector('.webrtc-pair-overlay') === overlay, true)
  assert.equal(cover?.shadowRoot?.querySelector('input')?.type, 'password')
  root.innerHTML = '<div role="status">Loading</div>'
  finishChatStartup('another')
  assert.equal(Boolean(cover?.isConnected), true)
  finishChatStartup('sample')
  assert.equal(Boolean(cover?.isConnected), false)
  assert.equal(root.isConnected, true)
})

test('other routes stay untouched and back navigation releases a pending chat', () => {
  for (const url of ['/chat?session=sample', '/p2p/demo/tasks?session=sample', '/p2p/demo/chat']) {
    const root = setup(url)
    holdChatStartup(root)
    assert.equal(Boolean(root.querySelector('.webrtc-pair-overlay')), true)
  }
  holdChatStartup(setup())
  window.dispatchEvent(new Event('popstate'))
  assert.equal(Boolean(document.querySelector('workstep-chat-startup')), false)
})

test('stalled startup cannot block the workspace indefinitely', (context) => {
  const root = setup()
  let expire: (() => void) | undefined
  context.mock.method(window, 'setTimeout', (callback: () => void, ms: number) => {
    if (ms === 4000) expire = callback
    return 1
  })
  holdChatStartup(root)
  expire!()
  assert.equal(Boolean(document.querySelector('workstep-chat-startup')), false)
})
