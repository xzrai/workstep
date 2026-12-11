import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test, { beforeEach } from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { I18nProvider, useLocaleStore } from '../src/i18n'
import GatewayPlatformSettings, { validGatewayPlatformUrl } from '../src/pages/GatewayPlatformSettings'
import RemoteAccessSettings from '../src/pages/RemoteAccessSettings'
import { useManagedModeStore } from '../src/stores/managedModeStore'

beforeEach(() => useLocaleStore.getState().setLocale('zh-CN'))

test('changed signing key explains recovery and clears trust only after confirmation', async () => {
 const { window } = installDomEnvironment(); const original = globalThis.fetch
 const writes: string[] = []; let reset = false
 globalThis.fetch = async (input, init) => {
  const url = String(input)
  if (init?.method) writes.push(url)
  if (url.endsWith('/reset-trust')) {
   assert.deepEqual(JSON.parse(init!.body as string), {url:'https://gateway.example.com',fingerprint:'old-key'})
   reset = true
  }
  if (url.endsWith('/login')) return reset
   ? Response.json({authorization_url:'https://gateway.example.com/desktop/login?state=new'})
   : Response.json({detail:{code:'gateway_key_changed',fingerprint:'old-key'}},{status:409})
  return Response.json({url:'https://gateway.example.com',enabled:true,authenticated:false,online:false,package_locked:false})
 }
 const container = document.body.appendChild(document.createElement('div')); const root = createRoot(container)
 try {
  await act(async()=>root.render(<I18nProvider><GatewayPlatformSettings/></I18nProvider>))
  const submit = async()=>act(async()=>container.querySelector('form')!.dispatchEvent(new window.Event('submit',{bubbles:true,cancelable:true})))
  await submit()
  assert.match(document.querySelector('[role=dialog]')?.textContent ?? '', /签名密钥.*变化/)
  assert.match(document.querySelector('[role=dialog]')?.textContent ?? '', /管理员/)
  assert.equal(reset,false)
  await act(async()=>document.querySelector<HTMLButtonElement>('.confirm-dialog-footer .btn-ghost')!.click())
  assert.equal(reset,false)
  assert.match(container.querySelector('[role=alert]')?.textContent ?? '', /签名密钥/)
  await submit()
  await act(async()=>document.querySelector<HTMLButtonElement>('.confirm-dialog-confirm')!.click())
  assert.equal(reset,true)
  assert.equal(writes.filter(url=>url.endsWith('/reset-trust')).length,1)
  assert.equal(writes.filter(url=>url.endsWith('/login')).length,3)
 } finally {await act(async()=>root.unmount());globalThis.fetch=original;container.remove();await window.happyDOM.close()}
})

test('gateway timeout displays its reason and retry instructions', async () => {
 const {window}=installDomEnvironment();const original=globalThis.fetch
 globalThis.fetch=async input=>String(input).endsWith('/login')
  ? Response.json({detail:{code:'gateway_timeout'}},{status:502})
  : Response.json({url:'https://gateway.example.com',enabled:true,authenticated:false,online:false,package_locked:false})
 const container=document.body.appendChild(document.createElement('div'));const root=createRoot(container)
 try {
  await act(async()=>root.render(<I18nProvider><GatewayPlatformSettings/></I18nProvider>))
  await act(async()=>container.querySelector('form')!.dispatchEvent(new window.Event('submit',{bubbles:true,cancelable:true})))
  assert.match(container.querySelector('[role=alert]')?.textContent ?? '', /超时.*网络.*重试/)
 } finally {await act(async()=>root.unmount());globalThis.fetch=original;container.remove();await window.happyDOM.close()}
})

