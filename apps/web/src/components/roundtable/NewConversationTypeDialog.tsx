import { useId } from 'react'
import type { ChatSessionKind } from '../../api/client'
import { useI18n } from '../../i18n'
import Button from '../Button'
import ConfirmDialog from '../ConfirmDialog'
import Icon from '../Icon'
import './RoundtableChat.css'

export default function NewConversationTypeDialog({ onSelect, onClose }: {
  onSelect: (kind: ChatSessionKind) => void
  onClose: () => void
}) {
  const { t } = useI18n()
  const description = useId()
  return <ConfirmDialog open title={t('chatSession.newSession')} showClose hideFooter width={440} className="roundtable-create-dialog"
    onConfirm={() => undefined} onCancel={onClose}>
    <div className="roundtable-create-choices">
      <Button autoFocus type="button" aria-label={t('roundtable.ordinary')} aria-describedby={`${description}-ordinary`} onClick={() => onSelect('ordinary')}>
        <span className="roundtable-choice-icon"><Icon name="message-circle" size={20} /></span>
        <span className="roundtable-choice-copy"><strong>{t('roundtable.ordinary')}</strong><small id={`${description}-ordinary`}>{t('roundtable.ordinaryDescription')}</small></span>
        <Icon name="chevron-right" />
      </Button>
      <Button type="button" aria-label={t('roundtable.title')} aria-describedby={`${description}-table`} onClick={() => onSelect('roundtable')}>
        <span className="roundtable-choice-icon roundtable-choice-icon--table"><Icon name="messages-square" size={20} /></span>
        <span className="roundtable-choice-copy"><strong>{t('roundtable.title')}</strong><small id={`${description}-table`}>{t('roundtable.roundtableDescription')}</small></span>
        <Icon name="chevron-right" />
      </Button>
    </div>
  </ConfirmDialog>
}
