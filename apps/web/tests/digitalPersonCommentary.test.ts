import test from 'node:test'
import assert from 'node:assert/strict'
import {newCommentarySentences,recordedCommentary} from '../src/components/digital-person/digitalPersonCommentary'
import type {AssistantChatEvent} from '../src/stores/assistantStore'
const event=(delta:string):AssistantChatEvent=>({type:'TEXT_MESSAGE_CHUNK',phase:'commentary',source_item_id:'item',delta})
test('commentary keeps every sentence and incremental tail beyond all speech boundaries',()=>{
 for(const length of [48,49,120,160,1200,2401]){
  const text='查'.repeat(length)+'。第二句。尾巴'
  const handled=new Map<string|AssistantChatEvent,number>()
  const first=[event(text.slice(0,49))]
  const spoken=newCommentarySentences(first,handled)
  const events=[...first,event(text.slice(49)),{type:'TOOL_CALL_START'}]
  spoken.push(...newCommentarySentences(events,handled))
  spoken.push(...newCommentarySentences(events,handled))
  assert.equal(spoken.join(''),text,`length ${length}`)
  const message={id:'m',role:'assistant' as const,content:'',status:'succeeded' as const,events}
  assert.equal(recordedCommentary(message).join(''),text)
  assert.deepEqual(recordedCommentary({...message,events:[],event_summary:{commentary_preview:[{text,complete:true}]}}),[text])
 }
})
test('empty and reasoning events never enter commentary playback',()=>{
 assert.deepEqual(newCommentarySentences([{type:'REASONING_MESSAGE_CHUNK',delta:'分析'.repeat(2000)},event('  '),{type:'TOOL_CALL_START'}]),[])
})
