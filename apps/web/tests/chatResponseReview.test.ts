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
    value:{ content:'', status:'running', prompt:'Captured reviewer instructions',
      response_review:{kind:'review',outcome:'running',turn_id:'turn',reply_id:'draft'} },
  })
  const state = () => create.getState().sessions[session_id]
  assert.equal(state().running, true)
  assert.deepEqual(state().messages.map(m => [m.id, m.status]), [['draft','succeeded'],['review','running']])
  store.handleWsEvent({
    type:'CUSTOM', name:'workstep.chat_response_review', messageId:'review', session_id, channel,
    value:{ content:'缺少', status:'running',
      response_review:{kind:'review',outcome:'running',turn_id:'turn',reply_id:'draft'} },
  })
  assert.equal(state().messages[1]?.content,'缺少')
  assert.equal(state().messages[1]?.status,'running')
  assert.equal(state().running,true)
  store.handleWsEvent({
    type:'CUSTOM', name:'workstep.chat_response_review', messageId:'review', session_id, channel,
    value:{ content:'缺少验证结果', status:'succeeded', engine:'pydantic_ai', model:'review-model',
      response_review:{kind:'review',outcome:'rejected',turn_id:'turn',reply_id:'draft'} },
  })
  assert.equal(state().messages[1]?.content,'缺少验证结果')
  assert.equal(state().messages[1]?.model,'review-model')
  assert.equal(state().messages[1]?.prompt,'Captured reviewer instructions')
  assert.equal(state().running,true)
  store.handleWsEvent({
    type:'CUSTOM', name:'workstep.chat_response_review', messageId:'revision', session_id, channel,
    value:{ content:'', status:'error',
      response_review:{kind:'revision',outcome:'error',turn_id:'turn',reply_id:'draft',error:'Quota exceeded.'} },
  })
  assert.equal(state().messages[2]?.response_review?.error, 'Quota exceeded.')
  assert.equal(state().messages[2]?.content, '')
  store.handleWsEvent({ type:'TEXT_MESSAGE_END', messageId:'draft', session_id, channel, status:'succeeded' })
  assert.equal(state().running,false)
})

test('a stopped review event does not restart the chat after the stop request', () => {
  const store = createAssistantStore({ channel: 'session_chat' })
  const session_id = 'ordinary'
  const channel = 'session_chat'
  const { handleWsEvent, markStopped } = store.getState()
  handleWsEvent({ type:'TEXT_MESSAGE_START', messageId:'draft', session_id, channel })
  const review = { kind:'review', turn_id:'turn', reply_id:'draft' }
  handleWsEvent({ type:'CUSTOM', name:'workstep.chat_response_review', messageId:'review', session_id, channel,
    value:{ content:'', status:'running', response_review:{...review,outcome:'running'} } })
  markStopped(session_id)
  handleWsEvent({ type:'CUSTOM', name:'workstep.chat_response_review', messageId:'review', session_id, channel,
    value:{ content:'', status:'stopped', response_review:{...review,outcome:'stopped'} } })
  const session = store.getState().sessions[session_id]
  assert.equal(session.running, false)
  assert.equal(session.messages[1]?.status, 'stopped')
})
