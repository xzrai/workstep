import { useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { engineApi, type EngineLoginState } from '../api/engine'
import { ApiError } from '../api/transport'
import { useI18n } from '../i18n'
import Button, { ButtonLink } from './Button'
import Input from './Input'
import Select from './Select'
import Spinner from './Spinner'
import './EngineLoginControl.css'

const pending = (state: EngineLoginState | null) => !!state && ['starting', 'waiting_code', 'waiting_browser', 'submitting'].includes(state.phase)

export default function EngineLoginControl({ engineId, providerId, quota = false, active, onAuthenticated, children, authenticatedContent }: {
  engineId: string
  providerId?: string
  quota?: boolean
  active: boolean
  onAuthenticated: () => void | Promise<void>
  children?: ReactNode
  authenticatedContent?: ReactNode
}) {
  const { t } = useI18n()
  const codeId = useId()
  const [state, setState] = useState<EngineLoginState | null>(null)
  const [selectedMethod, setSelectedMethod] = useState('')
  const [code, setCode] = useState('')
  const [ready, setReady] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<Error | null>(null)
  const [revision, setRevision] = useState(0)
  const generation = useRef(0)
  const mounted = useRef(true)
  const notified = useRef('')
  const observedLogin = useRef('')
  const changed = useRef(onAuthenticated)
  changed.current = onAuthenticated

  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false; generation.current++ }
  }, [])

  useEffect(() => {
    if (!active) setCode('')
  }, [active])

  const receive = (next: EngineLoginState | null) => {
    setState(next)
    if (next?.phase !== 'waiting_code') setCode('')
    if (pending(next)) observedLogin.current = next!.id
    if (next?.phase === 'succeeded' && observedLogin.current === next.id && notified.current !== next.id) {
      notified.current = next.id
      void Promise.resolve(changed.current()).catch(() => {})
    }
  }

  useEffect(() => {
    if (!active || busy) return
    const version = ++generation.current
    let disposed = false
    let timer: ReturnType<typeof setTimeout>
    const poll = async () => {
      try {
        const next = await (quota ? engineApi.quotaLoginStatus(engineId)
          : providerId ? engineApi.loginStatus(engineId, providerId) : engineApi.loginStatus(engineId))
        if (disposed || generation.current !== version) return
        receive(next)
        setReady(true)
        setError(null)
        if (pending(next)) timer = setTimeout(() => void poll(), 1000)
      } catch (cause) {
        if (!disposed && generation.current === version) setError(cause instanceof Error ? cause : new Error(t('engineLogin.readFailed')))
      }
    }
    void poll()
    return () => { disposed = true; clearTimeout(timer) }
  }, [active, busy, engineId, providerId, quota, revision])

  const run = async (action: 'start' | 'submit' | 'cancel') => {
    if (busy) return
    generation.current++
    setBusy(true)
    setError(null)
    const value = code.trim()
    setCode('')
    try {
      const next = action === 'start' ? await (quota ? engineApi.startQuotaLogin(engineId)
        : providerId ? engineApi.startLogin(engineId, providerId, selectedMethod || undefined)
          : engineApi.startLogin(engineId, undefined, selectedMethod || undefined))
        : action === 'cancel' ? await (quota ? engineApi.cancelQuotaLogin(engineId, state!.id)
          : engineApi.cancelLogin(engineId, state!.id, ...(providerId ? [providerId] : [])))
          : await engineApi.submitLoginCode(engineId, state!.id, value, ...(providerId ? [providerId] : []))
      if (!mounted.current) return
      if (action === 'start') observedLogin.current = next.id
      receive(next)
      setReady(true)
    } catch (cause) {
      if (mounted.current) setError(cause instanceof Error ? cause : new Error(t('engineLogin.failed')))
    } finally {
      if (mounted.current) { setBusy(false); setRevision(value => value + 1) }
    }
  }

  const running = pending(state)
  const authenticated = state?.authenticated ?? state?.phase === 'succeeded'
  const accountBrowserStep = Boolean(providerId) && state?.phase === 'waiting_browser'
  const cancelButton = <Button disabled={busy} loading={busy} onClick={() => void run('cancel')}>
    {t('engineLogin.cancel')}
  </Button>
  const browserLink = state?.authorization_url && <ButtonLink variant={accountBrowserStep ? 'primary' : 'ghost'}
    href={state.authorization_url} target="_blank" rel="noopener noreferrer">{t('engineLogin.openBrowser')}</ButtonLink>
  const spinning = state?.phase === 'starting' || state?.phase === 'submitting'
  const status = state?.phase === 'starting' ? t('engineLogin.starting')
    : state?.phase === 'waiting_code' ? t('engineLogin.waiting')
      : state?.phase === 'waiting_browser' ? t('engineLogin.waitingBrowser')
      : state?.phase === 'submitting' ? t('engineLogin.submitting') : ''
  const loginError = state?.error === 'login_timeout' ? 'engineLogin.timeout'
    : state?.error === 'quota_browser_unavailable' ? 'engineLogin.quotaBrowserUnavailable' : 'engineLogin.failed'
  const quotaRequiresLocalDevice = quota && error instanceof ApiError && error.status === 403
  return <section className="engine-login-control" aria-label={t(quota ? 'engineLogin.quotaStart' : 'engineLogin.title')}>
    {(!accountBrowserStep || children) && <div className="engine-login-row">
      {children && <div className="engine-login-provider">{children}</div>}
      <div className="engine-login-heading">
        {!quota && !running && ready && !error && state?.methods && state.methods.length > 0 && (
          <Select
            aria-label={t('engineLogin.methodLabel')}
            value={selectedMethod || state.methods[0].id}
            disabled={busy}
            onChange={event => setSelectedMethod(event.target.value)}
            className="engine-login-method-select"
          >
            {state.methods.map(method => (
              <option key={method.id} value={method.id} title={method.description || undefined}>{method.name}</option>
            ))}
          </Select>
        )}
        {!running && ready && !error && <Button disabled={busy} loading={busy} onClick={() => void run('start')}>
          {authenticated ? t('engineLogin.again') : t(quota ? 'engineLogin.quotaStart' : 'engineLogin.start')}
        </Button>}
        {running && !accountBrowserStep && cancelButton}
        {!quota && authenticated && state?.account_name && (
          <span className="engine-login-account">{state.account_name}</span>
        )}
      </div>
    </div>}
    {!ready && !error && <div role="status"><Spinner /> {t('engineLogin.loading')}</div>}
    {status && <div className="engine-login-status" role="status">{spinning && <Spinner />}{status}</div>}
    {state?.phase === 'waiting_browser' && <div className="engine-login-form">
      {state.verification_code && <div className="engine-login-device-code"><span>{t('engineLogin.deviceCode')}</span><code>{state.verification_code}</code></div>}
      {accountBrowserStep ? <div className="engine-login-browser-actions">
        {browserLink}
        {cancelButton}
      </div> : browserLink}
    </div>}
    {state?.phase === 'waiting_code' && <form className="engine-login-form" onSubmit={event => { event.preventDefault(); if (code.trim() && !busy) void run('submit') }}>
      {browserLink}
      <label htmlFor={codeId}>{t('engineLogin.code')}</label>
      <Input id={codeId} type="password" autoComplete="off" spellCheck={false}
        value={code} disabled={busy} maxLength={8192} placeholder={t('engineLogin.codePlaceholder')}
        onChange={event => setCode(event.target.value)} />
      <Button type="submit" variant="primary" disabled={!code.trim() || busy} loading={busy}>{t('engineLogin.submit')}</Button>
    </form>}
    {ready && authenticated && !running && !error && authenticatedContent}
    {state?.phase === 'failed' && <div role="alert">{t(loginError)}</div>}
    {error && <div className="engine-login-error" role="alert">
      {quotaRequiresLocalDevice ? t('engineLogin.quotaLocalRequired') : error.message}
      {!quotaRequiresLocalDevice && <> <Button disabled={busy} onClick={() => { setError(null); setRevision(value => value + 1) }}>{t('common.retry')}</Button></>}
    </div>}
  </section>
}
