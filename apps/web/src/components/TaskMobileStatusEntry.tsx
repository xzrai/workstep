import Icon from './Icon'
import { useI18n } from '../i18n'
import './TaskMobileStatusEntry.css'

/** Compact navigation to a task's manual action, shared across mobile tabs. */
export default function TaskMobileStatusEntry({ kind, onClick }: {
  kind: 'start' | 'review'
  onClick: () => void
}) {
  const { t } = useI18n()
  return <button type="button" className={`task-mobile-status-entry ${kind === 'start' ? 'mobile-manual-start-entry' : 'mobile-review-entry'}`} onClick={onClick}>
    <Icon name={kind === 'start' ? 'play' : 'shield'} size={18}/>
    {t(kind === 'start' ? 'status.awaiting_start' : 'status.awaiting_review')}
    <Icon name="chevron-right" size={16}/>
  </button>
}
