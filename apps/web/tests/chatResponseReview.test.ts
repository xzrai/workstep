import test from 'node:test'
import assert from 'node:assert/strict'
import { createAssistantStore } from '../src/stores/assistantStore'

test('ordinary review messages remain separate and keep the chat running until its reply ends', () => {
  const create = createAssistantStore({ channel: 'session_chat' })
  const store = create.getState()
  const session_id = 'ordinary'
  const channel = 'session_chat'
  store.handleWsEvent({ type: 'TEXT_MESSAGE_START', messageId:'draft', session_id, channel })
  store.handleWsEvent({
    type:'CUSTOM', name:'workstep.chat_response_review', messageId:'review', session_id, channel,
    value:{ content:'', status:'running', response_review:{kind:'review',outcome:'running',turn_id:'turn',reply_id:'draft'} },
  })
  const state = () => create.getState().sessions[session_id]
  assert.equal(state().running, true)
  assert.deepEqual(state().messages.map(m => [m.id, m.status]), [['draft','succeeded'],['review','running']])
  store.handleWsEvent({
    type:'CUSTOM', name:'workstep.chat_response_review', messageId:'review', session_id, channel,
    value:{ content:'缺少验证结果', status:'succeeded', engine:'pydantic_ai', model:'review-model',
      response_review:{kind:'review',outcome:'rejected',turn_id:'turn',reply_id:'draft'} },
  })
  assert.equal(state().messages[1]?.content,'缺少验证结果')
  assert.equal(state().messages[1]?.model,'review-model')
  assert.equal(state().running,true)
  store.handleWsEvent({ type:'TEXT_MESSAGE_END', messageId:'draft', session_id, channel, status:'succeeded' })
  assert.equal(state().running,false)
})
