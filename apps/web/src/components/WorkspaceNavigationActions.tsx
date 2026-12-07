import { useContext } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { useProjectStore } from '../stores/projectStore'
import { useGatewayProjectPermissions } from '../hooks/useGatewayProjectPermissions'
import { useI18n } from '../i18n'
import type { SettingsSection } from '../pages/SettingsPage'
import Button from './Button'
import Icon, { type IconName } from './Icon'
import ScheduleCenter from './ScheduleCenter'
import DesktopUpdateRailAction from './DesktopUpdateRailAction'
import DigitalPersonSidebarEntry from './digital-person/DigitalPersonSidebarEntry'
import { NavigationDismissContext } from './NavigationDismissContext'
import { useCompactLayout } from '../hooks/useCompactLayout'

export const WORKSPACE_TOOL_RAIL_WIDTH = 48

interface Props {
  onOpenSettings: (section: SettingsSection) => void
  activeSettingsSection?: SettingsSection
  sidebarCollapsed?: boolean
  onToggleSidebar?: () => void
  onOpenBrowser?: () => void
  browserOpen?: boolean
}

/** One set of actions: desktop tool rail and compact mobile footer. */
export default function WorkspaceNavigationActions({ onOpenSettings, activeSettingsSection, sidebarCollapsed = false, onToggleSidebar, onOpenBrowser, browserOpen }: Props) {
  const { t } = useI18n()
  const navigate = useNavigate()
  const { pathname } = useLocation()
  const projectId = useProjectStore(state => state.activeProject?.id)
  const projects = useProjectStore(state => state.projects)
  const compact = useCompactLayout()
  const dismissNavigation = useContext(NavigationDismissContext)
  const { bound, can } = useGatewayProjectPermissions(projectId)
  const action = (label: string, icon: IconName, onClick: () => void, active = false, extra = '') => (
    <Button variant="ghost" className={`layout-sidebar-nav-button ${extra}`} aria-label={label}
      aria-current={active ? 'page' : undefined} onClick={onClick}>
      <Icon name={icon} size={17} strokeWidth={2} /><span className="layout-sidebar-action-label">{label}</span>
    </Button>
  )
  return <nav className="layout-sidebar-actions" aria-label={t('mobile.navigation')}>
    {onToggleSidebar && <Button variant="ghost" className="layout-sidebar-nav-button layout-sidebar-toggle"
      aria-label={t(sidebarCollapsed ? 'layout.expandConversationList' : 'layout.collapseConversationList')}
      aria-expanded={!sidebarCollapsed} onClick={onToggleSidebar}>
      <Icon name={sidebarCollapsed ? 'panel-left-open' : 'panel-left-close'} size={17} strokeWidth={2} />
      <span className="layout-sidebar-action-label">{t(sidebarCollapsed ? 'layout.expandConversationList' : 'layout.collapseConversationList')}</span>
    </Button>}
    {!compact && projects.filter(project => project.is_default_workspace).map(project => <DigitalPersonSidebarEntry key={project.id} project={project} rail />)}
    {can('statistics.read') && action(t('nav.statistics'), 'bar-chart', () => navigate('/statistics'), pathname === '/statistics')}
    <ScheduleCenter />
    {!bound && action(t('connectors.title'), 'plug', () => onOpenSettings('connectors'), activeSettingsSection === 'connectors', 'layout-sidebar-external-only')}
    {!bound && action(t('roleCenter.title'), 'drama', () => onOpenSettings('roles'), activeSettingsSection === 'roles', 'layout-sidebar-external-only')}
    {!compact && !bound && onOpenBrowser && action(t('browserPanel.title'), 'compass', () => { dismissNavigation(); onOpenBrowser() }, browserOpen, 'layout-sidebar-browser')}
    <DesktopUpdateRailAction onOpenSettings={onOpenSettings} />
    {!bound && action(t('digitalPerson.title'), 'bot-settings', () => onOpenSettings('digital-person'), activeSettingsSection === 'digital-person', 'layout-sidebar-external-only layout-sidebar-digital-person')}
    {action(t('skins.appearance'), 'sparkles', () => bound ? navigate('/appearance') : onOpenSettings('appearance'),
      bound ? pathname === '/appearance' : activeSettingsSection === 'appearance',
      bound ? 'layout-sidebar-settings-button layout-sidebar-appearance' : 'layout-sidebar-external-only layout-sidebar-appearance')}
    {!bound && action(t('nav.settings'), 'settings', () => onOpenSettings('providers'),
      !!activeSettingsSection && !['appearance', 'roles', 'connectors', 'digital-person'].includes(activeSettingsSection), 'layout-sidebar-settings-button')}
  </nav>
}
