import { EnterpriseLoginIcon } from './EnterpriseLoginIcon'
import { useEffect, useState } from 'react'
import { enterpriseProviderName } from './enterpriseProviders'
import type { EnterpriseSource } from './EnterpriseLoginChoices'

export function AccountSocialLogins({csrf}: {csrf: string}) {
 const [sources, setSources] = useState<EnterpriseSource[]>([])
 const [bindingId, setBindingId] = useState<string | null>(null)
 const [error, setError] = useState('')
 useEffect(() => {
  const controller = new AbortController()
  void fetch('/api/auth/identity-sources', {signal: controller.signal}).then(async response => {
   if (!response.ok) return
   const result = await response.json()
   if (!controller.signal.aborted) setSources(result.sources ?? [])
  }).catch(() => {})
  return () => controller.abort()
 }, [])
 async function bind(id: string) {
  setBindingId(id); setError('')
  try {
   const response = await fetch(`/api/auth/external/${encodeURIComponent(id)}/bind/start?return_to_account=true`, {
    method: 'POST', headers: {'X-CSRF-Token': csrf},
   })
   if (!response.ok) throw Error()
   const {authorization_url: url} = await response.json()
   if (typeof url !== 'string' || !url.startsWith('https://')) throw Error()
   window.location.assign(url)
  } catch { setError('无法开始账号绑定，请重试。'); setBindingId(null) }
 }
 if (!sources.length) return null
 return <section className="gateway-center-panel gateway-account-bindings">
  <h3>登录账号绑定</h3>
  <ul>{sources.map(source => {
   const name = enterpriseProviderName(source.provider)
   return <li key={source.id}>
    <span className="gateway-binding-icon"><EnterpriseLoginIcon provider={source.provider}/></span>
    <span className="gateway-binding-name">{name}</span>
    <button type="button" aria-label={`绑定 ${name}`} disabled={bindingId !== null} onClick={() => void bind(source.id)}>
     {bindingId === source.id && <span className="gateway-spinner" aria-hidden="true"/>}绑定
    </button>
   </li>
  })}</ul>
  {(error || new URLSearchParams(window.location.search).has('scan_error')) && <p role="alert">{error || '账号绑定未完成。'}</p>}
 </section>
}