test('failed trust reset shows the reason and does not proceed to login', async () => {
 const {window}=installDomEnvironment();const original=globalThis.fetch
 let logins=0
 globalThis.fetch=async input=>{
  const url=String(input)
  if(url.endsWith('/login')) { logins++;return Response.json({detail:{code:'gateway_key_changed',fingerprint:'old-key'}},{status:409}) }
  if(url.endsWith('/reset-trust'))return Response.json({detail:{code:'gateway_settings_changed'}},{status:409})
  return Response.json({url:'https://gateway.example.com',enabled:true,authenticated:false,online:false,package_locked:false})
 }
 const container=document.body.appendChild(document.createElement('div'));const root=createRoot(container)
 try {
  await act(async()=>root.render(<I18nProvider><GatewayPlatformSettings/></I18nProvider>))
  await act(async()=>container.querySelector('form')!.dispatchEvent(new window.Event('submit',{bubbles:true,cancelable:true})))
  await act(async()=>document.querySelector<HTMLButtonElement>('.confirm-dialog-confirm')!.click())
  assert.equal(logins,1)
  assert.match(document.querySelector('[role=dialog]')?.textContent ?? '', /配置已变化.*刷新设置/)
 } finally {await act(async()=>root.unmount());globalThis.fetch=original;container.remove();await window.happyDOM.close()}
})

test('gateway settings accept private-network HTTP origins but reject public HTTP', () => {
 assert.equal(validGatewayPlatformUrl('http://192.168.200.156:8700'), true)
 assert.equal(validGatewayPlatformUrl('http://10.0.0.8:8700'), true)
 assert.equal(validGatewayPlatformUrl('http://8.8.8.8:8700'), false)
 assert.equal(validGatewayPlatformUrl('http://gateway.example.com:8700'), false)
})

test('remote access keeps gateway and LAN project settings available together on the device', async () => {
 const { window } = installDomEnvironment()
 const original = globalThis.fetch
 const calls: string[] = []
 globalThis.fetch = async input => {
  const url=String(input); calls.push(url)
  if(url.includes('/gateway-platform/')) return Response.json({url:'http://localhost:8700', authenticated:false,online:false,package_locked:false})
  if(url.includes('/devices/list')) return Response.json({devices:[],connected_count:0})
  return Response.json({enabled:false,internal_base_url:'',external_base_url:'',host_id:'',access_password_set:false})
 }
 useManagedModeStore.setState({managed:false,loading:false})
 const container=document.body.appendChild(document.createElement('div')); const root=createRoot(container)
 try {
  await act(async()=>root.render(<I18nProvider><RemoteAccessSettings /></I18nProvider>))
  assert.equal(container.querySelector<HTMLInputElement>('input')?.value,'http://localhost:8700')
  const tabs=container.querySelectorAll<HTMLButtonElement>('.remote-access-tabs button')
  assert.equal(tabs.length,3)
  await act(async()=>tabs[2].click())
  assert.ok(calls.some(url=>url.includes('/remote-project/settings')))
  assert.ok(container.querySelector('.gateway-platform-settings') === null)
  await act(async()=>useManagedModeStore.setState({managed:true}))
  assert.equal(container.querySelectorAll('.remote-access-tabs button').length,3)
  assert.ok(container.querySelector('.gateway-platform-settings') === null)
 } finally {
  await act(async()=>root.unmount()); globalThis.fetch=original;useManagedModeStore.setState({managed:null,loading:false});container.remove();await window.happyDOM.close()
 }
})

