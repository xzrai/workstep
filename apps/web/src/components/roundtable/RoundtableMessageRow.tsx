import { memo } from 'react'
import { useI18n } from '../../i18n'
import type { AssistantChatMessage } from '../../stores/assistantStore'
import { formatConversationDateTime, formatExecutionClock } from '../../utils/datetime'
import Button from '../Button'
import Icon from '../Icon'
import MarkdownMessage from '../MarkdownMessage'
import MessageIdPopover from '../MessageIdPopover'
import RoundtableAvatar from './RoundtableAvatar'

export default memo(function RoundtableMessageRow({
  message, sender, recipient, locale, projectId, sessionId, memberRole, stale, onPlan,
}: {
  message: AssistantChatMessage
  sender: string
  recipient?: string
  locale: string
  projectId: string
  sessionId: string
  memberRole?: string
  stale: boolean
  onPlan?: () => void
}) {
  const { t } = useI18n()
  const user = message.role === 'user'
  const dispatch = !user && !!recipient
  const clock = formatExecutionClock(message.created_at).slice(0, 5)
  const fullTime = formatConversationDateTime(message.created_at, Date.now(), locale)
  const mention = recipient && <span className="roundtable-message-mention">@{recipient}</span>
  const author = <strong className="roundtable-message-author">{sender}</strong>
  return <article tabIndex={-1} data-message-id={message.id}
    className={`roundtable-message ${dispatch ? 'roundtable-message-dispatch' : user ? 'roundtable-message-user' : 'roundtable-message-reply'}`}
    title={dispatch && fullTime ? fullTime : undefined}>
    {dispatch ? <Icon name="arrow-right" size={14} /> : <RoundtableAvatar role={user ? 'user' : memberRole} initials={sender.slice(0, 2)} />}
    <div className="roundtable-message-main">
      {!dispatch && <header>
        {author}
        {clock && <time dateTime={message.created_at} title={fullTime}>{clock}</time>}
        <MessageIdPopover iconOnly messageId={message.id} sessionId={sessionId} projectId={projectId} />
      </header>}
      <div className="roundtable-message-body">
        {dispatch && <>{author}{' '}</>}
        {mention && <>{mention}{' '}</>}
        <MarkdownMessage content={message.content} projectId={projectId} plainText={user}
          className="roundtable-message-markdown" />
      </div>
      {stale && <small className="roundtable-muted">{t('roundtable.issueChanged')}</small>}
      {onPlan && <Button size="sm" onClick={onPlan}><Icon name="file" />{t('roundtable.viewPlan')}</Button>}
    </div>
  </article>
})
