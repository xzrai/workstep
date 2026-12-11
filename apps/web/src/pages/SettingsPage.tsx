import SettingsHelpButton from '../components/SettingsHelpButton'
import DigitalPersonSettings from '../components/digital-person/DigitalPersonSettings'
import ConnectorSettingsPanel from '../components/connectors/ConnectorSettingsPanel'
import SegmentedControl from '../components/SegmentedControl'
import MessageHistorySetting from '../components/MessageHistorySetting'
import AppearanceSettings from './AppearanceSettings'
import DecisionModelSettings from './DecisionModelSettings'
import VoiceInputSettings from './VoiceInputSettings'
import SandboxSettings from '../components/SandboxSettings'
import GatewayLogoutButton from '../components/GatewayLogoutButton'
import ConfirmDialog from '../components/ConfirmDialog'
import AgentAssistantSettings from './AgentAssistantSettings'
import BotSettings from './BotSettings'
import ResizablePanel from '../components/ResizablePanel'
import GitScanSettings from './GitScanSettings'
import ProjectDirectorySetting from '../components/ProjectDirectorySetting'
import { useCompactLayout } from '../hooks/useCompactLayout'
import { useOverlay } from '../hooks/useOverlay'
import Icon from '../components/Icon'
import { useCallback, useEffect, useRef, useState } from 'react'
import Button from '../components/Button'
import Input from '../components/Input'
import { providerApi } from '../api/client'
import SettingsNavigation, { type SettingsSection } from '../components/SettingsNavigation'
import EngineSettingsPanel from '../components/EngineSettingsPanel'
import TemplateSettings from './TemplateSettings'
import RoleCenterSettings from './RoleCenterSettings'
import ProviderSettings from './ProviderSettings'
import RemoteAccessSettings from './RemoteAccessSettings'
import ModelPricingSettings from './ModelPricingSettings'
import GlobalConcurrencySettings from './GlobalConcurrencySettings'
import DesktopUpdateSettings from '../components/DesktopUpdateSettings'
import ProblemFeedbackSettings from '../components/ProblemFeedbackSettings'
import { useI18n, localizeErrorDisplay } from '../i18n'
import { useOnboardingStore } from '../stores/onboardingStore'
import { useUserSettingsStore } from '../stores/userSettingsStore'
import { browserPushEnabled, enableBrowserPush } from '../utils/browserPush'
import { immediateMessageInsertEnabled, saveImmediateMessageInsert } from '../utils/immediateMessageInsert'
import './SettingsPage.css'


export type { SettingsSection } from '../components/SettingsNavigation'
export type SettingsFocusTarget = 'provider-create' | 'execution-engine'

interface SettingsPageProps {
  onClose: () => void
  onStartTour?: () => void
  onStartQuickStart?: () => void
  initialSection?: SettingsSection
  focusTarget?: SettingsFocusTarget
  preferredProviderId?: string | null
  onConfigurationChanged?: () => void
}

