import assert from 'node:assert/strict'
import { afterEach, test } from 'node:test'
import { JSDOM } from 'jsdom'
import { MemoryRouter } from 'react-router-dom'
import { AdminPlatformSettingsPage } from '../src/AdminPlatformSettingsPage'
import { AdminRegistrationPolicyDialog } from '../src/AdminRegistrationPolicyDialog'
import { AdminCompanyNameDialog } from '../src/AdminCompanyNameDialog'
import { AdminPlatformAddressDialog } from '../src/AdminPlatformAddressDialog'
import { DEFAULT_PUBLIC_STUN_URLS } from '../src/AdminWebRtcStunDialog'
import { AdminLoginPolicyDialog } from '../src/AdminLoginPolicyDialog'

const dom = new JSDOM('<!doctype html><html><body></body></html>', {
  url: 'https://gateway.test/admin/settings',
})
Object.assign(globalThis, { window: dom.window, document: dom.window.document,
  HTMLElement: dom.window.HTMLElement, MutationObserver: dom.window.MutationObserver,
  Event: dom.window.Event })
// These UI fixtures explicitly exercise Chinese error recovery.
Object.defineProperty(dom.window.navigator, 'language', { configurable: true, value: 'zh-CN' })
Object.defineProperty(globalThis, 'navigator', { configurable: true, value: dom.window.navigator })
const { cleanup, fireEvent, render, screen, waitFor, within } = await import('@testing-library/react')
const originalFetch = globalThis.fetch
afterEach(() => { cleanup(); globalThis.fetch = originalFetch })

test('login policy protects edits, verifies password, and preserves a rejected change for retry',async()=>{
 let writes=0;let saved=0
 globalThis.fetch=async(input,init)=>{
  if(String(input)==='/api/auth/step-up')return Response.json({})
  assert.equal(String(input),'/api/admin/login-policy')
  assert.deepEqual(JSON.parse(String(init?.body)),{password_login_enabled:false})
  writes++;return writes===1?new Response(null,{status:409}):Response.json({password_login_enabled:false})
 }
 render(<AdminLoginPolicyDialog enabled csrf="csrf" onClose={()=>{}} onSaved={()=>saved++}/>)
 fireEvent.click(screen.getByRole('checkbox',{name:'启用账号密码登录'}))
 fireEvent.click(screen.getByRole('button',{name:'取消'}))
 const discard=screen.getByRole('dialog',{name:'放弃登录方式修改'})
 fireEvent.click(within(discard).getByRole('button',{name:'取消'}))
 fireEvent.change(screen.getByLabelText('管理员密码'),{target:{value:'secret'}})
 fireEvent.click(screen.getByRole('button',{name:'保存登录方式'}))
 await screen.findByRole('alert')
 assert.equal((screen.getByRole('checkbox') as HTMLInputElement).checked,false)
 assert.equal(saved,0)
 fireEvent.click(screen.getByRole('button',{name:'保存登录方式'}))
 await waitFor(()=>assert.equal(saved,1));assert.equal(writes,2)
})

test('platform settings retries loading and updates registration after step-up', async () => {
  const calls: Array<{ url: string; method: string }> = []
  let reads = 0
  let mode = 'open'
  globalThis.fetch = async (input, init) => {
    const url = String(input)
    calls.push({ url, method: init?.method ?? 'GET' })
    if (url === '/api/admin/platform-settings') {
      if (reads++ === 0) return new Response(null, { status: 503 })
      if (reads > 2) await new Promise(resolve => setTimeout(resolve, 20))
      return Response.json({ gateway_id: 'gateway-test', public_origin: 'https://gateway.test',
        registration_mode: mode, session_seconds: null, protocol_version: 3,
        data_dir: '/srv/workstep', database: { backend: 'postgresql', location: 'db.internal/app',
          healthy: true, migration_version: '0028_group_project_capabilities' } })
    }
    if (url === '/api/auth/session') return Response.json({ csrf_token: 'csrf' })
    if (url === '/api/auth/step-up') return Response.json({ expires_in_seconds: 300 })
    if (url === '/api/admin/registration-policy') {
      mode = JSON.parse(String(init?.body)).mode
      return Response.json({ mode })
    }
    throw new Error(`Unexpected fetch: ${url}`)
  }
  render(<MemoryRouter><AdminPlatformSettingsPage /></MemoryRouter>)
  await screen.findByText(/平台设置加载失败/)
  fireEvent.click(screen.getByRole('button', { name: '重试' }))
  await screen.findByText('gateway-test')
  await screen.findByText('不过期（退出或撤销后失效）')
  assert.equal(screen.getAllByRole('tabpanel').length, 1)
  assert.ok(screen.queryByRole('button', { name: '修改注册策略' }) === null)
  fireEvent.click(screen.getByRole('tab', { name: '客户端与数据' }))
  assert.match(document.body.textContent ?? '', /db.internal\/app/)
  fireEvent.click(screen.getByRole('tab', { name: '注册与身份' }))
  fireEvent.click(screen.getByRole('button', { name: '修改注册策略' }))
  fireEvent.change(screen.getByLabelText('注册策略'), { target: { value: 'open_with_approval' } })
  fireEvent.change(screen.getByLabelText('管理员密码'), { target: { value: 'secret-password' } })
  fireEvent.click(screen.getByRole('button', { name: '保存策略' }))
  await screen.findByText(/当前策略：开放注册，管理员审核/)
  assert.equal(screen.getByRole('tab', { name: '注册与身份' }).getAttribute('aria-selected'), 'true')
  assert.ok(screen.queryByRole('dialog') === null)
  assert.ok(calls.some(call => call.url === '/api/auth/step-up' && call.method === 'POST'))
  assert.ok(calls.some(call => call.url === '/api/admin/registration-policy' && call.method === 'PUT'))
})

