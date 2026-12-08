import { useEffect, useState } from 'react'
import { chatSessionApi, type ChatResponseReviewConfig, type ChatSessionDetail, type CoordinatorEngineSummary, type ProviderInfo } from '../api/client'
import { useI18n, localizeErrorDisplay } from '../i18n'
import { chatExecutionConfigKey, useChatExecutionConfigStore } from '../stores/chatExecutionConfigStore'
import type { AssistantChatMessage } from '../stores/assistantStore'
import type { MessageEventsLoader } from '../utils/messageFileChanges'
import Button from './Button'
import ChatMessageBubble from './ChatMessageBubble'
import ConfirmDialog from './ConfirmDialog'
import CoordinatorConfigBar from './CoordinatorConfigBar'
import Field from './Field'
import Icon from './Icon'
import Input from './Input'
import MarkdownEditor from './MarkdownEditor'
import MessageMetaBar from './MessageMetaBar'
import MessageResponseFooter from './MessageResponseFooter'
import Spinner from './Spinner'
import './ChatResponseReview.css'

const MAX_REVIEW_ROUNDS = 99

export interface ChatResponseReviewControl {
  enabled: boolean
  open: () => void
}

export function useChatResponseReview(projectId: string, sessionId: string | null, allowed: boolean) {
  const key = sessionId ? chatExecutionConfigKey(projectId, sessionId) : ''
  const saved = useChatExecutionConfigStore(state => state.configs[key]?.response_review)
  const [eligible, setEligible] = useState('')
  const [opened, setOpened] = useState('')
  const loaded = (detail: ChatSessionDetail) => {
    setEligible(detail.kind !== 'roundtable' && detail.source !== 'channel' && !detail.lifecycle_protected
      ? chatExecutionConfigKey(detail.project_id, detail.id) : '')
  }
  const control: ChatResponseReviewControl | undefined = allowed && key && eligible === key
    ? { enabled: Boolean(saved?.enabled), open: () => setOpened(key) } : undefined
  return {
    control, loaded, saved, isOpen: Boolean(control && opened === key),
    close: () => setOpened(''),
  }
}

interface DialogProps {
  projectId: string
  sessionId: string
  saved?: ChatResponseReviewConfig
  engines: CoordinatorEngineSummary[]
  providers: ProviderInfo[]
  defaultEngine: string
  defaultProviderId: string
  defaultFastModel: string
  onClose: () => void
}