export default function SettingsPage({
  onClose,
  onStartTour,
  onStartQuickStart,
  initialSection = 'providers',
  focusTarget,
  preferredProviderId,
  onConfigurationChanged,
}: SettingsPageProps) {
  const { t } = useI18n()
  const compactLayout = useCompactLayout()
  const settingsDialogRef = useRef<HTMLDivElement>(null)
  const sandboxDirty = useRef(false)
  const roleCenterDirty = useRef(false)
  const channelBotDirty = useRef(false)
  const digitalPersonDirty = useRef(false)
  const [digitalPersonBusy, setDigitalPersonBusy] = useState(false)
  const [settingsNavigationExpanded,setSettingsNavigationExpanded]=useState(false)
  const onDigitalPersonDirty = useCallback((dirty: boolean) => { digitalPersonDirty.current = dirty }, [])
  const decisionDirty = useRef(false)
  const onDecisionDirty = useCallback((dirty: boolean) => { decisionDirty.current = dirty }, [])
  const [pendingExit, setPendingExit] = useState<{ section?: SettingsSection } | null>(null)
  const onSandboxDirty = useCallback((dirty: boolean) => { sandboxDirty.current = dirty }, [])
  const onRoleCenterDirty = useCallback((dirty: boolean) => { roleCenterDirty.current = dirty }, [])
  const onChannelBotDirty = useCallback((dirty: boolean) => { channelBotDirty.current = dirty }, [])
  const closeSettings = () => { if (digitalPersonBusy) return; sandboxDirty.current || roleCenterDirty.current || channelBotDirty.current || decisionDirty.current || digitalPersonDirty.current ? setPendingExit({}) : onClose() }
  const selectSection = (section: SettingsSection) => { if (digitalPersonBusy) return; sandboxDirty.current || roleCenterDirty.current || channelBotDirty.current || decisionDirty.current || digitalPersonDirty.current ? setPendingExit({ section }) : setActiveSection(section) }
  useOverlay(true, closeSettings, settingsDialogRef, compactLayout)
  const userName = useUserSettingsStore((state) => state.userName)
  const gatewayIdentity = useUserSettingsStore((state) => state.identitySource === 'gateway')
  const userSettingsLoading = useUserSettingsStore((state) => state.loading)
  const userSettingsError = useUserSettingsStore((state) => state.error)
  const saveUserName = useUserSettingsStore((state) => state.saveUserName)
  const [immediateInsert, setImmediateInsert] = useState(immediateMessageInsertEnabled)
  const openMode = useUserSettingsStore((state) => state.openMode)
  const saveOpenMode = useUserSettingsStore((state) => state.saveOpenMode)
  const [userNameDraft, setUserNameDraft] = useState(userName)
  const [userNameSaved, setUserNameSaved] = useState(false)
  const [engineRefreshRevision, setEngineRefreshRevision] = useState(0)
  const [browserNotificationsEnabled, setBrowserNotificationsEnabled] = useState(false)
  const [browserNotificationsError, setBrowserNotificationsError] = useState(false)
  const [activeSection, setActiveSection] = useState<SettingsSection>(initialSection)
  const [preferredProviderProtocol, setPreferredProviderProtocol] = useState('')
  useEffect(() => {
    setActiveSection(initialSection)
  }, [initialSection])

  useEffect(() => {
    void browserPushEnabled().then(setBrowserNotificationsEnabled).catch(() => undefined)
  }, [])


  useEffect(() => {
    if (activeSection !== 'engines' || focusTarget !== 'execution-engine') return
    const timer = window.setTimeout(() => {
      document.getElementById('settings-default-execution-engine')?.scrollIntoView({ block: 'center' })
    }, 0)
    return () => window.clearTimeout(timer)
  }, [activeSection, focusTarget])

  useEffect(() => {
    if (!preferredProviderId) { setPreferredProviderProtocol(''); return }
    providerApi.list().then((result) => {
      setPreferredProviderProtocol(
        result.providers.find((provider) => provider.id === preferredProviderId)?.protocol || '',
      )
    }).catch(() => setPreferredProviderProtocol(''))
  }, [preferredProviderId])

  useEffect(() => {
    setUserNameDraft(userName)
  }, [userName])

  const handleSaveUserName = async () => {
    if (!await saveUserName(userNameDraft)) return
    setUserNameDraft(userNameDraft.trim())
    setUserNameSaved(true)
  }

  const digitalPersonSection=activeSection==='digital-person'
  return (
    <div
      ref={settingsDialogRef}
      className="modal-overlay settings-dialog-overlay"
      role="dialog"
      aria-modal="true"
      aria-label={t('nav.settings')}
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) closeSettings()
      }}
    >
      <ConfirmDialog open={Boolean(pendingExit)} title={t(digitalPersonDirty.current ? 'digitalPerson.discard' : decisionDirty.current ? 'decisionModels.discardTitle' : channelBotDirty.current ? 'channelBot.discardConfig' : roleCenterDirty.current ? 'roleCenter.discardTitle' : 'sandbox.discard')}
        onCancel={() => setPendingExit(null)} onConfirm={() => {
          if (digitalPersonBusy) return
          const section = pendingExit?.section
          sandboxDirty.current = false; setPendingExit(null)
          roleCenterDirty.current = false
          channelBotDirty.current = false
          decisionDirty.current = false
          digitalPersonDirty.current = false
          if (section) setActiveSection(section); else onClose()
        }} />
      <ResizablePanel
        className={`modal settings-dialog-panel${digitalPersonSection?' settings-dialog-panel--digital-person':''}`}
        data-ui="settings"
        onMouseDown={(event) => event.stopPropagation()}
      >
        <div className="modal-header settings-dialog-header">
          <div className="settings-dialog-title">
            <Icon name="sliders-horizontal" size={18} strokeWidth={2} />
            <span className="modal-title">{t('nav.settings')}</span>
          </div>
          {digitalPersonSection&&<Button data-settings-navigation-toggle disabled={digitalPersonBusy} className="settings-navigation-toggle" aria-expanded={settingsNavigationExpanded} onClick={()=>setSettingsNavigationExpanded(value=>!value)}><Icon name="panel-left-open" size={16}/>{t('digitalMemoryView.allSettings')}</Button>}
          <Button variant="icon" disabled={digitalPersonBusy} data-tour="close-settings" aria-label={t('settings.closeSettings')} onClick={closeSettings}>✕</Button>
        </div>

      <div className={`settings-layout${digitalPersonSection&&!settingsNavigationExpanded?' settings-layout--digital-person':''}`}>
      <SettingsNavigation activeSection={activeSection} onSelect={selectSection} />

      <section className={digitalPersonSection ? 'settings-content' : 'settings-content settings-content--aligned'}>
        <EngineSettingsPanel hidden={activeSection !== 'engines'} refreshRevision={engineRefreshRevision}
          preferredProviderProtocol={preferredProviderProtocol} focusTarget={focusTarget}
          onConfigurationChanged={onConfigurationChanged} onConversationStarted={closeSettings} />
        {activeSection !== 'engines' && (activeSection === 'providers' ? (

          <ProviderSettings
            autoCreate={focusTarget === 'provider-create'}
            onChanged={() => {
              setEngineRefreshRevision((current) => current + 1)
              onConfigurationChanged?.()
            }}
          />
        ) : activeSection === 'digital-person' ? (
          <DigitalPersonSettings onClose={onClose} onDirtyChange={onDigitalPersonDirty} onBusyChange={setDigitalPersonBusy} />
        ) : activeSection === 'connectors' ? (
          <ConnectorSettingsPanel />
        ) : activeSection === 'pricing' ? (
          <ModelPricingSettings />
        ) : activeSection === 'decision' ? (
          <DecisionModelSettings onDirtyChange={onDecisionDirty} />
        ) : activeSection === 'speech' ? (
          <VoiceInputSettings onDirtyChange={onDigitalPersonDirty} />
        ) : activeSection === 'templates' ? (
          <TemplateSettings />
        ) : activeSection === 'roles' ? (
          <RoleCenterSettings onDirtyChange={onRoleCenterDirty} />
        ) : activeSection === 'channels' ? (
          <BotSettings onDirtyChange={onChannelBotDirty} />
        ) : activeSection === 'remote' ? (
          <RemoteAccessSettings />
        ) : activeSection === 'concurrency' ? (
          <GlobalConcurrencySettings />
        ) : activeSection === 'git' ? (
          <GitScanSettings />
        ) : activeSection === 'sandbox' ? (
          <SandboxSettings onDirtyChange={onSandboxDirty} />
        ) : activeSection === 'feedback' ? (
          <ProblemFeedbackSettings onRecord={closeSettings} />
        ) : activeSection === 'appearance' ? (
          <AppearanceSettings />
        ) : activeSection === 'system' ? (
          <div className="settings-system-page">
            <h1 className="settings-system-title">{t('settings.systemTitle')}<SettingsHelpButton section="system" /></h1>
            <p className="settings-system-intro">
              {t('settings.systemIntro')}
            </p>
            <div className="settings-system-group">
              <h2 className="settings-system-heading">{t(gatewayIdentity ? 'gatewayPlatform.account' : 'settings.userName')}</h2>
              <p className="settings-system-description settings-system-description--name">
                {t(gatewayIdentity ? 'gatewayPlatform.accountHint' : 'settings.userNameIntro')}
              </p>
              <div className="settings-system-name-form">
                <Input
                  value={userNameDraft}
                  readOnly={gatewayIdentity}
                  onChange={(event) => {
                    setUserNameDraft(event.target.value)
                    setUserNameSaved(false)
                  }}
                  onKeyDown={(event) => {
                    if (!gatewayIdentity && event.key === 'Enter' && userNameDraft.trim() && !userSettingsLoading) void handleSaveUserName()
                  }}
                  placeholder={t('settings.userNamePlaceholder')}
                  aria-label={t('settings.userName')}
                  maxLength={80}
                  className="settings-system-name-input"
                />
                {gatewayIdentity && <GatewayLogoutButton />}
                {!gatewayIdentity && <Button
                  variant="primary"
                  loading={userSettingsLoading}
                  disabled={!userNameDraft.trim()}
                  onClick={() => void handleSaveUserName()}
                >
                  {t('common.save')}
                </Button>}
              </div>
              {userNameSaved && (
                <div role="status" className="settings-system-feedback settings-system-feedback--success">
                  {t('settings.userNameSaved')}
                </div>
              )}
              {userSettingsError && (
                <div role="status" className="settings-system-feedback settings-system-feedback--error">
                  {localizeErrorDisplay(userSettingsError)}
                </div>
              )}
            </div>
            <ProjectDirectorySetting />
            <MessageHistorySetting />
            <div className="settings-system-group settings-message-delivery">
              <h2 className="settings-system-heading">{t('settings.messageDelivery')}</h2>
              <SegmentedControl ariaLabel={t('settings.messageDelivery')}
                value={immediateInsert ? 'immediate' : 'queue'}
                options={[
                  { value: 'queue', label: t('settings.queueMessage') },
                  { value: 'immediate', label: t('settings.insertImmediately') },
                ]}
                onChange={value => {
                  const enabled = value === 'immediate'
                  saveImmediateMessageInsert(enabled)
                  setImmediateInsert(enabled)
                }} />
            </div>
            <DesktopUpdateSettings />
            {typeof Notification !== 'undefined' && !window.WorkStepAndroid && !window.WorkStepIOS && !window.workstepDesktop && (
              <div className="settings-system-group">
                <h2 className="settings-system-heading">{t('settings.browserNotifications')}</h2>
                <p className="settings-system-description">{t('settings.browserNotificationsIntro')}</p>
                <Button variant="ghost" disabled={browserNotificationsEnabled}
                  onClick={() => void enableBrowserPush().then((enabled) => {
                    setBrowserNotificationsEnabled(enabled)
                    setBrowserNotificationsError(!enabled)
                  }).catch(() => setBrowserNotificationsError(true))}>
                  {browserNotificationsEnabled ? t('settings.browserNotificationsEnabled') : t('settings.enableBrowserNotifications')}
                </Button>
                {browserNotificationsError && <p role="status" className="settings-system-feedback settings-system-feedback--error">
                  {t('settings.browserNotificationsError')}
                </p>}
              </div>
            )}
            <div className="settings-system-group">
              <h2 className="settings-system-heading">{t('settings.openMode')}</h2>
              <button
                type="button"
                className="settings-switch"
                role="switch"
                aria-checked={openMode}
                aria-label={t('settings.openMode')}
                disabled={userSettingsLoading}
                onClick={() => void saveOpenMode(!openMode)}
              >
                <span className="settings-switch-thumb" />
              </button>
            </div>
            <div className="settings-system-group">
              <h2 className="settings-system-heading">{t('settings.onboardingTitle')}</h2>
              <p className="settings-system-description">
                {t('settings.onboardingIntro')}
              </p>
              <div className="settings-guide-actions">
                <Button
                  variant="ghost"
                  onClick={() => {
                    if (onStartTour) onStartTour()
                    else { useOnboardingStore.getState().reopen(); onClose() }
                  }}
                >
                  <Icon name="sparkles" size={16} strokeWidth={2} />
                  {t('onboarding.reopen')}
                </Button>
                {onStartQuickStart && <Button variant="ghost" onClick={onStartQuickStart}>
                  <Icon name="compass" size={16} strokeWidth={2} />
                  {t('quickStart.title')}
                </Button>}
              </div>
            </div>
          </div>
        ) : (
          <AgentAssistantSettings />
        ))}
      </section>

      </div>
      </ResizablePanel>
      </div>
  )
}
