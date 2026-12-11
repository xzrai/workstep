import { useGitApi, useGitActionAllowed } from './GitApiContext'
import { useEffect, useState } from 'react'
import { type GitMergeRule } from '../../api/git'
import { useI18n, localizeErrorDisplay } from '../../i18n'
import Button from '../Button'
import Icon from '../Icon'

const MAX_RULES = 50

export default function GitMergeRulesSettings({ id }: { id: string }) {
  const gitApi = useGitApi()
  const can = useGitActionAllowed()
  const canConfig = can('config')
  const { t } = useI18n()
  const [rules, setRules] = useState<GitMergeRule[]>([])
  const [saved, setSaved] = useState<GitMergeRule[]>([])
  const [loaded, setLoaded] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const dirty = JSON.stringify(rules) !== JSON.stringify(saved)
  useEffect(() => {
    if (!canConfig) return
    let current = true
    setError(''); setNotice(''); setLoaded(false)
    gitApi.mergeRules(id).then(response => {
      if (!current) return
      const next = Array.isArray(response.rules) ? response.rules : []
      setRules(next); setSaved(next); setLoaded(true)
    }).catch(reason => { if (current) setError(reason instanceof Error ? reason.message : String(reason)) })
    return () => { current = false }
  }, [id, gitApi, canConfig])
  function update(index: number, field: 'source' | 'target', value: string) {
    setRules(current => current.map((rule, i) => i === index ? { ...rule, [field]: value } : rule))
    setNotice('')
  }
  async function save() {
    if (!canConfig || busy || !dirty) return
    setBusy(true); setError(''); setNotice('')
    try {
      const response = await gitApi.setMergeRules(id, rules.map(rule => ({ source: rule.source.trim(), target: rule.target.trim() })))
      const next = Array.isArray(response.rules) ? response.rules : []
      setRules(next); setSaved(next); setNotice(t('git.mergeRulesSaved'))
    }
    catch (reason) { setError(reason instanceof Error ? reason.message : String(reason)) }
    finally { setBusy(false) }
  }
  if (!canConfig) return null
  return <section className="git-repository-settings">
    <h2>{t('git.mergeRulesTitle')}</h2>
    <p>{t('git.mergeRulesHint')}</p>
    {!!rules.length && <div className="git-repository-settings__rows">{rules.map((rule, index) =>
      <div key={index} className="git-repository-settings__row">
        <label>{t('git.mergeRuleSource')}<input name={`gitMergeRuleSource${index}`} value={rule.source} placeholder="dev" onChange={event => update(index, 'source', event.target.value)} /></label>
        <Icon name="arrow-right" className="git-repository-settings__arrow" size={14} />
        <label>{t('git.mergeRuleTarget')}<input name={`gitMergeRuleTarget${index}`} value={rule.target} placeholder="feature/*" onChange={event => update(index, 'target', event.target.value)} /></label>
        <Button variant="icon" aria-label={t('git.mergeRuleRemove')} disabled={busy} onClick={() => { setRules(current => current.filter((_, i) => i !== index)); setNotice('') }}><Icon name="x" size={13} /></Button>
      </div>)}</div>}
    <div className="git-repository-settings__actions">
      <Button disabled={busy || rules.length >= MAX_RULES} onClick={() => { setRules(current => [...current, { source: '', target: '' }]); setNotice('') }}>{t('git.mergeRuleAdd')}</Button>
      <Button variant="primary" loading={busy} disabled={!loaded || busy || !dirty} onClick={() => void save()}>{t('common.save')}</Button>
    </div>
    {rules.length >= MAX_RULES && <small>{t('git.mergeRulesLimit', { count: MAX_RULES })}</small>}
    {error && <p role="alert" className="git-danger">{localizeErrorDisplay(error)}</p>}{notice && <p role="status">{notice}</p>}
  </section>
}