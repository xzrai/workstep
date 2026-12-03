import { AuthLanguage } from './authLanguage'
import { PlatformDocumentTitle } from './PlatformDocumentTitle'
import { UserInvitationPage } from './UserInvitationPage'
import { PasswordConfirmationRequired } from './PasswordConfirmation'
import { Link, Navigate, Route, Routes, useLocation } from 'react-router-dom'
import { AdminLayout } from './AdminLayout'
import { PortalHeader } from './PortalHeader'
import { DesktopLoginPage } from './DesktopLoginPage'
import { AdminDeviceGroupsPage } from './AdminDeviceGroupsPage'
import { DeviceAdminPage } from './DeviceAdminPage'
import { ClientDownloadPage } from './ClientDownloadPage'
import { ProjectsPage } from './ProjectsPage'
import { PortalAuthPage } from './PortalAuthPage'
import { ThirdPartyAuthorizePage } from './ThirdPartyAuthorizePage'
import { AccountPage } from './AccountPage'
import { AdminUsersPage } from './AdminUsersPage'
import { AdminRolesPage } from './AdminRolesPage'
import { AdminOverviewPage } from './AdminOverviewPage'
import { AdminAccessGate, useAdminAccess } from './AdminAccessGate'
import { AdminDeviceOperationsPage } from './AdminDeviceOperationsPage'
import { AdminProjectsPage } from './AdminProjectsPage'
import { AdminPermissionsPage } from './AdminPermissionsPage'
import { AdminProvidersPage } from './AdminProvidersPage'
import { AdminScopedProviderAssignmentsPage } from './AdminScopedProviderAssignmentsPage'
import { AdminUsagePage } from './AdminUsagePage'
import { AdminAuditPage } from './AdminAuditPage'
import { AdminPlatformSettingsPage } from './AdminPlatformSettingsPage'
import { GroupSkillsPage } from './GroupSkillsPage'
import { AdminSkillsPage } from './AdminSkillsPage'
import { AdminGroupsPage } from './AdminGroupsPage'
import { PublicSharePage } from './PublicSharePage'
import { GatewayShareCreatePage } from './GatewayShareCreatePage'
import { ProjectInvitationsPage } from './ProjectInvitationsPage'
import { ProjectInvitationAcceptPage } from './ProjectInvitationAcceptPage'
import { AdminSharesPage } from './AdminSharesPage'
import { RegistrationPendingPage } from './RegistrationPendingPage'
import { LegacyCompletionDestinationPage } from './LegacyCompletionDestinationPage'

export function App({ deviceHost = typeof window !== 'undefined' && window.location.hostname.startsWith('d-') }: { deviceHost?: boolean }) {
  const location = useLocation()
  if (deviceHost) return <main><h1>WorkStep 远程项目</h1><p role="alert">请从平台重新打开远程项目。</p></main>
  if (location.pathname.startsWith('/share/')) return <><PlatformDocumentTitle /><Routes><Route path="/share/:token" element={<PublicSharePage />} /></Routes></>
  const language = location.pathname === '/auth' && typeof navigator !== 'undefined' && !navigator.language.toLowerCase().startsWith('zh') ? 'en' : 'zh'
  return <AuthLanguage.Provider value={language}><PlatformDocumentTitle /><GatewayPortalApp /></AuthLanguage.Provider>
}

