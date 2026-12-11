import assert from 'node:assert/strict'
import { afterEach, test } from 'node:test'
import { JSDOM } from 'jsdom'
import { DirectWorkstepWorkspace } from '../src/DirectWorkstepWorkspace'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import { ProjectsPage } from '../src/ProjectsPage'
import { PortalHeader } from '../src/PortalHeader'

const dom=new JSDOM('<!doctype html><html><body></body></html>',{url:'https://gateway.test/'})
Object.assign(globalThis,{window:dom.window,document:dom.window.document,HTMLElement:dom.window.HTMLElement,MutationObserver:dom.window.MutationObserver,Event:dom.window.Event,localStorage:dom.window.localStorage,sessionStorage:dom.window.sessionStorage})
// These UI fixtures explicitly exercise Chinese error recovery.
Object.defineProperty(dom.window.navigator, 'language', { configurable: true, value: 'zh-CN' })
Object.defineProperty(globalThis,'navigator',{configurable:true,value:dom.window.navigator})
const {cleanup,render,screen,fireEvent,waitFor}=await import('@testing-library/react')
const originalFetch=globalThis.fetch
const originalSubmit=dom.window.HTMLFormElement.prototype.submit
afterEach(()=>{cleanup();globalThis.fetch=originalFetch;dom.window.HTMLFormElement.prototype.submit=originalSubmit;
 dom.window.localStorage.removeItem('workstep-device');dom.window.localStorage.removeItem('workstep:last-workspace-page');dom.window.sessionStorage.removeItem('workstep-device')})

test('returning after a long absence opens the saved device conversation',async()=>{
 dom.window.localStorage.setItem('workstep:last-workspace-page',JSON.stringify({deviceId:'device-2',next:'chat?project=demo&session=reply-7'}))
 dom.window.localStorage.setItem('workstep-device','device-2')
 let submittedNext=''
 dom.window.HTMLFormElement.prototype.submit=function(){submittedNext=(this.elements.namedItem('next') as HTMLInputElement)?.value ?? ''}
 globalThis.fetch=async input=>{
  const url=String(input)
  if(url==='/api/auth/session')return Response.json({user:{id:'u'}})
  if(url==='/api/devices')return Response.json({devices:[{id:'device-1',name:'第一台',online:true},{id:'device-2',name:'上次设备',online:true}]})
  if(url==='/api/projects')return Response.json({projects:[]})
  if(url==='/api/devices/device-2/access')return Response.json({url:'https://gateway.test/workspace/device-2/',ticket:'ticket'})
  throw Error(url)
 }
 render(<MemoryRouter><ProjectsPage/></MemoryRouter>)
 await waitFor(()=>assert.equal(submittedNext,'chat?project=demo&session=reply-7'))
 assert.ok(screen.getByRole('tab',{name:/上次设备/}).getAttribute('aria-selected')==='true')
})

test('automatic entry keeps portal navigation and device tabs out of the first screen until requested',async()=>{
 let acceptSession!:(response:Response)=>void
 let acceptAccess!:(response:Response)=>void
 let submitted=0
 let accessSignal:AbortSignal | null | undefined
 dom.window.HTMLFormElement.prototype.submit=function(){submitted++}
 globalThis.fetch=async (input,init)=>{
  const url=String(input)
  if(url==='/api/auth/session')return new Promise(resolve=>{acceptSession=resolve})
  if(url==='/api/devices')return Response.json({devices:[{id:'d',name:'研发电脑',online:true},{id:'e',name:'测试电脑',online:true}]})
  if(url==='/api/projects')return Response.json({projects:[]})
  if(url==='/api/devices/d/access'){accessSignal=init?.signal;return new Promise(resolve=>{acceptAccess=resolve})}
  if(url==='/api/devices/e/access')return Response.json({url:'https://gateway.test/workspace/e/',ticket:'other-ticket'})
  throw Error(url)
 }
 render(<MemoryRouter><ProjectsPage autoEnter portalHeader={<PortalHeader hasAdminAccess signedIn/>}/></MemoryRouter>)
 assert.ok(screen.queryByRole('navigation', { name: '工作台导航' }) === null)
 assert.ok(screen.queryByRole('tab') === null)
 acceptSession(Response.json({user:{id:'u'}}))
 await screen.findByText(/正在进入 研发电脑/)
 assert.ok(screen.queryByRole('navigation', { name: '工作台导航' }) === null)
 assert.ok(screen.queryByRole('tab') === null)
 fireEvent.click(screen.getByRole('button',{name:'选择其他设备'}))
 assert.ok(screen.getByRole('navigation',{name:'工作台导航'}))
 assert.ok(screen.getByRole('tab',{name:/研发电脑/}))
 assert.equal(accessSignal?.aborted,true)
 assert.ok(screen.queryByText(/正在进入 研发电脑/) === null)
 assert.ok(screen.getByRole('button',{name:'重新连接设备'}))
 acceptAccess(Response.json({url:'https://gateway.test/workspace/d/',ticket:'ticket'}))
 // Flush the stale response, even when the transport ignores cancellation.
 await new Promise(resolve=>setTimeout(resolve,0))
 assert.equal(submitted,0)
 fireEvent.click(screen.getByRole('tab',{name:/测试电脑/}))
 await waitFor(()=>assert.equal(submitted,1))
 assert.equal(screen.getByRole('tab',{name:/测试电脑/}).getAttribute('aria-selected'),'true')
})