test('registration dialog protects an edited policy and retains failed submission', async () => {
  let closed = false
  let saved = false
  globalThis.fetch = async input => {
    if (String(input) === '/api/auth/step-up') return new Response(null, { status: 403 })
    throw new Error(`Unexpected fetch: ${input}`)
  }
  render(<AdminRegistrationPolicyDialog mode="open" csrf="csrf"
    onClose={() => { closed = true }} onSaved={() => { saved = true }} />)
  fireEvent.change(screen.getByLabelText('注册策略'), { target: { value: 'closed' } })
  fireEvent.click(screen.getByRole('button', { name: '取消' }))
  assert.equal(closed, false)
  assert.ok(screen.getByRole('dialog', { name: '放弃修改' }))
  fireEvent.click(screen.getByRole('dialog', { name: '放弃修改' }).querySelector('button')!)
  assert.equal(closed, false)
  fireEvent.change(screen.getByLabelText('管理员密码'), { target: { value: 'wrong' } })
  fireEvent.click(screen.getByRole('button', { name: '保存策略' }))
  await screen.findByText('密码验证失败。')
  assert.equal(saved, false)
  assert.equal(closed, false)
})


test('platform address copies the configured URL and explains deployment configuration', async () => {
  let copied = ''
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: async (value: string) => { copied = value } } })
  globalThis.fetch = async input => String(input) === '/api/admin/platform-settings'
    ? Response.json({ gateway_id: 'test', public_origin: 'http://localhost:8700', registration_mode: 'open', session_seconds: 86400, protocol_version: 3, data_dir: '/data', database: { backend: 'sqlite', location: '/data/db', healthy: true, migration_version: null } })
    : Response.json({ csrf_token: 'csrf', sources: [] })
  render(<MemoryRouter><AdminPlatformSettingsPage /></MemoryRouter>)
  fireEvent.click(await screen.findByRole('button', { name: '复制地址' }))
  await screen.findByText('地址已复制')
  assert.equal(copied, 'http://localhost:8700')
  assert.ok(screen.getByRole('button', { name: '修改平台地址' }))
  fireEvent.click(screen.getByRole('button', { name: '修改公司显示名称' }))
  assert.ok(screen.getByRole('dialog', { name: '修改公司显示名称' }))
  assert.equal((screen.getByLabelText('公司显示名称') as HTMLInputElement).value, '')
  fireEvent.click(screen.getByRole('button', { name: '取消' }))
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: async () => { throw new Error('denied') } } })
  fireEvent.click(screen.getByRole('button', { name: '复制地址' }))
  await screen.findByText('复制失败，请选中地址手动复制。')
})