function GatewayPortalApp() {
  const location = useLocation()
  const workspaceLanding = location.pathname === '/' || location.pathname === '/devices'
  const authenticationNext = new URLSearchParams(location.search).get('next')
  const deviceAuthentication = location.pathname === '/desktop/login'
    || (['/auth', '/auth/pending'].includes(location.pathname) && authenticationNext?.startsWith('/desktop/login?'))
  const adminAccess = useAdminAccess()
  const hasAdminAccess = adminAccess.status === 'ready' && !!adminAccess.access?.roles.length
  return (
    <PasswordConfirmationRequired.Provider value={adminAccess.access?.password_confirmation_required !== false}><main className={workspaceLanding ? 'gateway-workspace-portal' : undefined}>
      {!workspaceLanding && !location.pathname.startsWith('/admin') && !deviceAuthentication && <PortalHeader hasAdminAccess={hasAdminAccess} signedIn={adminAccess.status === 'ready'} checking={adminAccess.status === 'checking'} />}
      <AdminPortalRegion admin={location.pathname.startsWith('/admin')} roles={adminAccess.access?.roles ?? []}>
      <Routes>
        <Route path="/auth/authorize" element={<ThirdPartyAuthorizePage />} />
        <Route path="/" element={<ProjectsPage autoEnter portalHeader={<PortalHeader hasAdminAccess={hasAdminAccess} signedIn={adminAccess.status === 'ready'} checking={adminAccess.status === 'checking'} />} />} />
        <Route path="/tasks" element={<LegacyCompletionDestinationPage />} />
        <Route path="/chat" element={<LegacyCompletionDestinationPage />} />
        <Route path="/groups" element={<GroupSkillsPage />} />
        <Route path="/admin" element={<AdminAccessGate state={adminAccess}><AdminOverviewPage /></AdminAccessGate>} />
        <Route path="/admin/users" element={<AdminAccessGate state={adminAccess}
          allow={['super_admin', 'identity_admin', 'org_admin', 'department_admin']}><AdminUsersPage /></AdminAccessGate>} />
        <Route path="/admin/org" element={<Navigate to="/admin/users" replace />} />
        <Route path="/admin/admins" element={<AdminAccessGate state={adminAccess}
          allow={['super_admin', 'org_admin']}><AdminRolesPage delegated={!adminAccess.access?.roles.includes('super_admin')} /></AdminAccessGate>} />
        <Route path="/admin/devices" element={<AdminAccessGate state={adminAccess}
          allow={['super_admin', 'device_admin', 'org_admin', 'department_admin']}><DeviceAdminPage /></AdminAccessGate>} />
        <Route path="/admin/device-groups" element={<AdminAccessGate state={adminAccess}
          allow={['super_admin']}><AdminDeviceGroupsPage /></AdminAccessGate>} />
        <Route path="/admin/device-operations" element={<AdminAccessGate state={adminAccess}
          allow={['super_admin', 'device_admin', 'org_admin', 'department_admin']}><AdminDeviceOperationsPage /></AdminAccessGate>} />
        <Route path="/admin/projects" element={<AdminAccessGate state={adminAccess}
          allow={['super_admin', 'org_admin', 'department_admin']}><AdminProjectsPage canConfigurePermissions={adminAccess.access?.roles.includes('super_admin')} /></AdminAccessGate>} />
        <Route path="/admin/permissions" element={<AdminAccessGate state={adminAccess}
          allow={['super_admin']}><AdminPermissionsPage key="resource-permissions" /></AdminAccessGate>} />
        <Route path="/admin/platform-permissions" element={<AdminAccessGate state={adminAccess}
          allow={['super_admin']}><AdminPermissionsPage key="platform-permissions" mode="platform" /></AdminAccessGate>} />
        <Route path="/admin/shares" element={<AdminAccessGate state={adminAccess}
          allow={['super_admin']}><AdminSharesPage /></AdminAccessGate>} />
        <Route path="/admin/providers" element={<AdminAccessGate state={adminAccess}
          allow={['super_admin', 'org_admin', 'department_admin']}>{adminAccess.access?.roles.includes('super_admin')
            ? <AdminProvidersPage /> : <AdminScopedProviderAssignmentsPage />}</AdminAccessGate>} />
        <Route path="/admin/skills" element={<AdminAccessGate state={adminAccess}
          allow={['super_admin', 'skill_admin']}><AdminSkillsPage /></AdminAccessGate>} />
        <Route path="/admin/groups" element={<AdminAccessGate state={adminAccess}
          allow={['super_admin']}><AdminGroupsPage /></AdminAccessGate>} />
        <Route path="/admin/usage" element={<AdminAccessGate state={adminAccess}
          allow={['super_admin', 'audit_admin']}><AdminUsagePage readOnly={!adminAccess.access?.roles.includes('super_admin')} /></AdminAccessGate>} />
        <Route path="/admin/audit" element={<AdminAccessGate state={adminAccess}
          allow={['super_admin', 'audit_admin']}><AdminAuditPage /></AdminAccessGate>} />
        <Route path="/admin/settings" element={<AdminAccessGate state={adminAccess}
          allow={['super_admin']}><AdminPlatformSettingsPage /></AdminAccessGate>} />
        <Route path="/devices/empty" element={<ClientDownloadPage />} />
        <Route path="/devices" element={<ProjectsPage key="device-selection" portalHeader={<PortalHeader hasAdminAccess={hasAdminAccess} signedIn={adminAccess.status === 'ready'} checking={adminAccess.status === 'checking'} />} />} />
        <Route path="/shares/new" element={<GatewayShareCreatePage />} />
        <Route path="/project-invitations" element={<ProjectInvitationsPage />} />
        <Route path="/project-invitations/:token" element={<ProjectInvitationAcceptPage />} />
        <Route path="/desktop/login" element={<DesktopLoginPage />} />
        <Route path="/auth" element={<PortalAuthPage />} />
        <Route path="/auth/invite" element={<UserInvitationPage />} />
        <Route path="/account" element={<AccountPage />} />
        <Route path="/auth/pending" element={<RegistrationPendingPage />} />
        <Route path="*" element={<section><h2>页面不存在</h2><Link className="gateway-action-link" to="/">返回工作台</Link></section>} />
      </Routes>
      </AdminPortalRegion>
    </main></PasswordConfirmationRequired.Provider>
  )
}

function AdminPortalRegion({ admin, roles, children }: { admin: boolean; roles: string[]; children: import('react').ReactNode }) {
 return admin ? <AdminLayout roles={roles}>{children}</AdminLayout> : <>{children}</>
}