test('automatic entry reveals the portal for offline devices and failed access',async()=>{
 for(const online of [false,true]){
  globalThis.fetch=async input=>{
   const url=String(input)
   if(url==='/api/auth/session')return Response.json({user:{id:'u'}})
   if(url==='/api/devices')return Response.json({devices:[{id:'d',name:'研发电脑',online}]})
   if(url==='/api/projects')return Response.json({projects:[]})
   if(url==='/api/devices/d/access')return new Response(null,{status:403})
   throw Error(url)
  }
  render(<MemoryRouter><ProjectsPage autoEnter portalHeader={<PortalHeader hasAdminAccess signedIn/>}/></MemoryRouter>)
  await screen.findByRole('navigation',{name:'工作台导航'})
  assert.ok(screen.getByRole('tab',{name:/研发电脑/}))
  if(online)assert.ok(screen.getByRole('button',{name:'重新连接'}))
  else assert.ok(screen.getByRole('heading',{name:'研发电脑 当前离线'}))
  cleanup()
 }
})

test('successful automatic entry submits the ticket without displaying the portal shell',async()=>{
 let submitted=0
 dom.window.HTMLFormElement.prototype.submit=function(){submitted++}
 globalThis.fetch=async input=>{
  const url=String(input)
  if(url==='/api/auth/session')return Response.json({user:{id:'u'}})
  if(url==='/api/devices')return Response.json({devices:[{id:'d',name:'研发电脑',online:true}]})
  if(url==='/api/projects')return Response.json({projects:[]})
  if(url==='/api/devices/d/access')return Response.json({url:'https://gateway.test/workspace/d/',ticket:'ticket'})
  throw Error(url)
 }
 render(<MemoryRouter><ProjectsPage autoEnter portalHeader={<PortalHeader hasAdminAccess signedIn/>}/></MemoryRouter>)
 await waitFor(()=>assert.equal(submitted,1))
 assert.ok(screen.queryByRole('navigation', { name: '工作台导航' }) === null)
 assert.ok(screen.queryByRole('tab') === null)
})

test('portal navigation consolidates devices and projects into My WorkStep',()=>{
 render(<MemoryRouter><PortalHeader hasAdminAccess signedIn/></MemoryRouter>)
 assert.equal(screen.getByRole('link',{name:'我的 WorkStep'}).getAttribute('href'),'/')
 assert.ok(screen.queryByRole('link', { name: '我的电脑' }) === null)
 assert.ok(screen.queryByRole('link', { name: '我的项目' }) === null)
 assert.ok(screen.queryByRole('link', { name: '用户组 Skills' }) === null)
})

