import {installDomEnvironment} from './helpers/domEnv'
import test from 'node:test'
import assert from 'node:assert/strict'
import {act} from 'react'
import {createRoot} from 'react-dom/client'
import {I18nProvider,useLocaleStore} from '../src/i18n'
import {MemoryRouter} from 'react-router-dom'
import DigitalPersonHomeDetails from '../src/components/digital-person/DigitalPersonHomeDetails'
import DigitalPersonActivity from '../src/components/digital-person/DigitalPersonActivity'
import {digitalPersonApi,digitalRuntimeApi} from '../src/api/digitalPerson'
import {DigitalPersonRunNotificationStatus} from '../src/components/digital-person/DigitalPersonRunOutcome'

test('notification status combines actual success with failures, suppression, pending and unknown receipts',async t=>{
 const {window}=installDomEnvironment(),root=createRoot(document.body.appendChild(document.createElement('div')))
 t.after(async()=>{await act(async()=>root.unmount());await window.happyDOM.close()})
 useLocaleStore.setState({locale:'zh-CN'})
 const cases=[
  {state:'notified',expected:'已通知'},
  {state:'partially_notified',expected:'部分已通知'},
  {state:'delivery_failed',expected:'通知发送失败'},
  {state:'unknown',expected:'投递状态未知'},
  {state:'notifying',expected:'通知中'},
  {state:'suppressed',expected:'未发通知'},
  {state:'silent',expected:'未发通知'},
  {state:'silent',sent:1,expected:'已通知'},
  {state:'delivery_failed',sent:1,failed:1,expected:'部分已通知'},
  ...['delivery_failed','suppressed','deferred','unknown'].map(state=>({state:'notified',notice:state,expected:'部分已通知'})),
  {state:'silent',notice:'notified',expected:'已通知'},
  {state:'unknown',notice:'notified',expected:'部分已通知'},
 ]
 for(const item of cases){
  const run={id:'run',created_at:'2026-11-29T01:38:40Z',status:'silent',summary:'',...('sent' in item?{outcome:{sent:item.sent!,failed:'failed' in item?item.failed!:0,affinity_increased:0,affinity_decreased:0}}:{}),notification:{state:item.state,reason:'unknown'},delegation_notifications:'notice' in item?[{state:item.notice!,reason:'unknown'}]:[]}
  await act(async()=>root.render(<I18nProvider><DigitalPersonRunNotificationStatus run={run}/></I18nProvider>))
  assert.equal(document.body.textContent,item.expected,JSON.stringify(item))
 }
})


test('home and settings use projected receipt status even when stored run status is notified',async t=>{
 const {window}=installDomEnvironment(),root=createRoot(document.body.appendChild(document.createElement('div')))
 t.after(async()=>{await act(async()=>root.unmount());await window.happyDOM.close()})
 useLocaleStore.setState({locale:'zh-CN'})
 const run={id:'mixed',created_at:'2026-11-29T01:38:40Z',status:'notified',summary:'',has_details:false,processing:{messages:1,sessions:1,memories:0},notification:{state:'partially_notified',reason:'delivered'},outcome:{sent:1,failed:0,affinity_increased:0,affinity_decreased:0}}
 const records={checking:false,run_total:1,delegation_total:0,delegations:[],runs:[run]}
 t.mock.method(digitalPersonApi,'get',async()=>({enabled:true,reflection_enabled:true}))
 t.mock.method(digitalRuntimeApi,'records',async()=>records)
 await act(async()=>root.render(<I18nProvider><DigitalPersonHomeDetails kind="reflection" name="小研" state="idle" activity={null} affect={null} records={records} onClose={()=>{}}/></I18nProvider>))
 assert.match(document.querySelector('.digital-home-detail-run')!.textContent!,/部分已通知/)
 assert.equal(document.querySelectorAll('.digital-home-detail-run button').length,0)
 await act(async()=>root.render(<MemoryRouter><I18nProvider><DigitalPersonActivity/></I18nProvider></MemoryRouter>))
 assert.match(document.querySelector('[data-run-id="mixed"] .status-badge')!.textContent!,/部分已通知/)
 assert.equal(document.querySelectorAll('[data-run-id="mixed"] button').length,0)
})