test('administrator saves a domain with step-up and retains failed edits', async () => {
  let origin = 'http://localhost:8700'; let writes = 0
  globalThis.fetch = async (input, init) => {
    const url = String(input)
    if (url === '/api/admin/platform-settings') return Response.json({ gateway_id: 'test', public_origin: origin, registration_mode: 'open', session_seconds: 86400, protocol_version: 3, data_dir: '/data', database: { backend: 'sqlite', location: 'db', healthy: true, migration_version: null } })
    if (url === '/api/auth/session') return Response.json({ csrf_token: 'csrf' })
    if (url === '/api/auth/step-up') return Response.json({})
    if (url === '/api/admin/platform-address') {
      assert.equal(init?.method, 'PUT')
      assert.equal(new Headers(init?.headers).get('X-CSRF-Token'), 'csrf')
      writes++
      if (writes === 1) return new Response(null, { status: 503 })
      origin = JSON.parse(String(init?.body)).public_origin
      return Response.json({ public_origin: origin })
    }
    return Response.json({ sources: [] })
  }
  let saved = false
  render(<AdminPlatformAddressDialog address={origin} csrf="csrf" onClose={()=>{}} onSaved={()=>{saved=true}}/>)
  fireEvent.change(screen.getByLabelText('平台地址'), { target: { value: 'https://workstep.example.com/' } })
  fireEvent.change(screen.getByLabelText('管理员密码'), { target: { value: 'password' } })
  fireEvent.click(screen.getByRole('button', { name: '保存平台地址' }))
  await screen.findByRole('alert')
  assert.equal((screen.getByLabelText('平台地址') as HTMLInputElement).value, 'https://workstep.example.com/')
  fireEvent.click(screen.getByRole('button', { name: '保存平台地址' }))
  await waitFor(()=>assert.equal(saved, true))
  assert.equal(origin, 'https://workstep.example.com')
  assert.equal(writes, 2)
})

 test('organization settings load on first visit and tab switching does not repeat requests', async () => {
 let sources = 0
 globalThis.fetch = async input => {
  const url = String(input)
  if (url === '/api/admin/platform-settings') return Response.json({ gateway_id: 'test', public_origin: null, registration_mode: 'closed', session_seconds: null, protocol_version: 3, data_dir: '/data', database: { backend: 'sqlite', location: 'db', healthy: true, migration_version: null } })
  if (url.startsWith('/api/admin/identity-sources')) { sources++; return Response.json({ sources: [], total: 0 }) }
  return Response.json({ csrf_token: 'csrf', notices: [] })
 }
 render(<MemoryRouter><AdminPlatformSettingsPage /></MemoryRouter>)
 await screen.findByText('test')
 assert.equal(sources, 0)
 fireEvent.click(screen.getByRole('tab', { name: '组织同步与第三方登录' }))
 await screen.findByText('尚未配置企业应用。')
 assert.equal(sources, 1)
 fireEvent.click(screen.getByRole('tab', { name: '平台信息' }))
 assert.ok(screen.queryByRole('button', { name: '添加钉钉应用' }) === null)
 fireEvent.click(screen.getByRole('tab', { name: '组织同步与第三方登录' }))
 assert.ok(screen.getByRole('button', { name: '添加钉钉应用' }))
 assert.equal(sources, 1)
 })


test('company name editing protects changes, preserves failure and supports clearing', async () => {
 let writes = 0; let saved = 0
 globalThis.fetch = async (input, init) => {
  if (String(input) === '/api/auth/step-up') return Response.json({})
  assert.equal(String(input), '/api/admin/company-display-name')
  assert.equal(init?.method, 'PUT')
  assert.equal(new Headers(init?.headers).get('X-CSRF-Token'), 'csrf')
  assert.deepEqual(JSON.parse(String(init?.body)), { company_display_name: '' })
  return ++writes === 1 ? new Response(null, { status: 503 }) : Response.json({})
 }
 render(<AdminCompanyNameDialog name="示例公司" csrf="csrf" onClose={()=>{}} onSaved={()=>saved++}/>)
 fireEvent.change(screen.getByLabelText('公司显示名称'), {target:{value:''}})
 fireEvent.click(screen.getByRole('button', {name:'取消'}))
 const discard = screen.getByRole('dialog', {name:'放弃公司名称修改'})
 fireEvent.click(within(discard).getByRole('button', {name:'取消'}))
 assert.ok(screen.queryByLabelText('管理员密码') === null)
 fireEvent.click(screen.getByRole('button', {name:'保存公司名称'}))
 await screen.findByRole('alert')
 assert.equal((screen.getByLabelText('公司显示名称') as HTMLInputElement).value, '')
 assert.equal(saved, 0)
 fireEvent.click(screen.getByRole('button', {name:'保存公司名称'}))
 await waitFor(()=>assert.equal(saved, 1))
})


