import SettingsHelpButton from '../components/SettingsHelpButton'
import { useCallback, useEffect, useState } from 'react'
import Button from '../components/Button'
import Field from '../components/Field'
import Input from '../components/Input'
import RemoteDeviceAccessList from '../components/RemoteDeviceAccessList'
import './RemoteProjectSettings.css'
import {
  remoteProjectApi,
  type RemoteAccessSettings,
  type RemoteDevice,
} from '../api/client'
import { useI18n, localizeErrorDisplay } from '../i18n'

const EMPTY_SETTINGS: RemoteAccessSettings = {
  enabled: false,
  internal_base_url: '',
  external_base_url: '',
  host_id: '',
  access_password_set: false,
}

export default function RemoteProjectSettings() {
  const { t } = useI18n()
  const [settings, setSettings] = useState<RemoteAccessSettings>(EMPTY_SETTINGS)
  const [devices, setDevices] = useState<RemoteDevice[]>([])
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState(false)
  const [error, setError] = useState('')
  const [passwordDraft, setPasswordDraft] = useState('')
  const [passwordSaving, setPasswordSaving] = useState(false)
  const [passwordSaved, setPasswordSaved] = useState(false)

  const refreshDevices = useCallback(async () => {
    try {
      const result = await remoteProjectApi.devices()
      setDevices(result.devices)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : t('settings.remoteLoadFailed'))
    }
  }, [t])

  useEffect(() => {
    let active = true
    void Promise.all([remoteProjectApi.settings(), remoteProjectApi.devices()])
      .then(([remoteSettings, remoteDevices]) => {
        if (!active) return
        setSettings(remoteSettings)
        setDevices(remoteDevices.devices)
      })
      .catch((reason) => {
        if (active) setError(reason instanceof Error ? reason.message : t('settings.remoteLoadFailed'))
      })
      .finally(() => {
        if (active) setLoading(false)
      })

    const timer = window.setInterval(() => { void refreshDevices() }, 2000)
    return () => {
      active = false
      window.clearInterval(timer)
    }
  }, [refreshDevices, t])

  const handleSave = async () => {
    setSaving(true)
    setSaved(false)
    setError('')
    try {
      const result = await remoteProjectApi.updateSettings({
        enabled: settings.enabled,
        internal_base_url: settings.internal_base_url,
        external_base_url: settings.external_base_url,
      })
      setSettings(result)
      setSaved(true)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : t('settings.remoteSaveFailed'))
    } finally {
      setSaving(false)
    }
  }

  const savePassword = async (password: string) => {
    setPasswordSaving(true)
    setPasswordSaved(false)
    setError('')
    try {
      const result = await remoteProjectApi.updateSettings({
        enabled: settings.enabled,
        internal_base_url: settings.internal_base_url,
        external_base_url: settings.external_base_url,
        access_password: password,
      })
      setSettings(result)
      setPasswordDraft('')
      setPasswordSaved(true)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : t('settings.remoteSaveFailed'))
    } finally {
      setPasswordSaving(false)
    }
  }

  const handleDeviceChange = (device: RemoteDevice) => {
    setDevices((current) => current.map((item) => (
      item.project_id === device.project_id && item.device_id === device.device_id
        ? device
        : item
    )))
  }

  return (
    <div className="remote-project-settings">
        <h1>{t('settings.remoteAccessTitle')}<SettingsHelpButton section="remote" /></h1>
        <p className="remote-project-intro">{t('settings.remoteAccessIntro')}</p>
      <section className="remote-project-card">
        <label className="remote-project-toggle">
          <input
            type="checkbox"
            checked={settings.enabled}
            disabled={loading}
            onChange={(event) => {
              setSettings((current) => ({ ...current, enabled: event.target.checked }))
              setSaved(false)
            }}
          />
          {t('settings.remoteAccessEnabled')}
        </label>
        <Field label={t('settings.internalAddress')} help={t('settings.internalAddressHint')}>
          <Input
            value={settings.internal_base_url}
            disabled={loading}
            onChange={(event) => {
              setSettings((current) => ({ ...current, internal_base_url: event.target.value }))
              setSaved(false)
            }}
            placeholder="http://192.168.1.20:8765"
          />
        </Field>
        <Field label={t('settings.externalAddress')}>
          <Input
            value={settings.external_base_url}
            disabled={loading}
            onChange={(event) => {
              setSettings((current) => ({ ...current, external_base_url: event.target.value }))
              setSaved(false)
            }}
            placeholder="https://workstep.example.com"
          />
        </Field>
        <p className="remote-project-note">{t('settings.externalAddressHint')}</p>
        <div className="remote-project-actions">
          <Button variant="primary" loading={saving} disabled={loading} onClick={() => void handleSave()}>
            {t('common.save')}
          </Button>
          {saved && <span role="status" className="remote-project-success">{t('settings.remoteSaved')}</span>}
        </div>
      </section>
      <section className="remote-project-card">
          <h2>{t('settings.accessPassword')}</h2>
          <div className="remote-project-note">
            {settings.access_password_set ? t('settings.accessPasswordSet') : t('settings.accessPasswordUnset')}
          </div>
          <Field help={t('settings.accessPasswordHint')}>
            <div className="remote-project-password-row">
              <Input
                aria-label={t('settings.accessPassword')}
                type="password"
                value={passwordDraft}
                disabled={loading}
                onChange={(event) => {
                  setPasswordDraft(event.target.value)
                  setPasswordSaved(false)
                }}
                onKeyDown={(event) => {
                  if (event.key === 'Enter' && passwordDraft.trim() && !passwordSaving) {
                    void savePassword(passwordDraft)
                  }
                }}
                placeholder={t('settings.accessPasswordPlaceholder')}
                maxLength={200}
              />
              <div className="remote-project-password-actions">
              <Button
                variant="primary"
                loading={passwordSaving}
                disabled={loading || !passwordDraft.trim()}
                onClick={() => void savePassword(passwordDraft)}
              >
                {t('settings.saveAccessPassword')}
              </Button>
              {settings.access_password_set && (
                <Button
                  variant="ghost"
                  disabled={loading || passwordSaving}
                  onClick={() => void savePassword('')}
                >
                  {t('settings.clearAccessPassword')}
                </Button>
              )}
              </div>
            </div>
          </Field>
          {passwordSaved && (
            <div role="status" className="remote-project-success">
              {t('settings.accessPasswordSaved')}
            </div>
          )}
        {error && <div role="status" className="remote-project-error">{localizeErrorDisplay(error)}</div>}
      </section>

      <section className="remote-project-card">
        <div className="remote-project-card-heading">
          <h2>{t('settings.authorizedDevices')}</h2>
          <span className="remote-project-note">
            {t('layout.remoteDevices', { count: devices.filter((device) => device.connected).length })}
          </span>
        </div>
        <RemoteDeviceAccessList
          devices={devices}
          onDeviceChange={handleDeviceChange}
          onError={setError}
        />
      </section>
    </div>
  )
}
