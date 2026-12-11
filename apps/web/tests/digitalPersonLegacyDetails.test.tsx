import {installDomEnvironment} from './helpers/domEnv'
import test from 'node:test'
import assert from 'node:assert/strict'
import {act} from 'react'
import {createRoot} from 'react-dom/client'
import {I18nProvider,useLocaleStore} from '../src/i18n'
import {digitalPersonApi,digitalRuntimeApi} from '../src/api/digitalPerson'
import DigitalPersonRunDetail from '../src/components/digital-person/DigitalPersonRunDetail'
import DigitalPersonHomeDetails from '../src/components/digital-person/DigitalPersonHomeDetails'
const base={created_at:'2026-11-29T00:11:17Z',status:'silent',summary:'',processing:{messages:2,sessions:1,memories:0},outcome:{sent:0,failed:0,affinity_increased:0,affinity_decreased:0}}
test('legacy missing has_details is resolved from detail before exposing a disclosure',async t=>{
 const {window}=installDomEnvironment(),root=createRoot(document.body.appendChild(document.createElement('div')))
 useLocaleStore.setState({locale:'zh-CN'})
 t.after(async()=>{await act(async()=>root.unmount());await window.happyDOM.close()})
 const runs=[{...base,id:'empty'},{...base,id:'summary',processing:undefined,summary:'今天已确认交付。'},{...base,id:'placeholder'},{...base,id:'failed',status:'failed'},{...base,id:'modern',has_details:false}]
 const calls:string[]=[]
 t.mock.method(digitalPersonApi,'get',async()=>({enabled:true,reflection_enabled:true}))
 t.mock.method(globalThis,'fetch',async input=>{
  const path=String(input);calls.push(path)
  if(path.includes('/activity/records'))return Response.json({checking:false,run_total:5,delegation_total:0,delegations:[],runs})
  const id=path.split('/').at(-1),run=runs.find(item=>item.id===id)!
  return Response.json({...run,summary:id==='summary'?'今天已确认交付。':id==='placeholder'?'已完成内部记忆整理':'',draft_summary:id==='placeholder'?'本轮仅内部整理，普通通知不投递；委派通知单独处理。':null,error:id==='failed'?'思考请求超时':null,notification_message:null,notification:{state:'suppressed',reason:'quiet_hours'}})
 })
 const records=await digitalRuntimeApi.records()
 assert.deepEqual(records.runs.map(run=>run.has_details),[false,true,false,true,false])
 assert.equal(calls.length,5)
 assert.equal(calls.some(path=>path.endsWith('/modern')),false)
 assert.equal('has_details' in runs[0],false)
 await act(async()=>root.render(<I18nProvider><DigitalPersonHomeDetails kind="reflection" name="小研" state="idle" activity={null} affect={null} onClose={()=>{}} records={records}/></I18nProvider>))
 const rows=document.querySelectorAll('.digital-home-detail-run')
 for(const index of [0,2,4]){
  assert.equal(rows[index].querySelectorAll('button,[aria-expanded],.digital-run-header-arrow').length,0)
  await act(async()=>rows[index].querySelector<HTMLElement>('.digital-run-header')!.click())
  assert.equal(rows[index].querySelector('.digital-person-run-detail')===null,true)
 }
 for(const [index,expected] of [[1,'今天已确认交付。'],[3,'思考请求超时']] as const){
  await act(async()=>rows[index].querySelector<HTMLButtonElement>('button')!.click())
  assert.match(rows[index].querySelector('.digital-person-run-detail')!.textContent!,new RegExp(expected))
 }
 assert.equal(calls.length,5,'opening reuses the legacy detail lookup')
 assert.match(rows[0].textContent!,/2条消息.*1个会话.*未发通知.*好感度 0/s)
})
test('modern records keep lazy details and legacy lookup errors stay load errors',async t=>{
 const {window}=installDomEnvironment();t.after(async()=>window.happyDOM.close())
 let legacy=false,calls=0
 t.mock.method(globalThis,'fetch',async input=>{
  calls++
  if(String(input).includes('/activity/records'))return Response.json({checking:false,run_total:1,delegation_total:0,delegations:[],runs:[{...base,id:'one',...(legacy?{}:{has_details:false})}]})
  return Response.json({detail:'暂时无法读取详情'},{status:503})
 })
 assert.equal((await digitalRuntimeApi.records()).runs[0].has_details,false)
 assert.equal(calls,1)
 legacy=true
 await assert.rejects(digitalRuntimeApi.records(),/暂时无法读取详情/)
 assert.equal(calls,3)
})


