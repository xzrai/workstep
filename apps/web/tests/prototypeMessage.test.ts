import assert from 'node:assert/strict'
import test from 'node:test'
import {prototypeMessage} from '../src/components/prototype/prototypeMessage'
import type {PrototypeSelection} from '../src/api/prototype'

test('region comments retain a bounded list of target locators in history',()=>{
  const region={kind:'region',tag:'region',node_id:null,version:'v1',text:'First / Second',styles:{},ancestors:[],
    rect:{x:10,y:20,width:200,height:100},region:{x:10,y:20,width:200,height:100},
    elements:[{node_id:'n1',selector:'#first',text:'First',source_location:{line:3}},{node_id:'n2',selector:'#second',text:'Second',source_location:{line:4}}]} as PrototypeSelection
  const message=prototypeMessage('index.html','Align these cards',region)
  assert.match(message,/region/)
  assert.match(message,/#first/)
  assert.match(message,/#second/)
  assert.match(message,/index.html:3/)
  assert.ok(message.endsWith('Align these cards'))
})
