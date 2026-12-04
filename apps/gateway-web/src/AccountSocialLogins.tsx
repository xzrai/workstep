import { GatewayConfirmDialog } from './GatewayConfirmDialog'
import { EnterpriseLoginIcon } from './EnterpriseLoginIcon'
import { useEffect, useState } from 'react'
import { enterpriseProviderName } from './enterpriseProviders'
import type { EnterpriseSource } from './EnterpriseLoginChoices'

type AccountSource = EnterpriseSource & { bound: boolean; binding_id?: string }

export function AccountSocialLogins({csrf}: {csrf: string}) {
 const [sources, setSources] = useState<AccountSource[]>([])
 const [bindingId, setBindingId] = useState<string | null>(null)
 const [unlinkTarget, setUnlinkTarget] = useState<AccountSource | null>(null)
 const [error, setError] = useState('')
 useEffect(() => {
  const controller = new AbortController()
  void fetch('/api/account/login-sources', {signal: controller.signal}).then(async response => {
   if (!response.ok) throw Error()
   const result = await response.json()
   if (!controller.signal.aborted) setSources(result.sources ?? [])
  }).catch(() => { if (!controller.signal.aborted) setError('无法加载绑定状态，请刷新重试。') })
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
 async function unlink(source: AccountSource) {
  if (!source.binding_id) return
  setBindingId(source.id); setError('')
  try {
   const response = await fetch(`/api/account/social-accounts/${encodeURIComponent(source.binding_id)}/unlink`, {
    method: 'POST', headers: {'X-CSRF-Token': csrf},
   })
   if (response.status === 412) { setError('请先用该第三方账号登录一次，再解绑。'); return }
   if (response.status === 502) { setError('第三方授权撤销未确认，绑定已保留。请重试。'); return }
   if (response.status === 409) { setError('请先设置其他可用的登录方式，再解绑此账号。'); return }
   if (!response.ok) throw Error()
   window.location.reload()
  } catch { setError('解绑失败，请刷新后重试。') }
  finally { setBindingId(null); setUnlinkTarget(null) }
 }
 if (!sources.length && !error) return null
 return <section className="gateway-center-panel gateway-account-bindings">
  <h3>登录账号绑定</h3>
  <ul>{sources.map(source => {
   const name = enterpriseProviderName(source.provider)
   return <li key={source.id}>
    <span className="gateway-binding-icon"><EnterpriseLoginIcon provider={source.provider}/></span>
    <span className="gateway-binding-name">{name}</span>
    <span>{source.bound ? '已绑定' : '未绑定'}</span>
    {source.bound ? source.binding_id && <button type="button" aria-label={`解绑 ${name}`} disabled={bindingId !== null}
      onClick={() => { setError(''); setUnlinkTarget(source) }}>解绑</button> : <button type="button" aria-label={`绑定 ${name}`} disabled={bindingId !== null} onClick={() => void bind(source.id)}>
     {bindingId === source.id && <span className="gateway-spinner" aria-hidden="true"/>}绑定
    </button>}
   </li>
  })}</ul>
  {unlinkTarget && <GatewayConfirmDialog title={`解绑 ${enterpriseProviderName(unlinkTarget.provider)}`}
    message="将撤销 WorkStep 在该平台的授权，通过此账号登录的会话将退出。" confirmLabel="确认解绑" busy={bindingId !== null}
    onConfirm={() => void unlink(unlinkTarget)} onCancel={() => setUnlinkTarget(null)}/>}
  {(error || new URLSearchParams(window.location.search).has('scan_error')) && <p role="alert">{error || '账号绑定未完成。'}</p>}
 </section>
}