test('platform settings preserve configured address after login failure and submit once', async () => {
 const { window } = installDomEnvironment()
 const original = globalThis.fetch
 const calls: { url: string; body?: string }[] = []
 let finish: (value: Response) => void = () => {}
 globalThis.fetch = async (input, init) => {
  const url = String(input); calls.push({ url, body: String(init?.body ?? '') })
  if (url.endsWith('/settings')) return Response.json({ url: 'http://localhost:8700', enabled: true, authenticated: false, online: false, pending_device: true, package_locked: false })
  return new Promise(resolve => { finish = resolve })
 }
 const container = document.body.appendChild(document.createElement('div')); const root = createRoot(container)
 try {
  await act(async () => root.render(<I18nProvider><GatewayPlatformSettings /></I18nProvider>))
  assert.match(container.textContent ?? '', /设备待管理员审批/)
  assert.equal(container.querySelector<HTMLInputElement>('input')?.value, 'http://localhost:8700')
  const form = container.querySelector('form')!
  await act(async () => { form.dispatchEvent(new window.Event('submit', { bubbles: true, cancelable: true })); form.dispatchEvent(new window.Event('submit', { bubbles: true, cancelable: true })) })
  assert.equal(calls.filter(c => c.url.endsWith('/login')).length, 1)
  assert.deepEqual(JSON.parse(calls.find(c => c.url.endsWith('/login'))!.body!), { url: 'http://localhost:8700' })
  await act(async () => finish(new Response(null, { status: 502 })))
  assert.match(container.textContent ?? '', /无法连接平台/)
  assert.equal(container.querySelector<HTMLInputElement>('input')?.value, 'http://localhost:8700')
  assert.equal(container.querySelector<HTMLButtonElement>('button[type=submit]')?.disabled, false)
 } finally {
  await act(async () => root.unmount()); globalThis.fetch = original; container.remove(); await window.happyDOM.close()
 }
})


test('returning from platform authentication refreshes desktop settings and unlocks retry', async () => {
 const { window } = installDomEnvironment()
 const original = globalThis.fetch
 let settingsCalls = 0
 globalThis.fetch = async (input, init) => {
  if (String(input).endsWith('/settings')) {
   if (init?.method !== 'PUT') settingsCalls++
   return Response.json({ url:'http://localhost:8700',enabled:true,authenticated:false,online:false,pending_device:settingsCalls>1,package_locked:false })
  }
  return Response.json({ authorization_url:'http://localhost:8700/desktop/login?state=test' })
 }
 const container = document.body.appendChild(document.createElement('div')); const root = createRoot(container)
 try {
  await act(async () => root.render(<I18nProvider><GatewayPlatformSettings /></I18nProvider>))
  await act(async () => container.querySelector('form')!.dispatchEvent(new window.Event('submit',{bubbles:true,cancelable:true})))
  assert.equal(container.querySelector<HTMLButtonElement>('button[type=submit]')?.disabled,true)
  await act(async () => window.dispatchEvent(new window.Event('focus')))
  assert.equal(settingsCalls,2)
  assert.match(container.textContent ?? '',/设备待管理员审批/)
  assert.equal(container.querySelector<HTMLButtonElement>('button[type=submit]')?.disabled,false)
 } finally { await act(async () => root.unmount());globalThis.fetch=original;container.remove();await window.happyDOM.close() }
})

test('saving an address keeps gateway mode disabled and never starts authentication', async () => {
 const { window } = installDomEnvironment(); const original = globalThis.fetch
 const calls: { url: string; method?: string; body?: string }[] = []
 globalThis.fetch = async (input, init) => {
  calls.push({ url: String(input), method: init?.method, body: init?.body as string })
  return Response.json({ url:'https://gateway.example.com',enabled:false,authenticated:false,online:false,pending_device:false,package_locked:false })
 }
 const container = document.body.appendChild(document.createElement('div')); const root = createRoot(container)
 try {
  await act(async () => root.render(<I18nProvider><GatewayPlatformSettings /></I18nProvider>))
  assert.equal(container.querySelector<HTMLInputElement>('input[type=checkbox]')?.checked, false)
  await act(async () => container.querySelector('form')!.dispatchEvent(new window.Event('submit', { bubbles:true, cancelable:true })))
  const saved = calls.find(call => call.method === 'PUT')!
  assert.deepEqual(JSON.parse(saved.body!), { url:'https://gateway.example.com', enabled:false })
  assert.equal(calls.some(call => call.url.endsWith('/login')), false)
  assert.match(container.textContent ?? '', /网关模式未开启/)
  assert.equal(container.querySelector<HTMLButtonElement>('button[type=submit]')?.disabled, false)
 } finally { await act(async () => root.unmount()); globalThis.fetch=original;container.remove();await window.happyDOM.close() }
})

