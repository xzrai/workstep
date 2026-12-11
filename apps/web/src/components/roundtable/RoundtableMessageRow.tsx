import RoundtableShapeAvatar from './RoundtableShapeAvatar'
import type { MemberAppearance } from './roundtableAvatars'
import { resolveRobotAvatarState } from '../../utils/robotAvatarState'
import { memo } from 'react'
import { useI18n } from '../../i18n'
import type { AssistantChatMessage } from '../../stores/assistantStore'
import { compactAvatarText, displayUserDetail } from '../../utils/actorDisplay'
import { a2uiActionMessageParams, stripA2uiBlocks } from '../../utils/a2ui'
import type { FileChangesQuery } from '../../utils/messageFileChanges'
import ChatMessageBubble from '../ChatMessageBubble'
import { CUSTOM, customValue, isCustom } from '../../utils/agui'
import ConversationUserHeader from '../ConversationUserHeader'
import Icon from '../Icon'
import MessageMetaBar from '../MessageMetaBar'
import MessageResponseFooter, { usageFromEvents } from '../MessageResponseFooter'
import { roundtableRole } from './RoundtableAvatar'
import { roundtableMessageTimestamp } from './roundtableMessageOrder'

const EMPTY_EVENTS: NonNullable<AssistantChatMessage['events']> = []