export function ChatResponseReviewDialog({
  projectId, sessionId, saved, engines, providers, defaultEngine, defaultProviderId, defaultFastModel, onClose,
}: DialogProps) {
  const { t } = useI18n()
  const builtInRequirements = t('chatResponseReview.defaultRequirements')
  const [applied, setApplied] = useState(() => ({
    enabled: false, provider_id: defaultProviderId, model: defaultFastModel, thinking_effort: '', revision: 0,
    ...saved, engine: saved?.engine || defaultEngine, rounds: String(saved?.rounds ?? 0),
    requirements: saved?.requirements.trim() ? saved.requirements : null,
  }))
  const [draft, setDraft] = useState(applied)
  const [projectReviewPrompt, setProjectReviewPrompt] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [validation, setValidation] = useState<'enable' | 'disable' | null>(null)
  useEffect(() => {
    let active = true
    void chatSessionApi.getSystemPrompt(projectId).then(({ review_prompt }) => {
      if (active) setProjectReviewPrompt(review_prompt || '')
    }).catch(() => {
      // Saving retries the read if the requirements are still blank.
    })
    return () => { active = false }
  }, [projectId])
  const unlimited = draft.rounds === '0'
  const count = Number(draft.rounds)
  const roundsValid = /^\d+$/.test(draft.rounds) && Number.isSafeInteger(count)
    && (count <= MAX_REVIEW_ROUNDS || count === Number(applied.rounds))
  const update = (change: Partial<typeof draft>) => setDraft(current => ({ ...current, ...change }))
  function step(delta: number) {
    setDraft(current => {
      const parsed = Number(current.rounds)
      const count = Number.isSafeInteger(parsed) ? Math.max(0, parsed) : 0
      return { ...current, rounds: String(Math.max(0, Math.min(MAX_REVIEW_ROUNDS, count + delta))) }
    })
  }
  async function save(enabled: boolean, close: boolean) {
    if (saving) return
    if (close && JSON.stringify(draft) === JSON.stringify(applied)) {
      onClose()
      return
    }
    setValidation(enabled ? 'enable' : 'disable')
    if (!roundsValid || (enabled && !draft.engine)) return
    setSaving(true)
    setError('')
    try {
      const defaults = draft.requirements?.trim() ? undefined : await chatSessionApi.getSystemPrompt(projectId)
      if (defaults) setProjectReviewPrompt(defaults.review_prompt || '')
      const requirements = defaults
        ? defaults.review_prompt?.trim() || builtInRequirements
        : draft.requirements ?? ''
      const { engine, provider_id, model, thinking_effort, revision } = draft
      const response = await chatSessionApi.updateExecutionConfig(sessionId, projectId, {
        response_review: { enabled, requirements, engine, provider_id, model, thinking_effort, rounds: count, revision },
      })
      useChatExecutionConfigStore.getState().receive(projectId, response)
      if (close) {
        onClose()
      } else if (response.response_review) {
        const { requirements, rounds } = response.response_review
        const next = { ...draft, ...response.response_review, requirements: requirements || null, rounds: String(rounds) }
        setApplied(next)
        setDraft(next)
        setValidation(null)
      }
    } catch (reason) {
      setError(localizeErrorDisplay(reason instanceof Error ? reason.message : String(reason)))
    } finally {
      setSaving(false)
    }
  }
  const close = () => void save(draft.enabled, true)
  return <ConfirmDialog open title={t('chatResponseReview.title')} width={440} showClose
    className="chat-response-review-dialog" onConfirm={close} onCancel={close} footer={
      <div className="chat-response-review-switch">
        <label htmlFor="chat-response-review-enabled">{t('chatResponseReview.enable')}</label>
        <button id="chat-response-review-enabled" className="settings-switch" type="button" role="switch"
          aria-checked={applied.enabled} disabled={saving} onClick={() => void save(!applied.enabled, false)}>
          <span className="settings-switch-thumb"/>
        </button>
      </div>
    }>
    <div className="chat-response-review-form">
      <Field label={t('chatResponseReview.requirements')} htmlFor="chat-response-review-requirements">
        <MarkdownEditor id="chat-response-review-requirements" ariaLabel={t('chatResponseReview.requirements')}
          value={draft.requirements ?? (projectReviewPrompt || builtInRequirements)}
          onChange={requirements => update({ requirements })}
          placeholder=""
          minHeight="var(--chat-response-review-editor-min)"
          maxLength={20000} disabled={saving} allowAttachments={false}/>
      </Field>
      <CoordinatorConfigBar variant="menu" projectId={projectId} engines={engines} providers={providers}
        requireCoordinator={false} allowDefault={false} disabled={saving}
        error={validation === 'enable' && !draft.engine ? t('chatResponseReview.engineRequired') : undefined}
        defaultEngine={defaultEngine} engine={draft.engine} providerId={draft.provider_id} model={draft.model}
        thinkingEffort={draft.thinking_effort} fastModel=""
        onEngineChange={engine => update({ engine, provider_id: '', model: '', thinking_effort: '' })}
        onProviderChange={provider_id => update({ provider_id, model: '', thinking_effort: '' })}
        onModelChange={model => update({ model, thinking_effort: '' })}
        onThinkingEffortChange={thinking_effort => update({ thinking_effort })}/>
      <Field className="chat-response-review-rounds" label={t('chatResponseReview.rounds')} htmlFor="chat-response-review-rounds"
        error={validation && !roundsValid ? t('chatResponseReview.roundsInvalid', { max: MAX_REVIEW_ROUNDS }) : undefined}>
        <div className="chat-response-review-round-controls">
          <Input id="chat-response-review-rounds" className="chat-response-review-round-input"
            type="number" min={0} max={MAX_REVIEW_ROUNDS} step={1} inputMode="numeric"
            value={unlimited ? '' : draft.rounds} placeholder={unlimited ? t('chatResponseReview.unlimited') : undefined}
            aria-valuetext={unlimited ? t('chatResponseReview.unlimited') : undefined} disabled={saving}
            onChange={event => update({ rounds: event.currentTarget.value })}
            onKeyDown={event => {
              if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') return
              event.preventDefault()
              step(event.key === 'ArrowUp' ? 1 : -1)
            }}/>
          <input type="range" className="chat-response-review-slider"
            min={0} max={MAX_REVIEW_ROUNDS} step={1} value={Number.isFinite(count) ? Math.min(MAX_REVIEW_ROUNDS, Math.max(0, count)) : 0}
            aria-label={t('chatResponseReview.rounds')}
            aria-valuetext={unlimited ? t('chatResponseReview.unlimited') : undefined}
            disabled={saving} onChange={event => update({ rounds: event.currentTarget.value })}/>
        </div>
      </Field>
      {error && <div>
        <div className="field-error" role="alert">{error}</div>
        <Button type="button" size="sm" variant="ghost" disabled={saving} onClick={onClose}>{t('common.discard')}</Button>
      </div>}
    </div>
  </ConfirmDialog>
}