test('unbound workspace goes to the existing installation guide',async()=>{
 globalThis.fetch=async input=>{
  if(String(input)==='/api/auth/session')return Response.json({user:{id:'u'}})
  if(String(input)==='/api/devices')return Response.json({devices:[]})
  if(String(input)==='/api/projects')return Response.json({projects:[]})
  throw Error(String(input))
 }
 render(<MemoryRouter><Routes><Route path="/" element={<ProjectsPage/>}/><Route path="/devices/empty" element={<h2>安装 WorkStep</h2>}/></Routes></MemoryRouter>)
 await screen.findByRole('heading',{name:'安装 WorkStep'})
})

test('unauthenticated workspace redirects to the single portal login page',async()=>{
 globalThis.fetch=async input=>{
  if(String(input)==='/api/auth/session')return new Response(null,{status:401})
  throw Error(`Unexpected request: ${String(input)}`)
 }
 render(<MemoryRouter><Routes><Route path="/" element={<ProjectsPage/>}/><Route path="/auth" element={<h2>登录工作台</h2>}/></Routes></MemoryRouter>)
 await screen.findByRole('heading',{name:'登录工作台'})
 assert.ok(screen.queryByRole('heading', { name: '我的 WorkStep' }) === null)
})

test('legacy initial-password flag does not block the authorized workspace',async()=>{
 const calls:string[]=[]
 globalThis.fetch=async input=>{
  const url=String(input);calls.push(url)
  if(url==='/api/auth/session')return Response.json({user:{id:'u',must_change_password:true}})
  if(url==='/api/devices')return Response.json({devices:[{id:'d',name:'已授权电脑',online:false}]})
  if(url==='/api/projects')return Response.json({projects:[]})
  throw Error(`Unexpected request: ${url}`)
 }
 render(<MemoryRouter><ProjectsPage/></MemoryRouter>)
 await screen.findByRole('tab',{name:/已授权电脑/})
 assert.ok(calls.includes('/api/devices'))
 assert.ok(calls.includes('/api/projects'))
 assert.ok(screen.queryByRole('alert') === null)
})

test('device tabs show names and open the current workspace directly without iframe',async()=>{
 const calls:string[]=[];const targets:string[]=[]
 dom.window.HTMLFormElement.prototype.submit=function(){targets.push(this.target)}
 globalThis.fetch=async input=>{
 const url=String(input);calls.push(url)
 if(url==='/api/auth/session')return Response.json({user:{id:'u'}})
 if(url==='/api/devices')return Response.json({devices:[{id:'d',name:'研发电脑',online:true},{id:'e',name:'测试服务器',online:true},{id:'off',name:'离线电脑',online:false}]})
 if(url==='/api/projects')return Response.json({projects:[]})
 if(url.endsWith('/access'))return Response.json({url:'https://gateway.test/workspace/'+url.split('/')[3]+'/',ticket:'ticket'})
 return Response.json({device_id:'d'})
 }
 render(<MemoryRouter><ProjectsPage/></MemoryRouter>)
 await waitFor(()=>assert.equal(targets.length,1))
 assert.equal(targets[0],'')
 assert.ok(document.querySelector('iframe') === null)
 assert.ok(screen.getByRole('tab',{name:/研发电脑/}))
 fireEvent.click(screen.getByRole('tab',{name:/测试服务器/}))
 await waitFor(()=>assert.equal(targets.length,2))
 assert.equal(document.querySelectorAll('iframe').length,0)
 fireEvent.click(screen.getByRole('tab',{name:/离线电脑/}))
 await screen.findByText('离线电脑 当前离线')
 assert.equal(calls.some(url=>url==='/api/devices/off/access'),false)
})

test('gateway device tabs and offline message preserve registered names including container hostnames',async()=>{
 globalThis.fetch=async input=>{
  const url=String(input)
  if(url==='/api/auth/session')return Response.json({user:{id:'u'}})
  if(url==='/api/devices')return Response.json({devices:[{id:'container',name:'93a1f068d205',online:false},{id:'workstation',name:'钊荣的电脑',online:false}]})
  if(url==='/api/projects')return Response.json({projects:[]})
  throw Error(url)
 }
 render(<MemoryRouter><ProjectsPage/></MemoryRouter>)
 await screen.findByRole('tab',{name:/93a1f068d205/})
 assert.ok(screen.getByRole('heading',{name:'93a1f068d205 当前离线'}))
 fireEvent.click(screen.getByRole('tab',{name:/钊荣的电脑/}))
 assert.ok(screen.getByRole('heading',{name:'钊荣的电脑 当前离线'}))
 assert.ok(screen.queryByText(/WorkStep 实例/) === null)
})

