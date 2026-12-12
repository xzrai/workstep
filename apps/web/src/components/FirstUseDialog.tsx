import ResizablePanel from './ResizablePanel'
import { lazy, Suspense, useEffect, useState } from 'react'
import { useI18n, localizeErrorDisplay } from '../i18n'
import { useUserSettingsStore } from '../stores/userSettingsStore'
import { useOnboardingStore } from '../stores/onboardingStore'
import Button from './Button'
import Input from './Input'
import GatewayDesktopAuthentication from './GatewayDesktopAuthentication'

const QuickStart = lazy(() => import('./QuickStart'))

export default function FirstUseDialog({ allowQuickStart = true }: { allowQuickStart?: boolean } = {}) {
  const { t } = useI18n()
  const userName = useUserSettingsStore((state) => state.userName)
  const identitySource = useUserSettingsStore((state) => state.identitySource)
  const loaded = useUserSettingsStore((state) => state.loaded)
  const loading = useUserSettingsStore((state) => state.loading)
  const error = useUserSettingsStore((state) => state.error)
  const load = useUserSettingsStore((state) => state.load)
  const saveUserName = useUserSettingsStore((state) => state.saveUserName)
  const [quickStart, setQuickStart] = useState<'initial' | 'open' | 'closed'>('initial')
  // 'initial' 先收集使用者名称，'open' 才进入快速入门向导
  const dismissOnboarding = useOnboardingStore((state) => state.dismiss)
  const [draft, setDraft] = useState('')

  useEffect(() => {
    void load()
    const reconnect = () => { void load(true) }
    const retry = () => {
      if (document.visibilityState !== 'hidden' && useUserSettingsStore.getState().error) void load()
    }
    window.addEventListener('workstep:reconnected', reconnect)
    window.addEventListener('focus', retry)
    document.addEventListener('visibilitychange', retry)
    return () => {
      window.removeEventListener('workstep:reconnected', reconnect)
      window.removeEventListener('focus', retry)
      document.removeEventListener('visibilitychange', retry)
    }
  }, [load])

  if (!loaded) return null
  if (identitySource === 'gateway') return <GatewayDesktopAuthentication />
  if (allowQuickStart && quickStart === 'open') {
    // 清单保持 active，关闭向导后剩下的步骤仍在侧栏可见
    return <Suspense><QuickStart onClose={() => setQuickStart('closed')} /></Suspense>
  }
  if (userName.trim()) return null

  const startGuide = async () => {
    if (!await saveUserName(draft)) return
    if (!allowQuickStart) { dismissOnboarding(); return }
    useOnboardingStore.getState().start()
    setQuickStart('open')
  }

  const skipGuide = async () => {
    if (await saveUserName(draft)) dismissOnboarding()
  }

  return (
    <div className="modal-overlay" style={{ zIndex: 3000 }}>
      <ResizablePanel
        className="modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="first-use-title"
        style={{ width: 420, maxWidth: 'calc(100vw - 32px)' }}
      >
        <div className="modal-header">
          <span id="first-use-title" className="modal-title">{t('onboarding.title')}</span>
        </div>
        <div className="modal-body">
          <p style={{ margin: '0 0 16px', color: 'var(--muted)', fontSize: 'calc(13px * var(--font-scale))' }}>
            {t('onboarding.intro')}
          </p>
          <label className="field-label" htmlFor="first-use-name">{t('settings.userName')}</label>
          <Input
            id="first-use-name"
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && draft.trim() && !loading) void startGuide()
            }}
            placeholder={t('settings.userNamePlaceholder')}
            autoFocus
            maxLength={80}
          />
          <div style={{ marginTop: 6, color: 'var(--meta)', fontSize: 'calc(11px * var(--font-scale))' }}>
            {t('onboarding.nameHint')}
          </div>
          {error && (
            <div role="status" style={{ marginTop: 8, color: 'var(--danger)', fontSize: 'calc(11px * var(--font-scale))' }}>
              {localizeErrorDisplay(error)}
            </div>
          )}
        </div>
        <div className="modal-footer">
          <Button variant="ghost" disabled={loading || !draft.trim()} onClick={() => void skipGuide()}>
            {t('onboarding.skipGuide')}
          </Button>
          <Button variant="primary" loading={loading} disabled={!draft.trim()} onClick={() => void startGuide()}>
            {t('onboarding.quickStart')}
          </Button>
        </div>
      </ResizablePanel>
    </div>
  )
}