test('administrator can save additional origins without changing default address', async () => {
  let saved = false
  globalThis.fetch = async (input, init) => {
    if (String(input) === '/api/admin/platform-address') {
      assert.deepEqual(JSON.parse(String(init?.body)), {public_origin: 'https://gateway.test', allowed_origins: ['https://a.test', 'https://b.test']})
    }
    return Response.json({})
  }
  render(<AdminPlatformAddressDialog address="https://gateway.test" csrf="csrf" onClose={()=>{}} onSaved={()=>{saved=true}} />)
  fireEvent.change(screen.getByLabelText('其他入口地址（每行一个）'), {target: {value: 'https://a.test/\nhttps://b.test'}})
  fireEvent.change(screen.getByLabelText('管理员密码'), {target: {value: 'password'}})
  fireEvent.click(screen.getByRole('button', {name: '保存平台地址'}))
  await waitFor(()=>assert.equal(saved, true))
})

test('administrator configures multiple public STUN servers, retries failure, and resets to defaults or built-in', async () => {
  let configuredStun: string[] = [...DEFAULT_PUBLIC_STUN_URLS]
  let writes = 0
  globalThis.fetch = async (input, init) => {
    const url = String(input)
    if (url === '/api/admin/platform-settings') {
      return Response.json({
        gateway_id: 'test',
        public_origin: 'https://gateway.test',
        stun_urls: configuredStun,
        registration_mode: 'open',
        session_seconds: 86400,
        protocol_version: 3,
        data_dir: '/data',
        database: { backend: 'sqlite', location: 'db', healthy: true, migration_version: null },
      })
    }
    if (url === '/api/auth/session') return Response.json({ csrf_token: 'csrf' })
    if (url === '/api/auth/step-up') return Response.json({})
    if (url === '/api/admin/webrtc-stun') {
      assert.equal(init?.method, 'PUT')
      assert.equal(new Headers(init?.headers).get('X-CSRF-Token'), 'csrf')
      writes++
      if (writes === 1) return new Response(null, { status: 503 })
      const body = JSON.parse(String(init?.body)) as { stun_urls: string[] }
      configuredStun = body.stun_urls
      return Response.json({ stun_urls: configuredStun })
    }
    return Response.json({ sources: [] })
  }

  render(<MemoryRouter><AdminPlatformSettingsPage /></MemoryRouter>)
  await screen.findByText('stun:stun.miwifi.com:3478')
  await screen.findByText('stun:stun.l.google.com:19302')
  fireEvent.click(screen.getByRole('button', { name: '修改 STUN 服务器' }))
  assert.ok(screen.getByRole('dialog', { name: '修改 STUN 服务器' }))

  const textarea = screen.getByLabelText('STUN 服务器') as HTMLTextAreaElement
  fireEvent.change(textarea, { target: { value: 'turn:bad.example:3478' } })
  assert.equal((screen.getByRole('button', { name: '保存 STUN 服务器' }) as HTMLButtonElement).disabled, true)

  fireEvent.change(textarea, {
    target: { value: 'stun.miwifi.com:3478\nstun:stun.cloudflare.com\nstun:stun.miwifi.com:3478' },
  })
  fireEvent.click(screen.getByRole('button', { name: '取消' }))
  const discard = screen.getByRole('dialog', { name: '放弃 STUN 服务器修改' })
  fireEvent.click(within(discard).getByRole('button', { name: '取消' }))

  fireEvent.change(screen.getByLabelText('管理员密码'), { target: { value: 'password' } })
  fireEvent.click(screen.getByRole('button', { name: '保存 STUN 服务器' }))
  await screen.findByRole('alert')
  assert.equal(textarea.value.includes('stun.miwifi.com:3478'), true)

  fireEvent.click(screen.getByRole('button', { name: '保存 STUN 服务器' }))
  await screen.findByText('stun:stun.miwifi.com:3478')
  await screen.findByText('stun:stun.cloudflare.com:3478')
  assert.deepEqual(configuredStun, ['stun:stun.miwifi.com:3478', 'stun:stun.cloudflare.com:3478'])

  fireEvent.click(screen.getByRole('button', { name: '修改 STUN 服务器' }))
  const dialogTextarea = screen.getByLabelText('STUN 服务器') as HTMLTextAreaElement
  fireEvent.click(screen.getByRole('button', { name: '恢复默认推荐' }))
  assert.equal(dialogTextarea.value, DEFAULT_PUBLIC_STUN_URLS.join('\n'))
  fireEvent.click(screen.getByRole('button', { name: '清空（仅内置）' }))
  assert.equal(dialogTextarea.value, '')
  fireEvent.change(screen.getByLabelText('管理员密码'), { target: { value: 'password' } })
  fireEvent.click(screen.getByRole('button', { name: '保存 STUN 服务器' }))
  await screen.findByText('仅网关内置 STUN')
  assert.deepEqual(configuredStun, [])
})