test('returning to devices waits for explicit entry instead of reopening the device',async()=>{
 let access=0,submitted=0
 dom.window.HTMLFormElement.prototype.submit=function(){submitted++}
 globalThis.fetch=async input=>{
  const url=String(input)
  if(url==='/api/auth/session')return Response.json({user:{id:'u'}})
  if(url==='/api/devices')return Response.json({devices:[{id:'d',name:'研发电脑',online:true}]})
  if(url==='/api/projects')return Response.json({projects:[]})
  if(url==='/api/devices/d/access'){access++;return Response.json({url:'https://gateway.test/workspace/d/',ticket:'ticket'})}
  throw Error(url)
 }
 render(<MemoryRouter initialEntries={['/devices']}><ProjectsPage/></MemoryRouter>)
 assert.ok(await screen.findByRole('tab',{name:/研发电脑/}))
 assert.ok(screen.getByRole('button',{name:'进入设备工作台'}))
 assert.equal(access,0)
 assert.equal(submitted,0)
 fireEvent.click(screen.getByRole('button',{name:'进入设备工作台'}))
 await waitFor(()=>assert.equal(submitted,1))
 assert.equal(access,1)
})

test('project-only instance switches authorized projects without requesting whole-device access',async()=>{
 const calls:string[]=[]
 dom.window.HTMLFormElement.prototype.submit=function(){}
 globalThis.fetch=async input=>{
 const url=String(input);calls.push(url)
 if(url==='/api/auth/session')return Response.json({user:{id:'u'}})
 if(url==='/api/devices')return Response.json({devices:[]})
 if(url==='/api/projects')return Response.json({projects:['A1','A2'].map((name,index)=>({id:'p'+index,name,device_id:'d',device_name:'A设备',device_online:true,access_level:'edit',grant_sources:['个人授权']}))})
 if(url.endsWith('/access'))return Response.json({url:'https://gateway.test/workspace/d/',ticket:'ticket'})
 return Response.json({device_id:'d'})
 }
 render(<MemoryRouter><ProjectsPage/></MemoryRouter>)
 await waitFor(()=>assert.ok(calls.includes('/api/projects/p0/access'), JSON.stringify(calls)))
 fireEvent.click(screen.getByRole('tab',{name:'A2'}))
 await waitFor(()=>assert.ok(calls.includes('/api/projects/p1/access')))
 assert.equal(calls.some(url=>url.includes('/devices/d/access')),false)
 assert.ok(screen.getByText('仅可访问已授权项目'))
})

test('connection failure follows the browser language without changing retry state',async()=>{
 const originalLanguage=navigator.language
 try{
  for(const[language,text]of[['zh-CN','网关或设备暂时断开，正在自动重连…'],['en-US','Gateway or device temporarily disconnected, reconnecting automatically...']]){
   Object.defineProperty(navigator,'language',{configurable:true,value:language})
   globalThis.fetch=async()=>new Response(null,{status:503})
   render(<DirectWorkstepWorkspace devices={[{id:'d',name:'电脑',online:true}]} projects={[]}/>)
   await screen.findByText(text)
   assert.ok(screen.getByRole('status').querySelector('.gateway-spinner'))
   assert.ok(screen.getByRole('button',{name:'立即重试'}))
   cleanup()
  }
 }finally{Object.defineProperty(navigator,'language',{configurable:true,value:originalLanguage})}
})

test('failed direct workspace access stays retryable and revoked access stops retrying',async()=>{
 let attempts=0
 dom.window.HTMLFormElement.prototype.submit=function(){}
 globalThis.fetch=async input=>{
 const url=String(input)
 if(url==='/api/auth/session')return Response.json({user:{id:'u'}})
 if(url==='/api/devices')return Response.json({devices:[{id:'d',name:'电脑',online:true}]})
 if(url==='/api/projects')return Response.json({projects:[]})
 if(url==='/api/devices/d/access')return ++attempts===1?new Response(null,{status:503}):new Response(null,{status:403})
 throw Error(url)
 }
 render(<MemoryRouter><ProjectsPage/></MemoryRouter>)
 await screen.findByText(/正在自动重连/)
 fireEvent.click(screen.getByRole('button',{name:'立即重试'}))
 await screen.findByRole('alert')
 assert.equal(attempts,2)
 assert.ok(document.querySelector('iframe') === null)
})

