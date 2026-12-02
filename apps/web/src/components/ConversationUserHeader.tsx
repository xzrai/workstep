import { formatConversationDateTime, type DateTimeValue } from '../utils/datetime'
import MarqueeText from './MarqueeText'

export function ConversationTargetTag({ label, title, tone }: {
  label: string
  title?: string
  tone?: 'coordinator' | 'insert'
}) {
  return <span title={title} className={`task-message-target-tag${tone ? ` task-message-target-tag--${tone}` : ''}`}>
    {label}
  </span>
}

export default function ConversationUserHeader({ sender, authorName, ownMessage, timestamp, locale, target }: {
  sender: string
  authorName?: string | null
  ownMessage: boolean
  timestamp: DateTimeValue
  locale: string
  target: Parameters<typeof ConversationTargetTag>[0]
}) {
  return <>
    <ConversationTargetTag {...target} />
    <MarqueeText text={ownMessage ? authorName?.trim() || sender : sender}
      className={`user-sender-marquee${ownMessage ? ' chat-message-sender-mobile' : ''}`} />
    {formatConversationDateTime(timestamp, Date.now(), locale)}
  </>
}
