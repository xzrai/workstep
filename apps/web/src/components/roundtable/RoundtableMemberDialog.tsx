import type { MemberAppearance } from './roundtableAvatars'
import RoundtableAppearancePicker from './RoundtableAppearancePicker'
import { useId, useState } from 'react'
import type { RoundtableMember } from '../../api/roundtable'
import { useI18n } from '../../i18n'
import Button from '../Button'
import ConfirmDialog from '../ConfirmDialog'
import Icon from '../Icon'
import MarkdownEditor from '../MarkdownEditor'
import { roundtableRoleDescription } from './RoundtableAvatar'
import MarkdownMessage from '../MarkdownMessage'
import Field from '../Field'
import Input from '../Input'
import RoundtableRoleLoader from './RoundtableRoleLoader'
import RoundtableModelSummary from './RoundtableModelSummary'

export default function RoundtableMemberDialog({
  member, projectId, canConfigure, saving, onSave, onReset, onClose, onMention, onModelSettings, modelSettingsDisabled, onDelete, otherNames = [],
}: {
  member: RoundtableMember
  projectId?: string
  canConfigure: boolean
  saving: boolean
  onSave: (member: RoundtableMember, changes: Pick<RoundtableMember, 'prompt' | 'enabled'> & Partial<Pick<RoundtableMember, 'name' | 'avatar_shape' | 'avatar_color'>>) => Promise<boolean>
  onReset: (member: RoundtableMember) => void
  onClose: () => void
  onMention?: () => void
  onModelSettings?: () => void
  modelSettingsDisabled?: boolean
  onDelete?: () => Promise<boolean>
  otherNames?: string[]
}) {
  const { t } = useI18n()
  const promptId = useId()
  const nameId = useId()
  // Keep the revision seen at edit start so a concurrent edit is rejected by the server.
  const [original, setOriginal] = useState(member)
  const [appearance, setAppearance] = useState<MemberAppearance>(() => ({ avatar_shape: member.avatar_shape, avatar_color: member.avatar_color }))
  const [prompt, setPrompt] = useState(member.prompt)
  const [name, setName] = useState(member.name)
  const [enabled, setEnabled] = useState(member.enabled !== false)
  const [afterDiscard, setAfterDiscard] = useState<(() => void) | null>(null)
  const [deleteOpen, setDeleteOpen] = useState(false)
  const dirty = appearance.avatar_shape !== original.avatar_shape || appearance.avatar_color !== original.avatar_color || name.trim() !== original.name || prompt !== original.prompt || enabled !== (original.enabled !== false)
  const duplicateName = otherNames.some(item => item.toLocaleLowerCase() === name.trim().toLocaleLowerCase())
  const leave = (action: () => void) => {
    if (!saving) {
      if (dirty) setAfterDiscard(() => action)
      else action()
    }
  }
  const save = () => { void onSave(original, { prompt, enabled, ...appearance, ...(member.role !== 'host' ? { name: name.trim() } : {}) })
    .then(saved => { if (saved) onClose() }) }

  return <>
    <ConfirmDialog open title={member.name} width={680} hideFooter={!canConfigure} showClose
      message={roundtableRoleDescription(member.role, member.name)}
      confirmText={t('common.save')} loading={saving} confirmDisabled={!dirty || !name.trim() || duplicateName}
      onConfirm={save}
      footer={canConfigure ? <div className="roundtable-member-footer">
        {member.can_delete && !member.has_spoken && onDelete && <Button variant="danger" disabled={saving}
          aria-label={t('roundtable.deleteMember')} onClick={() => setDeleteOpen(true)}>{t('common.delete')}</Button>}
        <div className="roundtable-member-footer-actions">
          <Button variant="ghost" disabled={saving} onClick={() => leave(onClose)}>{t('common.cancel')}</Button>
          <Button variant="primary" loading={saving} disabled={!dirty || !name.trim() || duplicateName} onClick={save}>{t('common.save')}</Button>
        </div>
      </div> : undefined}
      onCancel={() => leave(onClose)}>
      <div className="roundtable-member-form">
        {canConfigure ? <>
          <RoundtableAppearancePicker value={appearance} onChange={setAppearance} disabled={saving} />
          {member.role !== 'host' && <Field label={t('roundtable.memberName')} htmlFor={nameId} required error={duplicateName ? t('roundtable.duplicateMemberName') : undefined}>
            <Input id={nameId} maxLength={40} value={name} disabled={saving} onChange={event => setName(event.target.value)} />
          </Field>}
          <div className="roundtable-prompt-heading">
            <label htmlFor={promptId}>{t('roundtable.rolePrompt')}</label>
            <RoundtableRoleLoader key={original.version} value={{ name, prompt }} disabled={saving} rename={member.role !== 'host'}
              onChange={value => { setName(value.name); setPrompt(value.prompt) }} />
          </div>
          <MarkdownEditor id={promptId} value={prompt} onChange={setPrompt} projectId={projectId}
            allowAttachments={false} maxLength={200000} disabled={saving} minHeight={180} maxHeight="45vh" />
        </> : member.prompt && <>
          <strong>{t('roundtable.rolePrompt')}</strong>
          <MarkdownMessage content={member.prompt} projectId={projectId} />
        </>}
        {(canConfigure || onMention) && <div className="roundtable-member-tools">
          {canConfigure && <div className="roundtable-member-enabled">
            <button type="button" className="settings-switch" role="switch" aria-label={t('roundtable.enabled')}
              aria-checked={enabled} disabled={saving} onClick={() => setEnabled(!enabled)}>
              <span className="settings-switch-thumb" />
            </button>
            <span>{t('roundtable.enabled')}</span>
          </div>}
          {canConfigure && member.version !== original.version && <Button size="sm" onClick={() => { setAppearance({ avatar_shape: member.avatar_shape, avatar_color: member.avatar_color }); setOriginal(member); setName(member.name); setPrompt(member.prompt); setEnabled(member.enabled !== false) }}>
            {t('roundtable.reloadSettings')}
          </Button>}
          {canConfigure && <Button size="sm" disabled={dirty || saving} onClick={() => onReset(member)}>{t('roundtable.resetMember')}</Button>}
          {onMention && <Button size="sm" disabled={saving} onClick={() => leave(onMention)}>
            <Icon name="at-sign" size={14} />{t('roundtable.mention')}
          </Button>}
          {onModelSettings && <div className="roundtable-member-model">
            <RoundtableModelSummary engine={member.engine} model={member.model} />
            <button type="button" className="roundtable-model-settings-link" disabled={modelSettingsDisabled || saving} onClick={() => leave(onModelSettings)}>
              {t('roundtable.modelSettings')}
            </button>
          </div>}
        </div>}
      </div>
    </ConfirmDialog>
    {afterDiscard && <ConfirmDialog open zIndex={2001} title={t('roundtable.discardChanges')}
      confirmText={t('roundtable.discard')} onConfirm={afterDiscard} onCancel={() => setAfterDiscard(null)} />}
    {deleteOpen && onDelete && <ConfirmDialog open zIndex={2001} title={t('roundtable.deleteMember')}
      message={member.name} danger confirmText={t('roundtable.deleteMember')} loading={saving}
      onConfirm={() => { void onDelete().then(deleted => { if (deleted) onClose(); else setDeleteOpen(false) }) }}
      onCancel={() => { if (!saving) setDeleteOpen(false) }} />}
  </>
}