test('only opting in to gateway mode saves enabled mode before authentication', async () => {
 const { window } = installDomEnvironment(); const original = globalThis.fetch
 const calls: string[] = []
 globalThis.fetch = async (input, init) => {
  calls.push(`${init?.method ?? 'GET'} ${input}`)
  if (String(input).endsWith('/login')) return new Response(null, {status:502})
  const enabled = init?.method === 'PUT' ? JSON.parse(init.body as string).enabled : false
  return Response.json({ url:'https://gateway.example.com',enabled,authenticated:false,online:false,pending_device:false,package_locked:false })
 }
 const container=document.body.appendChild(document.createElement('div'));const root=createRoot(container)
 try {
  await act(async()=>root.render(<I18nProvider><GatewayPlatformSettings /></I18nProvider>))
  await act(async()=>container.querySelector<HTMLInputElement>('input[type=checkbox]')!.click())
  await act(async()=>container.querySelector('form')!.dispatchEvent(new window.Event('submit',{bubbles:true,cancelable:true})))
  assert.deepEqual(calls, ['GET /api/gateway-platform/settings','PUT /api/gateway-platform/settings','POST /api/gateway-platform/login'])
  assert.equal(container.querySelector<HTMLInputElement>('input[type=checkbox]')?.checked,true)
 } finally {await act(async()=>root.unmount());globalThis.fetch=original;container.remove();await window.happyDOM.close()}
})

test('gateway settings show a readable error for an older daemon and allow retry',async()=>{
 const {window}=installDomEnvironment();const original=globalThis.fetch
 let old=true
 globalThis.fetch=async()=>old ? new Response('<!doctype html><html></html>',{headers:{'Content-Type':'text/html'}}) : Response.json({url:'http://localhost:8700',authenticated:false,online:false,pending_device:false,package_locked:false})
 const container=document.body.appendChild(document.createElement('div'));const root=createRoot(container)
 try {
  await act(async()=>root.render(<I18nProvider><GatewayPlatformSettings /></I18nProvider>))
  assert.match(container.querySelector('[role=alert]')?.textContent??'',/无法读取平台设置/)
  assert.doesNotMatch(container.textContent??'',/doctype|Unexpected token/)
  old=false
  await act(async()=>container.querySelector<HTMLButtonElement>('[role=alert] button')!.click())
  assert.equal(container.querySelector<HTMLInputElement>('input')?.value,'http://localhost:8700')
 } finally {await act(async()=>root.unmount());globalThis.fetch=original;container.remove();await window.happyDOM.close()}
})

for (const address of ['http://192.168.1.10:8765/', 'https://workstep.example.com/']) {
 test(`mobile gateway settings load and save without enabling authentication at ${address}`, async () => {
  const { window } = installDomEnvironment(); window.location.href = address
  const original = globalThis.fetch; const calls: string[] = []
  globalThis.fetch = async (input, init) => {
   calls.push(`${init?.method ?? 'GET'} ${input}`)
   if (init?.method === 'PUT') assert.deepEqual(JSON.parse(init.body as string), {url:'https://gateway.example.com',enabled:false})
   return Response.json({url:'https://gateway.example.com',enabled:false,authenticated:false,online:false,pending_device:false,package_locked:false})
  }
  const container = document.body.appendChild(document.createElement('div')); const root = createRoot(container)
  try {
   await act(async () => root.render(<I18nProvider><GatewayPlatformSettings /></I18nProvider>))
   assert.deepEqual(calls, ['GET /api/gateway-platform/settings'])
   assert.doesNotMatch(container.textContent ?? '', /无法读取平台设置|正在读取平台设置/)
   assert.equal(container.querySelector<HTMLInputElement>('input[type=url]')?.value, 'https://gateway.example.com')
   await act(async()=>container.querySelector('form')!.dispatchEvent(new window.Event('submit',{bubbles:true,cancelable:true})))
   assert.deepEqual(calls, ['GET /api/gateway-platform/settings','PUT /api/gateway-platform/settings'])
  } finally { await act(async () => root.unmount()); globalThis.fetch = original; container.remove(); await window.happyDOM.close() }
 })
}

