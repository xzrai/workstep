import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { engineApi, type EngineLoginState } from '../src/api/engine'
import { ApiError } from '../src/api/transport'
import { I18nProvider, useLocaleStore } from '../src/i18n'
import EngineLoginControl from '../src/components/EngineLoginControl'

test('restricted quota login explains where to sign in and leaves native login available', async () => {
  const { window } = installDomEnvironment()
  useLocaleStore.getState().setLocale('zh-CN')
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const original = { quotaLoginStatus: engineApi.quotaLoginStatus, loginStatus: engineApi.loginStatus }
  engineApi.quotaLoginStatus = async () => { throw new ApiError('Host workspace access required', 403) }
  engineApi.loginStatus = async () => null
  try {
    await act(async () => root.render(<I18nProvider>
      <EngineLoginControl engineId="codebuddy" active onAuthenticated={() => {}} />
      <EngineLoginControl engineId="codebuddy" quota active onAuthenticated={() => {}} />
    </I18nProvider>))
    assert.equal(container.querySelector('[role="alert"]')?.textContent?.trim(), '请在安装引擎的电脑上打开 WorkStep 登录积分账号')
    assert.deepEqual([...container.querySelectorAll('button')].map(button => button.textContent), ['登录'])
  } finally {
    Object.assign(engineApi, original)
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})

test('quota login offers re-login once the account is authenticated', async () => {
  const { window } = installDomEnvironment()
  useLocaleStore.getState().setLocale('zh-CN')
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const original = engineApi.quotaLoginStatus
  engineApi.quotaLoginStatus = async () => ({
    id: 'credits', phase: 'idle', authenticated: true, authorization_url: null, error: null,
  })
  try {
    await act(async () => root.render(<I18nProvider>
      <EngineLoginControl engineId="codebuddy" quota active onAuthenticated={() => {}} />
    </I18nProvider>))
    assert.equal(container.querySelector('button')?.textContent, '重新登录')
  } finally {
    engineApi.quotaLoginStatus = original
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})

test('separate quota sign-in uses the quota session from settings', async () => {
  const { window } = installDomEnvironment()
  useLocaleStore.getState().setLocale('zh-CN')
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const original = {quotaLoginStatus: engineApi.quotaLoginStatus, startQuotaLogin: engineApi.startQuotaLogin,
    cancelQuotaLogin: engineApi.cancelQuotaLogin}
  let state: EngineLoginState | null = null
  const calls: string[][] = []
  engineApi.quotaLoginStatus = async () => state
  engineApi.startQuotaLogin = async engine => {
    calls.push(['start', engine])
    return state = {id:'credits', phase:'waiting_browser', authorization_url:'https://copilot.tencent.com/login?state=test', error:null}
  }
  engineApi.cancelQuotaLogin = async (engine, id) => {
    calls.push(['cancel', engine, id])
    return state = {id, phase:'cancelled', authorization_url:null, error:null}
  }
  try {
    await act(async () => root.render(<I18nProvider><EngineLoginControl engineId="codebuddy" quota active onAuthenticated={() => {}} /></I18nProvider>))
    assert.equal(container.querySelector('button')?.textContent, '登录积分账号')
    await act(async () => container.querySelector<HTMLButtonElement>('button')!.click())
    assert.match(container.textContent || '', /等待网页授权/)
    assert.equal(container.querySelector('a')?.getAttribute('href'), 'https://copilot.tencent.com/login?state=test')
    assert.equal(container.querySelector('input') === null, true)
    await act(async () => container.querySelector<HTMLButtonElement>('button')!.click())
    assert.deepEqual(calls, [['start', 'codebuddy'], ['cancel', 'codebuddy', 'credits']])
    assert.equal(container.querySelector('button')?.textContent, '登录积分账号')
  } finally {
    Object.assign(engineApi, original)
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('native login lists selectable methods, passes the chosen one and shows the account', async () => {
  const { window } = installDomEnvironment()
  useLocaleStore.getState().setLocale('zh-CN')
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const original = { loginStatus: engineApi.loginStatus, startLogin: engineApi.startLogin }
  const calls: (string | undefined)[][] = []
  let state: EngineLoginState = {
    id: 'native', phase: 'idle', authenticated: false, authorization_url: null, error: null,
    methods: [
      { id: 'external', name: 'Google / GitHub' },
      { id: 'internal', name: '微信' },
    ],
  }
  engineApi.loginStatus = async () => state
  engineApi.startLogin = async (engine, provider, methodId) => {
    calls.push([engine, provider, methodId])
    return state = { ...state, phase: 'succeeded', authenticated: true, account_name: 'tester' }
  }
  try {
    await act(async () => root.render(<I18nProvider><EngineLoginControl engineId="codebuddy" active onAuthenticated={() => {}} /></I18nProvider>))
    const select = container.querySelector<HTMLSelectElement>('select')!
    assert.deepEqual([...select.options].map(option => option.textContent), ['Google / GitHub', '微信'])
    await act(async () => {
      select.value = 'internal'
      select.dispatchEvent(new window.Event('change', { bubbles: true }))
    })
    const loginButton = [...container.querySelectorAll<HTMLButtonElement>('button')].find(button => button.textContent === '登录')!
    await act(async () => loginButton.click())
    assert.deepEqual(calls, [['codebuddy', undefined, 'internal']])
    assert.equal(container.querySelector('.engine-login-account')?.textContent, 'tester')
    assert.equal([...container.querySelectorAll<HTMLButtonElement>('button')].some(button => button.textContent === '重新登录'), true)
  } finally {
    Object.assign(engineApi, original)
    await act(async () => root.unmount())
    container.remove()
    await window.happyDOM.close()
  }
})

for (const engineId of ['codex', 'codex_sdk']) test(`${engineId} labels native authentication as login or re-login`, async () => {
  const { window } = installDomEnvironment()
  useLocaleStore.getState().setLocale('zh-CN')
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const original = engineApi.loginStatus
  let authenticated = true
  let changes = 0
  engineApi.loginStatus = async () => ({ id: 'previous-login', phase: 'succeeded', authenticated, login_method: 'device_code', authorization_url: null, error: null })
  const render = (active: boolean) => root.render(<I18nProvider><EngineLoginControl engineId={engineId} active={active} onAuthenticated={() => { changes++ }} /></I18nProvider>)
  try {
    await act(async () => render(true))
    assert.equal(container.querySelector('button')?.textContent, '重新登录')
    assert.equal(changes, 0, 'reading a completed login must not refresh the settings form')
    authenticated = false
    await act(async () => render(false))
    await act(async () => render(true))
    assert.equal(container.querySelectorAll('button').length, 1)
    assert.equal(container.querySelector('button')?.textContent, '登录')
  } finally {
    engineApi.loginStatus = original
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('device login shows the code for the authorization website and observes completion without a pasted key', async () => {
  const { window } = installDomEnvironment()
  useLocaleStore.getState().setLocale('zh-CN')
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const original = { loginStatus: engineApi.loginStatus, startLogin: engineApi.startLogin }
  let changed = 0
  let current: EngineLoginState | null = null
  engineApi.loginStatus = async () => current
  engineApi.startLogin = async () => current = {
    id: 'device', phase: 'waiting_browser', authorization_url: 'https://auth.openai.com/codex/device',
    verification_code: 'ABCD-1234', error: null,
  }
  try {
    await act(async () => root.render(<I18nProvider><EngineLoginControl engineId="codex_sdk" active onAuthenticated={() => { changed++ }} /></I18nProvider>))
    await act(async () => container.querySelector<HTMLButtonElement>('button')!.click())
    assert.match(container.textContent || '', /在授权网页输入验证码：/)
    assert.equal(container.querySelector('code')?.textContent, 'ABCD-1234')
    assert.equal(container.querySelector('input') === null, true)
    assert.equal(container.querySelector<HTMLAnchorElement>('a')?.href, 'https://auth.openai.com/codex/device')
    current = { id: 'device', phase: 'succeeded', authorization_url: null, verification_code: null, error: null }
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 1100)) })
    assert.equal(changed, 1)
    assert.equal(container.querySelector('code') === null, true)
    assert.equal(container.querySelector('.engine-login-status') === null, true)
    assert.match(container.querySelector('button')?.textContent || '', /重新登录/)
  } finally {
    Object.assign(engineApi, original)
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('native login opens a browser link, submits a transient code and reports actual completion', async () => {
  const { window } = installDomEnvironment()
  useLocaleStore.getState().setLocale('zh-CN')
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const original = { loginStatus: engineApi.loginStatus, startLogin: engineApi.startLogin,
    submitLoginCode: engineApi.submitLoginCode, cancelLogin: engineApi.cancelLogin }
  let state: EngineLoginState | null = null
  const calls: unknown[] = []
  let changed = 0
  engineApi.loginStatus = async () => state
  engineApi.startLogin = async engine => {
    calls.push(['start', engine])
    return state = { id: 'native', phase: 'waiting_code', authorization_url: 'https://accounts.google.com/o/oauth2/auth?state=fixture', error: null }
  }
  engineApi.submitLoginCode = async (engine, id, code) => {
    calls.push(['code', engine, id, code])
    return state = { id, phase: 'succeeded', authorization_url: null, error: null }
  }
  try {
    await act(async () => root.render(<I18nProvider><EngineLoginControl engineId="native-test" active onAuthenticated={() => { changed++ }} /></I18nProvider>))
    assert.deepEqual(calls, [], 'opening settings never starts a login')
    await act(async () => container.querySelector<HTMLButtonElement>('button')!.click())
    const link = container.querySelector<HTMLAnchorElement>('a')!
    assert.equal(link.target, '_blank')
    assert.match(link.href, /^https:\/\/accounts.google.com\//)
    const input = container.querySelector<HTMLInputElement>('input')!
    assert.equal(input.type, 'password')
    assert.equal(input.autocomplete, 'off')
    const submit = container.querySelector<HTMLButtonElement>('button[type="submit"]')!
    assert.equal(submit.disabled, true)
    await act(async () => {
      Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')!.set!.call(input, 'test-code')
      input.dispatchEvent(new window.Event('input', { bubbles: true }))
    })
    await act(async () => submit.click())
    assert.deepEqual(calls, [['start', 'native-test'], ['code', 'native-test', 'native', 'test-code']])
    assert.equal(container.querySelector('.engine-login-status') === null, true)
    assert.equal(changed, 1)
    assert.equal(container.querySelector('input') === null, true)
    assert.equal(container.textContent?.includes('test-code'), false)
    assert.equal(Object.values(window.localStorage).some(value => String(value).includes('test-code')), false)
  } finally {
    Object.assign(engineApi, original)
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})

test('recovering an in-progress login can cancel it and handles network errors without restarting', async () => {
  const { window } = installDomEnvironment()
  useLocaleStore.getState().setLocale('zh-CN')
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  const original = { loginStatus: engineApi.loginStatus, cancelLogin: engineApi.cancelLogin }
  let fail = true, cancelled = 0
  let recovered: EngineLoginState = { id:'pending', phase:'waiting_code', authorization_url:'https://accounts.google.com/o/oauth2/auth', error:null }
  engineApi.loginStatus = async () => {
    if (fail) throw new Error('offline')
    return recovered
  }
  engineApi.cancelLogin = async (_engine, id) => {
    assert.equal(id, 'pending')
    cancelled++
    return recovered = { id, phase:'cancelled', authorization_url:null, error:null }
  }
  try {
    await act(async () => root.render(<I18nProvider><EngineLoginControl engineId="test" active onAuthenticated={() => {}} /></I18nProvider>))
    assert.match(document.body.textContent || '', /offline/)
    assert.equal([...document.querySelectorAll('button')].some(b => b.textContent === '登录'), false)
    fail = false
    await act(async () => [...document.querySelectorAll<HTMLButtonElement>('button')].find(b => b.textContent === '重试')!.click())
    assert.equal(document.querySelectorAll('input').length, 1)
    await act(async () => [...document.querySelectorAll<HTMLButtonElement>('button')].find(b => b.textContent === '取消登录')!.click())
    assert.equal(cancelled, 1)
    assert.equal(document.querySelector('.engine-login-status') === null, true)
  } finally {
    Object.assign(engineApi, original)
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})
