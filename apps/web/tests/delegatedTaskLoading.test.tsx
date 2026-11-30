import {installDomEnvironment} from './helpers/domEnv'
import test from 'node:test'
import assert from 'node:assert/strict'
import {act} from 'react'
import {createRoot} from 'react-dom/client'
import {MemoryRouter} from 'react-router-dom'
import {I18nProvider} from '../src/i18n'
import DigitalPersonDelegationTimeline from '../src/components/digital-person/DigitalPersonDelegationTimeline'
import {useProjectStore} from '../src/stores/projectStore'
import {taskApi} from '../src/api/client'

test('delegated task opening delays feedback, locks immediately and clears pending timers',async()=>{
 const {window}=installDomEnvironment(),host=document.body.appendChild(document.createElement('div')),root=createRoot(host)
 window.innerWidth=390
 const originalGet=taskApi.get,projects=useProjectStore.getState()
 useProjectStore.setState({projects:[{id:'target',name:'开发项目',workflows:[]}] as any})
 let calls=0,finish:()=>void=()=>{},fail:()=>void=()=>{}
 taskApi.get=()=>{calls++;return new Promise((resolve,reject)=>{finish=()=>resolve({id:'task'} as any);fail=()=>reject(new Error('任务已删除'))})}
 const wait=()=>act(async()=>{await new Promise(resolve=>setTimeout(resolve,250))})
 try{
  await act(async()=>root.render(<MemoryRouter><I18nProvider><DigitalPersonDelegationTimeline items={[{id:'d',project_id:'target',session_id:'',task_id:'task',title:'委派任务',instruction:'执行',status:'completed'}]} viewedResults={{}} loading={false} pageError={false} canLoadMore={false} onLoadMore={()=>{}} onOpen={()=>{}}/></I18nProvider></MemoryRouter>))
  const row=host.querySelector<HTMLButtonElement>('.digital-home-work-summary')!
  await act(async()=>{row.click();row.click()})
  assert.equal(calls,1);assert.equal(row.disabled,true);assert.equal(row.getAttribute('aria-busy'),'true')
  assert.equal(Boolean(row.querySelector('.spinner')),false,'fast requests must not flash a spinner')
  await act(async()=>finish());await wait()
  assert.equal(row.disabled,false);assert.equal(Boolean(row.querySelector('.spinner')),false)
  await act(async()=>row.click());await wait()
  assert.equal(Boolean(row.querySelector('.spinner')),true,'slow requests keep visible feedback')
  await act(async()=>row.click());assert.equal(calls,2)
  await act(async()=>fail());assert.equal(row.disabled,false);assert.equal(Boolean(row.querySelector('.spinner')),false)
  assert.match(host.querySelector('[role="alert"]')?.textContent??'',/任务已删除/)
  await act(async()=>row.click());await act(async()=>root.unmount());await wait();await act(async()=>finish())
 }finally{await act(async()=>root.unmount());taskApi.get=originalGet;useProjectStore.setState(projects);await window.happyDOM.close()}
})