export function ChatResponseReviewRow({ message, sessionId, projectId, onViewPrompt, canRestart, onLoadMessageEvents }: {
  message: AssistantChatMessage; sessionId?: string | null; projectId: string
  onViewPrompt: (prompt: string) => void
  canRestart?: boolean
  onLoadMessageEvents?: MessageEventsLoader
}) {
  const { t } = useI18n()
  const [restarting, setRestarting] = useState(false)
  const [restartError, setRestartError] = useState('')
  const outcome = message.status === 'stopped' ? 'stopped' : message.response_review?.outcome
  const round = message.response_review?.round
  const running = message.status === 'running'
  const failed = outcome === 'error'
  const verdict = outcome === 'passed' ? t('chatResponseReview.resultPassed')
    : outcome === 'rejected' ? t('chatResponseReview.resultRejected')
      : outcome === 'stopped' ? t('chatResponseReview.stopped') : ''
  const title = round ? t('chatResponseReview.roundLabel', { round }) : t('chatResponseReview.short')
  const content = message.content
  const progress = <span className="chat-response-review-progress"><Spinner size={14}/>{t('chatResponseReview.running')}</span>
  async function restart() {
    if (!sessionId || restarting) return
    setRestarting(true)
    setRestartError('')
    try {
      await chatSessionApi.restartReview(sessionId, message.id, projectId)
    } catch (reason) {
      setRestartError(localizeErrorDisplay(reason instanceof Error ? reason.message : String(reason)))
    } finally {
      setRestarting(false)
    }
  }
  return <ChatMessageBubble rootProps={{'data-message-id':message.id,tabIndex:-1}} role="review"
    sender={t('chatResponseReview.short')} initials={<Icon name="bot" size={18}/>} color="var(--ai-assistant)"
    badge={<span aria-label={t('chatResponseReview.short')}>R</span>} content={content} projectId={projectId}
    error={failed ? message.response_review?.error || t('chatResponseReview.failed') : undefined}
    errorActions={failed && canRestart && sessionId && <div className="chat-response-review-restart">
      <Button size="sm" loading={restarting} disabled={restarting} onClick={() => void restart()}>
        {t('footer.restart')}
      </Button>
      {restartError && <div className="field-error" role="alert">{restartError}</div>}
    </div>}
    events={message.events} eventDetail={message.event_detail}
    header={<>
      <MessageMetaBar createdAt={message.created_at} endedAt={message.ended_at} running={running} projectId={projectId}
        events={message.events} eventSummary={message.event_summary} eventDetail={message.event_detail}
        onLoadEventDetails={onLoadMessageEvents ? preview => onLoadMessageEvents(message.id, undefined, preview) : undefined}
        sessionId={sessionId} messageId={message.id} prompt={message.prompt} onViewPrompt={onViewPrompt}/>
      <div className="chat-response-review-round-label">{verdict ? `${title} · ${verdict}` : title}</div>
    </>}
    streaming={running} showLoading={running}
    loading={progress}
    footer={<>
      {running && content.trim() && progress}
      <MessageResponseFooter projectId={projectId} content={content} engine={message.engine} model={message.model}
        showDefaultModel={false} startedAt={message.created_at} running={running}/>
    </>}/>
}