test('legacy disclosure uses visible results rather than sent or failed counts',async t=>{
 const {window}=installDomEnvironment();t.after(async()=>window.happyDOM.close())
 const cases=[
  {id:'memory',processing:{...base.processing,memories:1},expected:true},
  {id:'draft',draft_summary:'已保存的实际分析结果。',expected:true},
  {id:'message',notification_message:'明天交付。',expected:true},
  {id:'delivery-error',status:'delivery_failed',error:'通知目标会话已归档或删除',expected:true},
  {id:'receipt-error',outcome:{...base.outcome,failed:1,delivery_failure_reasons:['渠道连接超时']},expected:true},
  {id:'failed-count',status:'delivery_failed',outcome:{...base.outcome,failed:1},expected:false},
  {id:'sent-count',outcome:{...base.outcome,sent:1},expected:false},
  {id:'affinity-only',outcome:{...base.outcome,affinity_increased:1},expected:false},
  {id:'whitespace',summary:' \n ',draft_summary:'  ',expected:false},
 ]
 t.mock.method(globalThis,'fetch',async input=>{
  if(String(input).includes('/activity/records'))return Response.json({checking:false,run_total:cases.length,delegation_total:0,delegations:[],runs:cases.map(({id})=>({...base,id}))})
  return Response.json({...base,...cases.find(item=>String(input).endsWith('/'+item.id))})
 })
 const result=await digitalRuntimeApi.records()
 assert.deepEqual(result.runs.map(run=>run.has_details),cases.map(item=>item.expected))
})

test('delivery retry refreshes a prefetched legacy detail instead of reusing its old error',async t=>{
 const {window}=installDomEnvironment(),root=createRoot(document.body.appendChild(document.createElement('div')))
 t.after(async()=>{await act(async()=>root.unmount());await window.happyDOM.close()})
 const initial={...base,id:'retry',status:'delivery_failed',error:'渠道连接超时'}
 let refreshes=0,retried=false
 t.mock.method(digitalRuntimeApi,'runDetail',async()=>{refreshes++;return {...base,id:'retry',status:'notified',notification_message:'真实通知已送达'}})
 await act(async()=>root.render(<I18nProvider><DigitalPersonRunDetail id="retry" busy={false} initialData={initial} onRetryDelivery={async()=>{retried=true}}/></I18nProvider>))
 assert.equal(refreshes,0)
 assert.match(document.querySelector('[role="alert"]')!.textContent!,/渠道连接超时/)
 await act(async()=>document.querySelector<HTMLButtonElement>('[data-retry-delivery]')!.click())
 assert.equal(retried,true)
 assert.equal(refreshes,1)
 assert.equal(document.querySelector('[role="alert"]')===null,true)
 assert.match(document.body.textContent!,/真实通知已送达/)
})


test('legacy metadata and an overlapping detail read share the same request',async t=>{
 const {window}=installDomEnvironment();t.after(async()=>window.happyDOM.close())
 let details=0,release!:(response:Response)=>void
 t.mock.method(globalThis,'fetch',async input=>{
  if(String(input).includes('/activity/records'))return Response.json({checking:false,run_total:1,delegation_total:0,delegations:[],runs:[{...base,id:'shared'}]})
  details++
  return new Promise<Response>(resolve=>{release=resolve})
 })
 const direct=digitalRuntimeApi.runDetail('shared'),records=digitalRuntimeApi.records()
 await new Promise(resolve=>setImmediate(resolve))
 assert.equal(details,1)
 release(Response.json({...base,id:'shared'}))
 await direct
 assert.equal((await records).runs[0].has_details,false)
 assert.equal(details,1)
})