export default memo(function RoundtableMessageRow({
  message, sender, recipient, coordinatorTarget, locale, projectId, sessionId, memberRole, appearance, compact, stale, replyFormatError,
  loadMessageEvents, onViewPrompt, onSendToInput, onLocate,
  onInteractionRespond, onMemberReply, onRecover, recovering,
}: {
  message: AssistantChatMessage
  sender: string
  recipient?: string
  coordinatorTarget: boolean
  locale: string
  projectId: string
  sessionId: string
  appearance?: MemberAppearance
  memberRole?: string
  compact: boolean
  replyFormatError?: boolean
  stale: boolean
  onLocate: (id: string) => void
  loadMessageEvents: (messageId: string, query?: FileChangesQuery) => Promise<unknown>
  onViewPrompt: (prompt: string) => void
  onSendToInput?: (content: string) => void
  onInteractionRespond?: (interactionId: string, response: Record<string, unknown>) => Promise<void>
  onMemberReply?: (content: string, authorId?: string) => Promise<boolean>
  onRecover?: (id: string, roundId?: string | null) => void
  recovering?: boolean
}) {
  const { t } = useI18n()
  const user = message.role === 'user'
  const events = message.events ?? EMPTY_EVENTS
  const submitReply = onMemberReply ? (content: string) => onMemberReply(content, message.author_id) : undefined
  const recover = onRecover ? () => onRecover(message.id, message.round_id) : undefined
  const status = message.status === 'error' ? 'failed' : message.status === 'stopped' ? 'stopped' : undefined
  const replacementId = status === 'stopped' && message.replacement_message_id
  const running = message.status === 'running'
  const initials = compact ? compactAvatarText(sender, user ? message.author_name : null)
    : memberRole === 'host' && !user ? t('aiFlow.agentInitials') : sender.slice(0, 2)
  const target = {
    label: coordinatorTarget ? t('taskDetail.coordinatorTag') : `@${recipient}`,
    title: coordinatorTarget ? t('taskDetail.sendToCoordinatorTitle') : undefined,
    tone: coordinatorTarget ? 'coordinator' as const : undefined,
  }
  const sourceName = (source: { agent_id: string | null; name: string }) =>
    source.agent_id === 'host' ? t('roundtable.coordinator') : source.name || t('aiFlow.historicalUser')
  const replies = new Map<string, { agent_id: string | null; name: string; message_id?: string | null }>()
  const seenMessages = new Set<string>()
  const references = message.references ?? []
  const dispatch = message.dispatch
  const sources = dispatch && !references.some(ref => ref.message_id === dispatch.message_id)
    ? [dispatch, ...references] : references
  for (const ref of sources) {
    if (ref.message_id === message.id || (ref.agent_id && ref.agent_id === message.author_id)) continue
    if (ref.message_id) {
      if (seenMessages.has(ref.message_id)) continue
      seenMessages.add(ref.message_id)
    }
    const key = ref.agent_id ? `member:${ref.agent_id}` : `user:${ref.name}`
    if (ref.message_id || !replies.has(key)) replies.set(key, ref)
  }
  const mention = !user && message.target_agent_id && message.target_agent_id !== message.dispatch?.agent_id && recipient
  return <ChatMessageBubble
    rootProps={{ tabIndex: -1, 'data-message-id': message.id, 'data-roundtable-message': true,
      'data-role': user ? 'user' : roundtableRole(memberRole, sender) }}
    role={message.role}
    sender={sender}
    senderTitle={user ? displayUserDetail(message.author_name, message.author_device_name,
      t('aiFlow.historicalUser'), message.author_username) : undefined}
    initials={!user && appearance ? <RoundtableShapeAvatar appearance={appearance} state={resolveRobotAvatarState({ streaming: running, status, content: message.content, events })} /> : initials}
    color={!user && appearance ? 'transparent' : user ? 'var(--accent)' : memberRole && memberRole !== 'host'
      ? 'var(--roundtable-role-color, var(--ai-assistant))' : 'var(--ai-assistant)'}
    content={message.content}
    projectId={projectId}
    events={events}
    eventDetail={message.event_detail}
    streaming={running}
    showLoading={running}
    status={status}
    onLoadEventDetails={message.event_detail?.available ? query => loadMessageEvents(message.id, query) : undefined}
    onSendToInput={user ? onSendToInput : undefined}
    onAsyncQuestionSubmit={submitReply}
    onInterruptedQuestionSubmit={status === 'stopped' ? submitReply : undefined}
    onA2uiAction={submitReply ? action => { void submitReply(t('taskDetail.a2uiActionMessage', a2uiActionMessageParams(action))) } : undefined}
    a2uiMessages={events.filter(event => isCustom(event, CUSTOM.a2ui)).map(customValue)}
    onInteractionRespond={onInteractionRespond}
    header={user ? <ConversationUserHeader sender={sender} authorName={message.author_name}
      ownMessage={sender === t('aiFlow.me')} locale={locale} timestamp={message.created_at} target={target} />
      : <><div className="roundtable-message-sender" title={sender}>{sender}</div><MessageMetaBar
        createdAt={message.created_at}
        startedAt={message.started_at}
        endedAt={message.ended_at}
        timestamp={roundtableMessageTimestamp(message)}
        running={running}
        status={status}
        onRetryFailedMessage={status === 'failed' ? recover : undefined}
        retryingFailedMessage={recovering}
        onRestartStoppedMessage={status === 'stopped' ? recover : undefined}
        restartingStoppedMessage={recovering}
        events={events}
        eventSummary={message.event_summary}
        eventDetail={message.event_detail}
        onLoadEventDetails={message.event_detail?.available ? () => void loadMessageEvents(message.id) : undefined}
        prompt={message.prompt}
        onViewPrompt={onViewPrompt}
        sessionId={sessionId}
        messageId={message.id}
        projectId={projectId}
      />
        {replacementId && <div className="roundtable-reference-links">
          <button type="button" className="chat-message-action chat-message-action--reference roundtable-reference-link"
            onClick={() => onLocate(replacementId)}>{t('roundtable.reassignedMessage')}<Icon name="arrow-right" size={12} /></button>
        </div>}
        {!!(replies.size || mention) && <div className="roundtable-message-relations">
          {!!replies.size && <div className="roundtable-reference-links">
            {[...replies.entries()].map(([key, ref]) => {
              const name = sourceName(ref)
              const label = <><Icon name="quote-circle" size={12} strokeWidth={1.6} /><span>{name}</span></>
              const messageId = ref.message_id
              return messageId
                ? <button className="chat-message-action chat-message-action--reference roundtable-reference-link" key={key} type="button"
                  aria-label={t('roundtable.referenceMessage', { name })} onClick={() => onLocate(messageId)}>{label}</button>
                : <span className="roundtable-reference-link" key={key}>{label}</span>
            })}
          </div>}
          {mention && <div className="roundtable-message-mention">@{mention}</div>}
        </div>}
      </>}
    footer={!user && <>
      {!!message.assignments?.length && <dl className="roundtable-message-assignments" aria-label={t('roundtable.assignments')}>
        {message.assignments.map(item => <div key={item.agent_id ?? item.name}>
          <dt className="roundtable-message-mention">@{sourceName({ name: item.name, agent_id: item.agent_id ?? null })}</dt><dd>{item.task}</dd>
        </div>)}
      </dl>}
      <MessageResponseFooter projectId={projectId} content={stripA2uiBlocks(message.content)}
        events={events} usage={usageFromEvents(events)} eventSummary={message.event_summary}
        engine={message.engine} model={message.model} startedAt={message.started_at || message.created_at}
        endedAt={message.ended_at} running={running} stopped={status === 'stopped'} />
    </>}
  >
    {replyFormatError && <small className="roundtable-muted">{t('roundtable.replyFormatError')}</small>}
    {stale && <small className="roundtable-muted">{t('roundtable.issueChanged')}</small>}
  </ChatMessageBubble>
})