test('transient gateway restart automatically reissues the current device ticket',{timeout:12000},async()=>{
 let attempts=0
 dom.window.HTMLFormElement.prototype.submit=function(){}
 globalThis.fetch=async input=>{
 const url=String(input)
 if(url==='/api/auth/session')return Response.json({user:{id:'u'}})
 if(url==='/api/devices')return Response.json({devices:[{id:'d',name:'电脑',online:true}]})
 if(url==='/api/projects')return Response.json({projects:[]})
 if(url==='/api/devices/d/access')return ++attempts===1?new Response(null,{status:503}):Response.json({url:'https://gateway.test/workspace/d/',ticket:'ticket'})
 throw Error(url)
 }
 render(<MemoryRouter><ProjectsPage/></MemoryRouter>)
 await screen.findByText(/正在自动重连/)
 await waitFor(()=>assert.equal(attempts,2),{timeout:6000})
 assert.equal(screen.getByRole('tab',{name:/电脑/}).getAttribute('aria-selected'),'true')
})

test('offline device status refreshes and opens automatically when it comes online',async()=>{
 const originalTimer=globalThis.setTimeout
 globalThis.setTimeout=((callback:any,delay?:number,...args:any[])=>originalTimer(callback,delay===10000?20:delay,...args)) as typeof setTimeout
 let lists=0,access=0
 dom.window.HTMLFormElement.prototype.submit=function(){}
 globalThis.fetch=async input=>{
 const url=String(input)
 if(url==='/api/auth/session')return Response.json({user:{id:'u'}})
 if(url==='/api/devices')return Response.json({devices:[{id:'d',name:'恢复上线电脑',online:++lists>1}]})
 if(url==='/api/projects')return Response.json({projects:[]})
 if(url==='/api/devices/d/access'){access++;return Response.json({url:'https://gateway.test/workspace/d/',ticket:'ticket'})}
 throw Error(url)
 }
 try {
 render(<MemoryRouter><ProjectsPage/></MemoryRouter>)
 await waitFor(()=>assert.equal(access,1))
 assert.ok(lists>=2)
 assert.equal(screen.getByRole('tab',{name:/恢复上线电脑/}).getAttribute('aria-selected'),'true')
 } finally {cleanup();globalThis.setTimeout=originalTimer}
})


test('workspace recovery stays in the portal until the user retries, even after device refresh',async()=>{
 let access=0,submitted=0
 dom.window.localStorage.setItem('workstep:last-workspace-page',JSON.stringify({deviceId:'d',next:'chat?project=demo&session=old'}))
 dom.window.HTMLFormElement.prototype.submit=function(){submitted++}
 globalThis.fetch=async input=>{
  const url=String(input)
  if(url==='/api/auth/session')return Response.json({user:{id:'u'}})
  if(url==='/api/devices')return Response.json({devices:[{id:'d',name:'研发电脑',online:true}]})
  if(url==='/api/projects')return Response.json({projects:[]})
  if(url==='/api/devices/d/access'){access++;return Response.json({url:'https://gateway.test/workspace/d/',ticket:'ticket'})}
  throw Error(url)
 }
 render(<MemoryRouter initialEntries={['/?workspace_recovery=1']}><ProjectsPage autoEnter portalHeader={<PortalHeader hasAdminAccess signedIn/>}/></MemoryRouter>)
 await screen.findByRole('tab',{name:/研发电脑/})
 assert.ok(screen.getByRole('navigation',{name:'工作台导航'}))
 assert.match(screen.getByRole('alert').textContent ?? '',/连接失败/)
 assert.equal(access,0)
 assert.equal(submitted,0)
 fireEvent.click(screen.getByRole('button',{name:'重新连接设备'}))
 await waitFor(()=>assert.equal(submitted,1))
 assert.equal(access,1)
})
