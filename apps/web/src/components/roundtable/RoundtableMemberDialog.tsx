import { useId, useState } from 'react'
import type { RoundtableMember } from '../../api/roundtable'
import { useI18n } from '../../i18n'
import Button from '../Button'
import ConfirmDialog from '../ConfirmDialog'
import Icon from '../Icon'
import MarkdownEditor from '../MarkdownEditor'
import { roundtableRoleDescription } from './RoundtableAvatar'
import MarkdownMessage from '../MarkdownMessage'

export default function RoundtableMemberDialog({
  member, projectId, canConfigure, saving, onSave, onReset, onClose, onMention, onModelSettings, modelSettingsDisabled,
}: {
  member: RoundtableMember
  projectId?: string
  canConfigure: boolean
  saving: boolean
  onSave: (member: RoundtableMember, prompt: string) => Promise<boolean>
  onReset: (member: RoundtableMember) => void
  onClose: () => void
  onMention?: () => void
  onModelSettings?: () => void
  modelSettingsDisabled?: boolean
}) {
  const { t } = useI18n()
  const promptId = useId()
  // Keep the revision seen at edit start so a concurrent edit is rejected by the server.
  const [original, setOriginal] = useState(member)
  const [prompt, setPrompt] = useState(member.prompt)
  const [afterDiscard, setAfterDiscard] = useState<(() => void) | null>(null)
  const dirty = prompt !== original.prompt
  const leave = (action: () => void) => {
    if (!saving) {
      if (dirty) setAfterDiscard(() => action)
      else action()
    }
  }

  return <>
    <ConfirmDialog open title={member.name} width={680} hideFooter={!canConfigure} showClose
      message={roundtableRoleDescription(member.role, member.name)}
      confirmText={t('common.save')} loading={saving} confirmDisabled={!dirty}
      onConfirm={() => { void onSave(original, prompt).then(saved => { if (saved) onClose() }) }}
      onCancel={() => leave(onClose)}>
      <div className="roundtable-member-form">
        {canConfigure ? <>
          <label htmlFor={promptId}>{t('roundtable.rolePrompt')}</label>
          <MarkdownEditor id={promptId} value={prompt} onChange={setPrompt} projectId={projectId}
            allowAttachments={false} maxLength={1000} disabled={saving} minHeight={180} maxHeight="45vh" />
        </> : member.prompt && <>
          <strong>{t('roundtable.rolePrompt')}</strong>
          <MarkdownMessage content={member.prompt} projectId={projectId} />
        </>}
        {(canConfigure || onMention) && <div className="roundtable-member-tools">
          {canConfigure && member.version !== original.version && <Button size="sm" onClick={() => { setOriginal(member); setPrompt(member.prompt) }}>
            {t('roundtable.reloadSettings')}
          </Button>}
          {canConfigure && <Button size="sm" disabled={dirty || saving} onClick={() => onReset(member)}>{t('roundtable.resetMember')}</Button>}
          {onMention && <Button size="sm" disabled={saving} onClick={() => leave(onMention)}>
            <Icon name="at-sign" size={14} />{t('roundtable.mention')}
          </Button>}
          {onModelSettings && <Button size="sm" disabled={modelSettingsDisabled || saving} onClick={() => leave(onModelSettings)}>
            {t('roundtable.modelSettings')}
          </Button>}
        </div>}
      </div>
    </ConfirmDialog>
    {afterDiscard && <ConfirmDialog open zIndex={2001} title={t('roundtable.discardChanges')}
      confirmText={t('roundtable.discard')} onConfirm={afterDiscard} onCancel={() => setAfterDiscard(null)} />}
  </>
}
