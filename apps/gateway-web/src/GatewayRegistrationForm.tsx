import { useAuthText } from './authLanguage'
import { localizeGatewayError } from './gatewayErrorText'
import { passwordRequirements } from './portalAccount'
import { useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { validPortalAccount } from './portalAccount'
import type { RegistrationMode } from './portalAccount'

type Props = {
  mode: RegistrationMode
  onRegistered: (pending: boolean) => void
  onClosed: () => void
  onBack: () => void
}

export function GatewayRegistrationForm({ mode, onRegistered, onClosed, onBack }: Props) {
  const t = useAuthText()
  const [account, setAccount] = useState({ username: '', display_name: '', password: '' })
  const [confirmation, setConfirmation] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [closed, setClosed] = useState(false)
  const submitting = useRef(false)
  const valid = validPortalAccount(account.username, account.display_name, account.password)
    && confirmation === account.password

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!valid || closed || mode === 'closed' || submitting.current) return
    submitting.current = true
    setBusy(true); setError('')
    try {
      const response = await fetch('/api/auth/register', {
        method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(account),
      })
      if (response.status === 201 || response.status === 202) {
        onRegistered(response.status === 202)
        return
      }
      if (response.status === 403) {
        setClosed(true); onClosed()
        setError('Registration is disabled. Please contact the administrator to create an account.')
      } else if (response.status === 409) {
        setError('Username is already in use. Please change the username and try again.')
      } else if (response.status === 429) {
        setError('Too many attempts, please try again later.')
      } else if (response.status === 422) {
        setError('The entered content does not meet the requirements. Please check the username, display name, and password.')
      } else {
        setError('Registration service is temporarily unavailable, please try again later.')
      }
    } catch {
      setError('Network connection failed. Please check the connection and try again.')
    } finally {
      submitting.current = false
      setBusy(false)
    }
  }

  return <form className="gateway-auth-form" onSubmit={event => void submit(event)} aria-busy={busy}>
    <label htmlFor="portal-username">{t('用户名', 'Username')}</label>
    <input id="portal-username" autoComplete="username" required maxLength={64} disabled={busy}
      aria-describedby="portal-username-hint" value={account.username}
      onChange={event => setAccount({ ...account, username: event.target.value })} />
    <p className="gateway-auth-hint" id="portal-username-hint">{t('3–64 位，以小写字母开头，可含数字、下划线和连字符。', 'Use 3–64 characters. Start with a lowercase letter. Digits, underscores and hyphens are allowed.')}</p>
    <label htmlFor="portal-display-name">{t('显示名称', 'Display name')}</label>
    <input id="portal-display-name" required maxLength={256} disabled={busy} value={account.display_name}
      onChange={event => setAccount({ ...account, display_name: event.target.value })} />
    <label htmlFor="portal-password">{t('密码（至少 8 位）', 'Password (at least 8 characters)')}</label>
    <input id="portal-password" type="password" autoComplete="new-password" required minLength={8}
      maxLength={128} disabled={busy} value={account.password}
      onChange={event => setAccount({ ...account, password: event.target.value })} />
    <p>{t(passwordRequirements, 'Use 8–128 characters with at least three of uppercase letters, lowercase letters, numbers and symbols. Avoid common passwords and your username.')}</p>
    <label htmlFor="portal-password-confirmation">{t('确认密码', 'Confirm password')}</label>
    <input id="portal-password-confirmation" type="password" autoComplete="new-password" required
      maxLength={128} disabled={busy} value={confirmation}
      aria-invalid={!!confirmation && confirmation !== account.password}
      aria-describedby={confirmation && confirmation !== account.password ? 'portal-confirmation-hint' : undefined}
      onChange={event => setConfirmation(event.target.value)} />
    {confirmation && confirmation !== account.password && <p className="gateway-auth-hint gateway-auth-error"
      id="portal-confirmation-hint">{t('两次输入的密码不一致。', 'Passwords do not match.')}</p>}
    {mode === 'open_with_approval' && <p>{t('提交后需等待管理员审核。', 'Your account requires administrator approval.')}</p>}
    {error && <p className="gateway-auth-error" role="alert">{localizeGatewayError(error)}</p>}
    <button type="submit" disabled={busy || !valid || closed || mode === 'closed'}>
      {busy && <span className="gateway-spinner" aria-hidden="true" />}{busy ? t('正在提交…','Submitting…') : t('注册','Register')}
    </button>
    <button className="gateway-auth-text-button" type="button" disabled={busy} onClick={onBack}>{t('返回登录', 'Back to sign in')}</button>
  </form>
}
