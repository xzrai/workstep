import { useAuthText } from './authLanguage'
import { localizeGatewayError } from './gatewayErrorText'
import { useEffect, useId, useRef, useState } from 'react'
import { Link, NavLink, useLocation, useNavigate } from 'react-router-dom'

const brand = new URL('./assets/brand.svg', import.meta.url).href
export function PortalHeader({ hasAdminAccess, signedIn = false, checking = false }: { hasAdminAccess: boolean; signedIn?: boolean; checking?: boolean }) {
 const t = useAuthText()
 const navigate = useNavigate()
 const {pathname}=useLocation()
 const navigationId = useId()
 const header = useRef<HTMLElement>(null)
 const menuButton = useRef<HTMLButtonElement>(null)
 const [menuOpen, setMenuOpen] = useState(false)
 useEffect(() => { setMenuOpen(false) }, [pathname])
 useEffect(() => {
  if (!menuOpen) return
  const desktop = window.matchMedia?.('(min-width: 1024px)')
  const close = () => setMenuOpen(false)
  const dismiss = (event: PointerEvent) => {
   if (!header.current?.contains(event.target as Node)) close()
  }
  const onKeyDown = (event: KeyboardEvent) => {
   if (event.key !== 'Escape') return
   close()
   menuButton.current?.focus()
  }
  desktop?.addEventListener('change', close)
  document.addEventListener('pointerdown', dismiss)
  document.addEventListener('keydown', onKeyDown)
  return () => {
   desktop?.removeEventListener('change', close)
   document.removeEventListener('pointerdown', dismiss)
   document.removeEventListener('keydown', onKeyDown)
  }
 }, [menuOpen])
 const [busy, setBusy] = useState(false)
 const [error, setError] = useState('')
 const pending = useRef(false)
 async function logout() {
  if (pending.current) return
  pending.current = true; setBusy(true); setError('')
  try {
   const session = await fetch('/api/auth/session', { credentials: 'same-origin' })
   if (session.status !== 401) {
    if (!session.ok) throw Error('Logout failed, please try again.')
    const data = await session.json()
    const response = await fetch('/api/auth/logout', { method: 'POST', credentials: 'same-origin', headers: { 'X-CSRF-Token': data.csrf_token } })
    if (!response.ok && response.status !== 401) throw Error('Logout failed, please try again.')
   }
   window.dispatchEvent(new Event('gateway-auth-changed'))
   navigate('/auth', { replace: true })
  } catch { setError('Logout failed, please try again.') }
  finally { pending.current = false; setBusy(false) }
 }
 return <header ref={header} className="gateway-portal-header">
  <h1><img src={brand} alt="" />WorkStep <span>{t('平台', 'Platform')}</span></h1>
  {signedIn && <>
   <button ref={menuButton} type="button" className="gateway-portal-menu-trigger"
     aria-controls={navigationId} aria-expanded={menuOpen} onClick={() => setMenuOpen(open => !open)}>{t('菜单', 'Menu')}</button>
   <div id={navigationId} className="gateway-portal-menu-panel" data-menu-open={menuOpen}>
    <nav className="gateway-portal-navigation" aria-label="工作台导航">
     <NavLink to="/" end onClick={() => setMenuOpen(false)}>我的 WorkStep</NavLink>
     <NavLink to="/project-invitations" onClick={() => setMenuOpen(false)}>项目分享与添加</NavLink>
     <NavLink className="gateway-portal-account" to="/account" onClick={() => setMenuOpen(false)}>用户中心</NavLink>
     {hasAdminAccess && <NavLink to="/admin" onClick={() => setMenuOpen(false)}>管理后台</NavLink>}
    </nav>
    {pathname !== '/auth' && !checking && <div className="gateway-portal-menu-account">
     <button className="gateway-portal-sign-in gateway-portal-sign-out" type="button" disabled={busy} onClick={() => void logout()}>{busy ? <><span className="gateway-spinner" /> 正在登出…</> : '登出'}</button>
     {error && <p role="alert" className="gateway-auth-error">{localizeGatewayError(error)}</p>}
    </div>}
   </div>
  </>}
  {pathname === '/auth' ? null : checking ? <span role="status">正在检查登录状态…</span> : !signedIn
   ? <Link className="gateway-action-link gateway-portal-sign-in gateway-action-link--primary" to="/auth">登录 / 注册</Link> : null}
 </header>
}