test('permission errors remain visible and can be retried', async () => {
 const { window } = installDomEnvironment(); const original = globalThis.fetch
 globalThis.fetch = async () => Response.json({ detail: 'Gateway settings access denied' }, { status: 403 })
 const container = document.body.appendChild(document.createElement('div')); const root = createRoot(container)
 try {
  await act(async () => root.render(<I18nProvider><GatewayPlatformSettings /></I18nProvider>))
  assert.match(container.textContent ?? '', /无法读取平台设置/)
  assert.ok(container.querySelector('[role=alert] button'))
 } finally { await act(async () => root.unmount()); globalThis.fetch = original; container.remove(); await window.happyDOM.close() }
})


for (const address of ['http://192.168.200.156:8700/workspace/device-one/settings', 'https://d-device-one.gateway.example.com/settings']) {
 test(`gateway remote browser cannot edit or submit connection settings at ${address}`, async()=>{
  const {window}=installDomEnvironment();window.location.href=address
  const original=globalThis.fetch;const writes:string[]=[]
  globalThis.fetch=async(input,init)=>{
   if(init?.method && init.method!=='GET')writes.push(String(input))
   return Response.json({url:'http://192.168.200.156:8700',enabled:true,authenticated:true,online:true,package_locked:false})
  }
  const container=document.body.appendChild(document.createElement('div'));const root=createRoot(container)
  try {
   await act(async()=>root.render(<I18nProvider><GatewayPlatformSettings/></I18nProvider>))
   assert.equal(container.querySelector<HTMLInputElement>('input[type=url]')?.disabled,true)
   assert.equal(container.querySelector<HTMLInputElement>('input[type=checkbox]')?.disabled,true)
   assert.equal(container.querySelector<HTMLButtonElement>('button[type=submit]')?.disabled,true)
   assert.match(container.textContent ?? '',/请在设备本地/)
   await act(async()=>container.querySelector('form')!.dispatchEvent(new window.Event('submit',{bubbles:true,cancelable:true})))
   assert.deepEqual(writes,[])
   useManagedModeStore.setState({managed:false,loading:false})
   await act(async()=>root.render(<I18nProvider><RemoteAccessSettings/></I18nProvider>))
   const tabs=container.querySelectorAll<HTMLButtonElement>('.remote-access-tabs button')
   assert.equal(tabs.length,1)
   assert.equal(tabs[0].disabled,true)
   assert.ok(container.querySelector('.gateway-platform-form--readonly'))
  } finally {await act(async()=>root.unmount());globalThis.fetch=original;container.remove();await window.happyDOM.close()}
 })
}


test('empty gateway address can be saved only with gateway mode disabled', async () => {
 const {window}=installDomEnvironment(); const original=globalThis.fetch
 const writes: unknown[]=[]
 globalThis.fetch=async (_input,init)=>{
  if(init?.method === 'PUT') { const body=JSON.parse(init.body as string); writes.push(body); return Response.json({...body,authenticated:false,online:false,package_locked:false}) }
  return Response.json({url:'',enabled:true,authenticated:false,online:false,package_locked:false})
 }
 const container=document.body.appendChild(document.createElement('div')); const root=createRoot(container)
 try {
  await act(async()=>root.render(<I18nProvider><GatewayPlatformSettings/></I18nProvider>))
  const submit=container.querySelector<HTMLButtonElement>('button[type=submit]')!
  assert.equal(submit.disabled,true)
  await act(async()=>container.querySelector<HTMLInputElement>('input[type=checkbox]')!.click())
  assert.equal(submit.disabled,false)
  await act(async()=>container.querySelector('form')!.dispatchEvent(new window.Event('submit',{bubbles:true,cancelable:true})))
  assert.deepEqual(writes,[{url:'',enabled:false}])
 } finally {await act(async()=>root.unmount());globalThis.fetch=original;container.remove();await window.happyDOM.close()}
})
