import { localizeGatewayError } from './gatewayErrorText'
import { AdminCompanyNameDialog } from './AdminCompanyNameDialog'
import { AdminTabs } from './AdminTabs'
import { PlatformAddress } from './PlatformAddress'
import { AdminPlatformAddressDialog } from './AdminPlatformAddressDialog'
import { AdminWebRtcStunDialog } from './AdminWebRtcStunDialog'
import { OrganizationSyncSettings } from './OrganizationSyncSettings'
import { AdminLoginPolicyDialog } from './AdminLoginPolicyDialog'
import { ThirdPartyAuthSettings } from './ThirdPartyAuthSettings'
import { useEffect, useState } from 'react'
import { AdminRegistrationPolicyDialog, registrationLabels } from './AdminRegistrationPolicyDialog'
import type { RegistrationMode } from './AdminRegistrationPolicyDialog'

type PlatformSettings = {
  company_display_name?: string; gateway_id: string; public_origin: string | null; allowed_origins?: string[]; stun_urls?: string[]; registration_mode: RegistrationMode
  device_approval_mode?: 'manual' | 'automatic'
  password_login_enabled?: boolean
  session_seconds: number | null; protocol_version: number; data_dir: string
  database: { backend: string; location: string; healthy: boolean; migration_version: string | null }
}

