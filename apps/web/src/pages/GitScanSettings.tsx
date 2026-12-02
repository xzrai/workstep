import SettingsHelpButton from '../components/SettingsHelpButton'
import { useEffect, useState } from 'react'
import Button from '../components/Button'
import Input from '../components/Input'
import Icon from '../components/Icon'
import { useI18n } from '../i18n'
import './GitScanSettings.css'
import { useUserSettingsStore } from '../stores/userSettingsStore'

export default function GitScanSettings() {
  const { t } = useI18n()
  const { gitScanDepth, loaded, loading, error: loadError, load, saveGitScanDepth } = useUserSettingsStore()
  const [draft, setDraft] = useState(String(gitScanDepth))
  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => { void load() }, [load])
  useEffect(() => { setDraft(String(gitScanDepth)) }, [gitScanDepth])
  const depth = Number(draft)
  const valid = /^\d+$/.test(draft) && Number.isSafeInteger(depth) && depth >= 0
  const disabled = !loaded || loading || !!loadError || saving
  const change = (value: string) => { setDraft(value); setSaved(false); setError('') }
  async function save() {
    if (!valid || disabled || depth === gitScanDepth) return
    setSaving(true)
    setSaved(false)
    setError('')
    try {
      await saveGitScanDepth(depth)
      setSaved(true)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : t('gitSettings.saveFailed'))
    } finally { setSaving(false) }
  }
  return <section className="git-scan-settings">
    <h1>{t('gitSettings.title')}<SettingsHelpButton section="git" /></h1>
    <p className="git-scan-intro">{t('gitSettings.intro')}</p>
    <div className="git-scan-card"><label htmlFor="git-scan-depth">{t('gitSettings.depth')}</label>
    <p id="git-scan-hint" className="git-scan-hint">{t('gitSettings.depthHint')}</p>
    <div className="git-scan-controls">
      <Input id="git-scan-depth" type="number" min={0} step={1} inputMode="numeric" value={draft} disabled={disabled} aria-describedby="git-scan-hint" aria-invalid={!valid} className="git-scan-depth-input" onChange={event => change(event.target.value)} onKeyDown={event => { if (event.key === 'Enter') void save() }} />
      <span className="git-scan-levels">{t('gitSettings.levels')}</span>
      <div className="git-scan-actions">
      <Button variant="primary" loading={saving} disabled={disabled || !valid || depth === gitScanDepth} onClick={() => void save()}>{t('common.save')}</Button>
      <Button variant="ghost" disabled={disabled || draft === '5'} onClick={() => change('5')}>{t('gitSettings.reset')}</Button>
      </div>
      {loading && <Icon name="loader-circle" className="git-settings-spinner" size={16} />}
    </div>
    {!valid && <p role="alert" className="git-scan-error">{t('gitSettings.invalid')}</p>}
    {(error || loadError) && <div role="alert" className="git-scan-error">{error || loadError}{loadError && <Button variant="ghost" onClick={() => void load(true)}>{t('common.retry')}</Button>}</div>}
    {saved && <p role="status" className="git-scan-saved">{t('gitSettings.saved')}</p>}
    </div><div className="git-scan-card git-scan-example">
      <strong>{t('gitSettings.example')}</strong>
      <pre>{t('gitSettings.exampleTree')}</pre>
      <p className="git-scan-hint">{t('gitSettings.worktreeHint')}</p>
    </div>
  </section>
}
