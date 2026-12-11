import RoundtableAppearancePicker from './RoundtableAppearancePicker'
import { randomAppearance } from './roundtableAvatars'
import { useId, useRef, useState } from 'react'
import type { CoordinatorEngineSummary, ProviderInfo } from '../../api/client'
import { roundtableApi, type RoundtableMember } from '../../api/roundtable'
import { ApiError } from '../../api/transport'
import { useI18n, localizeErrorDisplay } from '../../i18n'
import ConfirmDialog from '../ConfirmDialog'
import CoordinatorConfigBar from '../CoordinatorConfigBar'
import Field from '../Field'
import Input from '../Input'
import MarkdownEditor from '../MarkdownEditor'
import RoundtableRoleLoader from './RoundtableRoleLoader'
import RoundtableModelSummary from './RoundtableModelSummary'

export default function RoundtableCreateMemberDialog({ projectId, sessionId, defaults, memberNames, engines, providers, onCreated, onClose }: {
  projectId: string
  sessionId: string
  defaults: RoundtableMember
  memberNames: string[]
  engines: CoordinatorEngineSummary[]
  providers: ProviderInfo[]
  onCreated: (memberId: string) => void | Promise<void>
  onClose: () => void
}) {
  const { t } = useI18n()
  const nameId = useId()
  const promptId = useId()
  const [appearance, setAppearance] = useState(randomAppearance)
  const [initialAppearance] = useState(appearance)
  const [name, setName] = useState('')
  const [prompt, setPrompt] = useState('')
  const [initial] = useState(() => ({ engine: defaults.engine || 'tau', model: defaults.model || null,
    provider_id: defaults.provider_id || null, fast_model: defaults.fast_model || null, vision_model: defaults.vision_model || null,
    thinking_effort: defaults.thinking_effort || null, service_tier: defaults.service_tier || null }))
  const [settings, setSettings] = useState(initial)
  const [showModels, setShowModels] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [discard, setDiscard] = useState(false)
  const pending = useRef(false)
  const duplicate = memberNames.some(item => item.toLocaleLowerCase() === name.trim().toLocaleLowerCase())
  const dirty = Boolean(appearance !== initialAppearance || name || prompt || JSON.stringify(settings) !== JSON.stringify(initial))
  const change = (patch: Partial<typeof settings>) => { setSettings(current => ({ ...current, ...patch })); setError('') }
  const close = () => { if (!pending.current) { if (dirty) setDiscard(true); else onClose() } }
  const save = async () => {
    if (pending.current || !name.trim() || duplicate) return
    pending.current = true
    setSaving(true)
    setError('')
    try {
      const snapshot = await roundtableApi.createMember(sessionId, projectId, { name: name.trim(), prompt, ...settings, ...appearance })
      const added = snapshot.members.find(member => member.name === name.trim())
      if (added) await onCreated(added.id)
    } catch (reason) {
      setError(reason instanceof ApiError && reason.rawMessage === 'Roundtable member name already exists'
        ? t('roundtable.duplicateMemberName') : reason instanceof Error ? reason.message : t('roundtable.actionFailed'))
    } finally {
      pending.current = false
      setSaving(false)
    }
  }
  return <>
    <ConfirmDialog open title={t('roundtable.addMember')} width={680} showClose
      confirmText={t('common.add')} confirmDisabled={!name.trim() || duplicate || !settings.engine}
      loading={saving} onConfirm={() => void save()} onCancel={close}>
      <div className="roundtable-member-form">
        <RoundtableAppearancePicker value={appearance} onChange={setAppearance} disabled={saving} />
        <Field label={t('roundtable.memberName')} htmlFor={nameId} required error={duplicate ? t('roundtable.duplicateMemberName') : undefined}>
          <Input id={nameId} maxLength={40} value={name} disabled={saving} autoFocus onChange={event => { setName(event.target.value); setError('') }} />
        </Field>
        <div className="roundtable-prompt-heading">
          <label htmlFor={promptId}>{t('roundtable.rolePrompt')}</label>
          <RoundtableRoleLoader value={{ name, prompt }} disabled={saving} onChange={value => { setName(value.name); setPrompt(value.prompt); setError('') }} />
        </div>
        <MarkdownEditor id={promptId} value={prompt} onChange={setPrompt} projectId={projectId} allowAttachments={false}
          maxLength={200000} disabled={saving} minHeight={180} maxHeight="35vh" />
        <div className="roundtable-member-tools">
          <div className="roundtable-member-model">
            <RoundtableModelSummary engine={settings.engine} model={settings.model} />
            <button type="button" className="roundtable-model-settings-link" disabled={saving} aria-expanded={showModels}
              onClick={() => setShowModels(value => !value)}>{t('roundtable.modelSettings')}</button>
          </div>
        </div>
        {showModels && <CoordinatorConfigBar projectId={projectId} engines={engines} providers={providers} variant="menu"
          engine={settings.engine} defaultEngine={initial.engine} allowDefault={false} model={settings.model || ''}
          providerId={settings.provider_id || ''} fastModel={settings.fast_model || ''} visionModel={settings.vision_model || ''}
          thinkingEffort={settings.thinking_effort || ''} serviceTier={settings.service_tier || ''} disabled={saving}
          onEngineChange={engine => change({ engine, model: null, provider_id: null, fast_model: null, vision_model: null, thinking_effort: null, service_tier: null })}
          onModelChange={model => change({ model: model || null })} onProviderChange={value => change({ provider_id: value || null })}
          onFastModelChange={value => change({ fast_model: value || null })} onVisionModelChange={value => change({ vision_model: value || null })}
          onThinkingEffortChange={value => change({ thinking_effort: value || null })} onServiceTierChange={value => change({ service_tier: value || null })} showVision />}
        {error && <div role="alert" className="roundtable-member-error">{localizeErrorDisplay(error)}</div>}
      </div>
    </ConfirmDialog>
    {discard && <ConfirmDialog open zIndex={2001} title={t('roundtable.discardChanges')} confirmText={t('roundtable.discard')}
      onConfirm={onClose} onCancel={() => setDiscard(false)} />}
  </>
}
