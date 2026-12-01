import { useState } from 'react'
import type { RoundtableMember } from '../../api/roundtable'
import { useI18n } from '../../i18n'
import Button from '../Button'
import ConfirmDialog from '../ConfirmDialog'
import Textarea from '../Textarea'

export default function RoundtableMemberDialog({
  member, canConfigure, saving, onSave, onReset, onClose,
}: {
  member: RoundtableMember
  canConfigure: boolean
  saving: boolean
  onSave: (member: RoundtableMember, prompt: string) => Promise<boolean>
  onReset: (member: RoundtableMember) => void
  onClose: () => void
}) {
  const { t } = useI18n()
  // Keep the revision seen at edit start so a concurrent edit is rejected by the server.
  const [original, setOriginal] = useState(member)
  const [prompt, setPrompt] = useState(member.prompt)
  const [discard, setDiscard] = useState(false)
  const dirty = prompt !== original.prompt
  const close = () => {
    if (!saving) {
      if (dirty) setDiscard(true)
      else onClose()
    }
  }

  return <>
    <ConfirmDialog open title={member.name} noConfirm={!canConfigure} showClose
      confirmText={t('common.save')} loading={saving} confirmDisabled={!dirty}
      onConfirm={() => { void onSave(original, prompt).then(saved => { if (saved) onClose() }) }}
      onCancel={close}>
      <div className="roundtable-member-form">
        <label>{t('roundtable.rolePrompt')}
          <Textarea rows={6} value={prompt} readOnly={!canConfigure} onChange={event => setPrompt(event.target.value)} />
        </label>
        {canConfigure && <div className="roundtable-member-tools">
          {member.version !== original.version && <Button size="sm" onClick={() => { setOriginal(member); setPrompt(member.prompt) }}>
            {t('roundtable.reloadSettings')}
          </Button>}
          <Button size="sm" disabled={dirty || saving} onClick={() => onReset(member)}>{t('roundtable.resetMember')}</Button>
        </div>}
      </div>
    </ConfirmDialog>
    {discard && <ConfirmDialog open zIndex={2001} title={t('roundtable.discardChanges')}
      confirmText={t('roundtable.discard')} onConfirm={onClose} onCancel={() => setDiscard(false)} />}
  </>
}
