import { useAuthText } from './authLanguage'
import { useState } from 'react'
import type { FormEvent } from 'react'

type Props = {
  busy?: boolean
  submitLabel?: string
  onSubmit: (username: string, password: string) => Promise<void>
}

export function GatewayLoginForm({ busy = false, submitLabel, onSubmit }: Props) {
  const t = useAuthText()
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!username.trim() || !password || busy) return
    await onSubmit(username.trim(), password)
    setPassword('')
  }

  return <form onSubmit={(event) => void submit(event)} className="gateway-auth-form">
    <label htmlFor="gateway-username">{t('用户名', 'Username')}</label>
    <input id="gateway-username" autoComplete="username" value={username}
      onChange={(event) => setUsername(event.target.value)} />
    <label htmlFor="gateway-password">{t('密码', 'Password')}</label>
    <input id="gateway-password" type="password" autoComplete="current-password" value={password}
      onChange={(event) => setPassword(event.target.value)} />
    <button type="submit" disabled={busy || !username.trim() || !password}>{submitLabel ?? t('登录', 'Sign in')}</button>
  </form>
}