export function AdminPlatformSettingsPage() {
  const [tab, setTab] = useState('platform')
  const [settings, setSettings] = useState<PlatformSettings | null>(null)
  const [csrf, setCsrf] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [revision, setRevision] = useState(0)
  const [deviceEditing, setDeviceEditing] = useState(false)
  const [editing, setEditing] = useState(false)
  const [loginEditing,setLoginEditing]=useState(false)
  const [companyEditing, setCompanyEditing] = useState(false)
  const [addressEditing, setAddressEditing] = useState(false)
  const [stunEditing, setStunEditing] = useState(false)

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true); setError('')
    void Promise.all([
      fetch('/api/admin/platform-settings', { credentials: 'same-origin', signal: controller.signal }),
      fetch('/api/auth/session', { credentials: 'same-origin', signal: controller.signal }),
    ]).then(async ([response, session]) => {
      if (!response.ok || !session.ok) throw new Error('Failed to load platform settings.')
      const [data, auth] = await Promise.all([response.json(), session.json()])
      if (!controller.signal.aborted) { setSettings(data); setCsrf(auth.csrf_token) }
    }).catch(reason => {
      if (!controller.signal.aborted && reason?.name !== 'AbortError') {
        setError(reason instanceof Error ? reason.message : 'Failed to load platform settings.')
      }
    }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [revision])

  return <section className="gateway-admin-page">
    <span className="gateway-auth-eyebrow">WORKSTEP 平台 · ADMIN</span>
    <div className="gateway-admin-toolbar"><h2>平台设置</h2></div>
    {loading && <p role="status"><span className="gateway-spinner" aria-hidden="true" /> 正在加载平台设置…</p>}
    {error && <p role="alert" className="gateway-auth-error">{localizeGatewayError(error)} <button type="button"
      onClick={() => setRevision(current => current + 1)}>重试</button></p>}
    {!error && settings && <AdminTabs label="平台设置分类" value={tab} onChange={setTab} items={[
     { id: 'platform', label: '平台信息', content: (
      <section className="gateway-project-grants"><h3>平台信息</h3>
        <dl className="gateway-platform-summary">
          <div><dt>公司显示名称</dt><dd>{settings.company_display_name || '未设置'}</dd><dd className="gateway-field-action"><button type="button" aria-label="修改公司显示名称" onClick={() => setCompanyEditing(true)}>修改</button></dd></div>
          <div><dt>网关 ID</dt><dd>{settings.gateway_id}</dd></div>
          <div><dt>平台地址</dt><dd><PlatformAddress address={settings.public_origin}/></dd><dd className="gateway-field-action"><button type="button" aria-label="修改平台地址" onClick={() => setAddressEditing(true)}>修改</button></dd></div>
          {!!settings.allowed_origins?.length && <div><dt>其他入口地址</dt><dd>{settings.allowed_origins.map(origin => <div key={origin}>{origin}</div>)}</dd></div>}
          <div><dt>STUN 服务器</dt><dd>{settings.stun_urls?.length ? settings.stun_urls.map(url => <div key={url}><code>{url}</code></div>) : '未配置 STUN 地址'}</dd><dd className="gateway-field-action"><button type="button" aria-label="修改 STUN 服务器" onClick={() => setStunEditing(true)}>修改</button></dd></div>
          <div><dt>会话有效期</dt><dd>{settings.session_seconds == null ? '不过期（退出或撤销后失效）' : `${settings.session_seconds / 3600} 小时`}</dd></div>
        </dl>

        <p>复制后粘贴到 WorkStep「设置 → 远程访问 → 网关平台」的地址栏。安装页也会显示此地址。</p>
      </section>
     ) },
     { id: 'identity', label: '注册与身份', content: (
      <section className="gateway-project-grants"><h3>注册与身份</h3>
        <div className="gateway-setting-action-row">
          <p>账号密码登录：{settings.password_login_enabled === false ? '已关闭，仅第三方登录' : '已启用'}</p>
          <button type="button" onClick={()=>setLoginEditing(true)}>修改登录方式</button>
        </div>
        <div className="gateway-setting-action-row">
          <p>当前策略：{registrationLabels[settings.registration_mode]}</p>
          <button type="button" onClick={() => setEditing(true)}>修改注册策略</button>
        </div>
        {settings.password_login_enabled === false && <p>账号密码登录已关闭，当前不开放自主注册。</p>}

      </section>
     ) },
     { id: 'approval', label: '设备审批', content: (
      <section className="gateway-project-grants"><h3>设备审批</h3>
        <div className="gateway-setting-action-row">
          <p>当前策略：{settings.device_approval_mode === 'automatic' ? '自动审批' : '人工审批'}</p>
          <button type="button" onClick={() => setDeviceEditing(true)}>修改设备审批策略</button>
        </div>
        <p>适用于新注册的受管设备和 WebRTC 直连设备。</p>
      </section>
     ) },
     { id: 'organization', label: '组织同步与第三方登录', content: <OrganizationSyncSettings csrf={csrf} platformAddress={settings.public_origin} allowedOrigins={settings.allowed_origins} /> },
     { id: 'third-party', label: '第三方登录授权', content: <ThirdPartyAuthSettings csrf={csrf} /> },
     { id: 'data', label: '客户端与数据', content: (
      <section className="gateway-project-grants"><h3>客户端与数据</h3>
        <dl className="gateway-account-summary">
          <div><dt>网关协议版本</dt><dd>{settings.protocol_version}</dd></div>
          <div><dt>数据目录</dt><dd>{settings.data_dir}</dd></div>
          <div><dt>数据库</dt><dd>{settings.database.backend} · {settings.database.location}</dd></div>
          <div><dt>数据库状态</dt><dd>{settings.database.healthy ? '正常' : '异常'}</dd></div>
          <div><dt>迁移版本</dt><dd>{settings.database.migration_version ?? '未知'}</dd></div>
        </dl>
        <p>数据库连接配置由服务端部署管理，不能在此页面热切换。</p>
      </section>
     ) },
    ]} />}
    {deviceEditing && settings && <AdminRegistrationPolicyDialog devicePolicy mode={settings.device_approval_mode ?? 'manual'} csrf={csrf}
      onClose={() => setDeviceEditing(false)} onSaved={() => { setDeviceEditing(false); setRevision(value => value + 1) }} />}
    {companyEditing && settings && <AdminCompanyNameDialog name={settings.company_display_name ?? ''} csrf={csrf}
      onClose={() => setCompanyEditing(false)} onSaved={() => {setCompanyEditing(false); setRevision(current => current + 1)}}/>}
    {addressEditing && settings && <AdminPlatformAddressDialog address={settings.public_origin} allowedOrigins={settings.allowed_origins} csrf={csrf}
      onClose={() => setAddressEditing(false)} onSaved={() => {setAddressEditing(false); setRevision(current => current + 1)}}/>}
    {stunEditing && settings && <AdminWebRtcStunDialog stunUrls={settings.stun_urls} csrf={csrf}
      onClose={() => setStunEditing(false)} onSaved={() => { setStunEditing(false); setRevision(current => current + 1) }}/>}
    {editing && settings && <AdminRegistrationPolicyDialog mode={settings.registration_mode} csrf={csrf}
      onClose={() => setEditing(false)} onSaved={() => {
        setEditing(false); setRevision(current => current + 1)
      }} />}
    {loginEditing && settings && <AdminLoginPolicyDialog enabled={settings.password_login_enabled !== false} csrf={csrf}
      onClose={()=>setLoginEditing(false)} onSaved={()=>{setLoginEditing(false);setRevision(value=>value+1)}}/>}
  </section>
}
