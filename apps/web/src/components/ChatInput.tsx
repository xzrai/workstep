import { useOrchestrationConfig } from '../hooks/useOrchestrationConfig'
import DirectImage from "./DirectImage"
import { PERMISSION_FIELD, PERMISSION_BACK, nativePermissionMenu } from '../utils/enginePermissions'
import { useChatConnectors } from './connectors/useChatConnectors'
import { useGatewayProjectPermissions } from '../hooks/useGatewayProjectPermissions'
import ChatInputCamera from './ChatInputCamera'
import ResponsivePopover from './ResponsivePopover'
import type { ChatResponseReviewControl } from './ChatResponseReview'
import Icon from './Icon'
import SkinnedComposerSendIcon from './ComposerSendIcon'
import { useCompactLayout } from '../hooks/useCompactLayout'
import { useChatInputDraft } from '../hooks/useChatInputDraft'
import { useVoiceInput } from '../hooks/useVoiceInput'
import { useSpeechEnabled } from '../hooks/useSpeechEnabled'
import VoiceInputControls, { VoiceMicrophone } from './VoiceInputControls'
import { useChatInputAttachments } from '../hooks/useChatInputAttachments'
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type ClipboardEvent,
  type ReactNode,
  type Ref,
} from 'react'
import ChatInputTextSegment from './ChatInputTextSegment'
import ComposerContextChip from './ComposerContextChip'
import ChatInputUsage from './ChatInputUsage'
import CoordinatorConfigBar from './CoordinatorConfigBar'
import { useDigitalPersonCameraControl } from './digital-person/digitalPersonCameraControl'
import FloatingMenu, { useFloatingMenu } from './FloatingMenu'
import ImagePreview from './ImagePreview'
import { engineApi, type CoordinatorEngineSummary, type EngineConfigField, type EngineInputItem, type EngineQuota, type ProviderInfo } from '../api/client'
import { engineLabel } from '../engineMeta'
import { useI18n } from '../i18n'
import {
  removeMarkdownAttachment,
  splitPastedTextLinks,
  type MarkdownPastedTextSegment,
} from '../utils/markdownAttachment'
import {
  resolveMarkdownImageSrc,
  splitMarkdownImages,
  type MarkdownInputSegment,
  type MarkdownImageSegment,
  type MarkdownTextSegment,
} from '../utils/markdownImages'
import { applySlashInputItem, slashInputQuery } from '../utils/slashSkills'
import { useMarkdownUrlResolver } from '../contexts/MarkdownAssetUrlContext'
import {
  applyTaskStepMention,
  taskStepMentionQuery,
} from '../utils/taskStepMention'

const inputItemIcon = (item: EngineInputItem) => {
  if (item.kind === 'skill') return 'sparkles' as const
  if (item.action === 'toggle_plan') return 'lightbulb' as const
  if (item.action === 'open_reasoning') return 'sparkles' as const
  if (item.action === 'show_status') return 'bar-chart' as const
  return 'terminal' as const
}

type ComposerSegment = MarkdownInputSegment | MarkdownPastedTextSegment

function splitComposerSegments(markdown: string): ComposerSegment[] {
  const parsed = splitMarkdownImages(markdown).flatMap<ComposerSegment>((segment) =>
    segment.type === 'text' ? splitPastedTextLinks(segment) : [segment])
  const segments: ComposerSegment[] = []
  for (const segment of parsed) {
    if (segment.type !== 'text' && segments.at(-1)?.type !== 'text') {
      segments.push({
        type: 'text',
        markdown: '',
        start: segment.start,
        end: segment.start,
      })
    }
    segments.push(segment)
  }
  return segments
}

function isInterAttachmentWhitespace(segments: ComposerSegment[], index: number): boolean {
  const segment = segments[index]
  return segment?.type === 'text' && segment.markdown.trim() === '' && segment.end > segment.start
    && (segments[index - 1]?.type ?? 'text') !== 'text'
    && (segments[index + 1]?.type ?? 'text') !== 'text'
}

/* ══════════════════════════════════════════
   ChatInput — shared chat composer (Codex style).
   One bordered box containing the textarea, the
   image attach button, the engine/model picker and
   the send/stop button. Used by the task
   conversation and the AI flow-design chat so the
   two never drift.
   ══════════════════════════════════════════ */

export interface ChatInputEngineConfig {
  /** Project scope used for remote engine/provider/model reads. */
  projectId?: string
  engines: CoordinatorEngineSummary[]
  /** Currently selected engine id ('' = follow the default). */
  engine: string
  /** Effective/resolved default engine id for the「默认（…）」label. */
  defaultEngine: string
  model: string
  fastModel: string
  visionModel?: string
  /** '' = follow the engine default. */
  thinkingEffort?: string
  serviceTier?: string
  /** Effective thinking effort shown when thinkingEffort is empty. */
  defaultThinkingEffort?: string
  /** Enabled providers for the built-in Pydantic AI engine's dynamic config. */
  providers?: ProviderInfo[]
  /** '' = follow the default provider. */
  providerId?: string
  /** Show the vision-model select (task chat only). */
  showVision?: boolean
  /** Disable the picker (config not loaded / a turn is running). */
  disabled?: boolean
  /** True while a selection is being persisted (task chat only). */
  saving?: boolean
  error?: string
  notice?: string
  hint?: string
  engineTitle?: string
  /** 返回 false 表示弹层应关闭（如移动端弹出引擎交接确认，避免双层叠放）。 */
  onEngineChange: (engineId: string) => boolean | void
  onProviderChange?: (providerId: string) => boolean | void
  onModelChange: (model: string) => void
  onFastModelChange?: (model: string) => void
  onVisionModelChange?: (model: string) => void
  onThinkingEffortChange?: (value: string) => void
  onServiceTierChange?: (value: string) => void
  /** Step mode exposes the selected engine's non-sensitive workflow fields. */
  stepFields?: EngineConfigField[]
  permissionFields?: EngineConfigField[]
  stepValues?: Record<string, string>
  onStepFieldChange?: (key: string, value: string) => boolean | void
  requireCoordinator?: boolean
  allowDefault?: boolean
  /** 'fixed' | 'orchestration' — session model source. */
  modelSource?: string
  onModelSourceChange?: (value: string) => void
  /** Reset all selections back to the defaults. */
  onReset?: () => void
  /** 递增即重新打开配置弹层并聚焦模型选择（交接确认关闭后回流）。 */
  reopenSignal?: number
}

export interface ChatInputImageAttach {
  projectId?: string
  /** Public/share composers can inject their session-scoped upload transport. */
  upload?: (file: File, prefix?: string) => Promise<{ url: string; filename: string; size: number }>
  /** Filename prefix for the uploaded image (task/flow scoping). */
  prefix?: string
  /** Called with '' when an upload starts and a message on failure. */
  onError?: (message: string) => void
}

/** Session permission-mode selector. */
export interface ChatInputPermission {
  value: string
  onChange: (mode: string) => void
  disabled?: boolean
}

/** Prompt enhancement (aicss AI Agent Input style pill, bottom right). */
export interface ChatInputEnhance {
  enhancing: boolean
  enhanced: boolean
  onEnhance: () => void
  onRevert: () => void
}

/** Context-window usage shown next to the permission pill. */
export interface ChatContextUsage {
  used: number
  total: number
  percent: number
  estimated?: boolean
  breakdown?: {
    system: number
    toolDefinitions: number
    user: number
    assistant: number
    toolRequests: number
    toolResults: number
    visible: number
    other: number
    estimated: boolean
  }
  tools?: Array<{ name: string; tokens: number }>
}

export type ChatEngineQuota = EngineQuota

/** Codex-style plan mode (lightbulb pill, left side; also reachable from the + menu). */
export interface ChatInputPlan {
  active: boolean
  onChange: (active: boolean) => void
  disabled?: boolean
}

/** Run the selected workflow step from a fresh engine context next time. */
export interface ChatInputResetStep {
  active: boolean
  onChange: (active: boolean) => void
  disabled?: boolean
  label?: string
  title?: string
}

export interface ChatInputMentions {
  options: Array<{ id: string; label: string; color?: string; icon?: ReactNode }>
  menuLabel: string
  buttonLabel?: string
  onSelect: (id: string) => void
}

export interface ChatInputRoleBinding {
  name: string
  missing: boolean
  loading: boolean
  disabled: boolean
  error: string
  onOpen: () => void
  onRemove: () => void
  onRetry: () => void
}

export interface ChatInputWorkflowSkill {
  active: boolean
  loading: boolean
  disabled: boolean
  onLoad: () => void | Promise<void>
  onRemove: () => void
}

export interface ChatInputProps {
  externalVoiceActive?: boolean
  voicePermission?: 'task.edit' | 'session.chat'
  connectorsEnabled?: boolean
  workflowSkill?: ChatInputWorkflowSkill
  roleBinding?: ChatInputRoleBinding
  value: string
  onChange: (value: string) => void
  onSend: (content?: string, facePersonIds?:string[], recentFaces?:boolean) => void
  /** Session owner for the composer draft. */
  sessionId?: string | null
  /** Task owner for the composer draft. Takes precedence over sessionId. */
  taskId?: string | null
  /** Active project used to discover skills for the selected engine. */
  projectId?: string
  /** Engine that will receive this message; overrides the coordinator picker. */
  skillEngine?: string
  /** Latest command catalog advertised by the active ACP session. */
  availableCommands?: EngineInputItem[]
  placeholder?: string
  /** Disable the textarea (e.g. while an LLM turn is running). */
  disabled?: boolean
  /** True while an LLM turn is running → button shows a spinner. */
  running?: boolean
  /** Keep sending enabled while running so the message can steer the active turn. */
  allowSendWhileRunning?: boolean
  /** Provide to turn the button into a red stop control while running. */
  onStop?: () => void
  /** True while a stop request is in flight → stop button disabled (idempotent). */
  stopping?: boolean
  /** Hover title for the red stop control (defaults to 停止生成). */
  stopTitle?: string
  /** Engine/model picker (Codex-style, bottom right). */
  config?: ChatInputEngineConfig
  /** Session permission-mode selector. */
  permission?: ChatInputPermission
  /** Prompt enhancement pill (aicss AI Agent Input style). */
  enhance?: ChatInputEnhance
  /** Context-window usage indicator (Codex-style percent + tooltip). */
  context?: ChatContextUsage | null
  contextDetailsTarget?: HTMLElement | null
  /** Latest account quota reported by the selected engine. */
  quota?: ChatEngineQuota | null
  quotaActive?: boolean
  /** Refresh the selected engine's account quota. */
  onRefreshQuota?: () => void
  /** True while an account quota refresh is in flight. */
  quotaRefreshing?: boolean
  /** Plan-mode toggle (Codex-style lightbulb, left side). */
  plan?: ChatInputPlan
  responseReview?: ChatResponseReviewControl
  goal?: ChatInputPlan
  /** One-shot reset-step toggle, rendered immediately after attachments. */
  resetStep?: ChatInputResetStep
  /** Optional @ completion used by task chat to select a recipient step. */
  mentions?: ChatInputMentions
  /** Enable image attach: paste-to-upload + the image button. */
  imageAttach?: ChatInputImageAttach
  /** Optional extra slot rendered at the bottom-left (before the image button). */
  left?: ReactNode
  /** Forwarded to the textarea when imageAttach is not used. */
  onPaste?: (event: ClipboardEvent<HTMLTextAreaElement>) => void
  /** Button hover title when in send mode. */
  title?: string
  /** External ref for focusing the composer (e.g. edit-message flows). */
  inputRef?: Ref<HTMLTextAreaElement>
  rows?: number
  minHeight?: number
  maxHeight?: number
}

function ChatInput({
  connectorsEnabled = false,
  value,
  onChange,
  onSend,
  sessionId,
  taskId,
  projectId,
  skillEngine,
  availableCommands,
  placeholder,
  externalVoiceActive = false,
  voicePermission = 'task.edit',
  disabled = false,
  running = false,
  allowSendWhileRunning = false,
  onStop,
  stopping = false,
  stopTitle,
  config,
  permission,
  enhance,
  context,
  contextDetailsTarget,
  quota,
  quotaActive,
  onRefreshQuota,
  quotaRefreshing = false,
  plan,
  responseReview,
  goal,
  resetStep,
  mentions,
  imageAttach,
  roleBinding,
  workflowSkill,
  left,
  onPaste,
  title,
  inputRef,
  rows = 1,
  minHeight = 110,
  maxHeight = 120,
}: ChatInputProps) {
  const { t } = useI18n()
  const cameraControl = useDigitalPersonCameraControl()
  const { can } = useGatewayProjectPermissions(projectId || imageAttach?.projectId)
  const camera = can('file.upload') ? cameraControl : null
  if (!can('file.upload')) imageAttach = undefined
  const markdownUrlResolver = useMarkdownUrlResolver()
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const segmentRefs = useRef(new Map<number, HTMLTextAreaElement>())
  const inputSegmentRefs = useRef(new Map<number, HTMLTextAreaElement>())
  const imageSegmentRefs = useRef(new Map<number, HTMLButtonElement>())
  const inputFocusedRef = useRef(false)
  const composingFieldRef = useRef<HTMLTextAreaElement | null>(null)
  const [configOpen, setConfigOpen] = useState(false)
  const [configFocus, setConfigFocus] = useState<'model' | 'reasoning' | null>(null)
  const reopenSignal = config?.reopenSignal ?? 0
  const reopenSeenRef = useRef(reopenSignal)
  const configOwner = JSON.stringify([projectId, taskId, sessionId])
  const configOwnerRef = useRef(configOwner)
  useEffect(() => {
    if (configOwnerRef.current !== configOwner) {
      configOwnerRef.current = configOwner
      reopenSeenRef.current = reopenSignal
      setConfigFocus(null)
      setConfigOpen(false)
      return
    }
    if (reopenSignal > reopenSeenRef.current) {
      reopenSeenRef.current = reopenSignal
      setConfigFocus(null)
      setConfigOpen(true)
    }
  }, [reopenSignal, configOwner])
  const [statusOpen, setStatusOpen] = useState(false)
  const isCompact = useCompactLayout()
  const composerRoot = useRef<HTMLDivElement>(null)
  const [reviewWide, setReviewWide] = useState(false)
  const measureReview = Boolean(responseReview) && !isCompact
  useEffect(() => {
    const element = composerRoot.current
    if (!element || !measureReview) return
    const measure = () => setReviewWide(element.clientWidth >= 600)
    measure()
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(measure)
    observer.observe(element)
    return () => observer.disconnect()
  }, [measureReview])
  const showReviewDirect = measureReview && reviewWide
  const replacePlanWithReview = responseReview?.enabled && !showReviewDirect
  const permissionMenu = useFloatingMenu()
  const [permissionField, setPermissionField] = useState<string | null>(null)
  const permissionButtonRef = useRef<HTMLButtonElement>(null)
  const [attachMenuOpen, setAttachMenuOpen] = useState(false)
  const [previewImage, setPreviewImage] = useState<MarkdownImageSegment | null>(null)
  const [focused, setFocused] = useState(false)
  const editorTapRef = useRef<{ x: number; y: number; startedAt: number } | null>(null)
  const [allSelected, setAllSelected] = useState(false)
  const allSelectedRef = useRef(false)
  const undoSnapshotRef = useRef<{ before: string; after: string } | null>(null)
  const [slashCursor, setSlashCursor] = useState(value.length)
  const [slashDismissedValue, setSlashDismissedValue] = useState<string | null>(null)
  const [inspectedItems, setInspectedItems] = useState<EngineInputItem[]>([])
  const [skillsLoading, setSkillsLoading] = useState(false)
  const [skillsError, setSkillsError] = useState(false)
  const [skillIndex, setSkillIndex] = useState(0)
  const [mentionIndex, setMentionIndex] = useState(0)
  const [manualMentionValue, setManualMentionValue] = useState<string | null>(null)
  const [mentionDismissedValue, setMentionDismissedValue] = useState<string | null>(null)
  const attachInputRef = useRef<HTMLInputElement>(null)
  const attachFileInputRef = useRef<HTMLInputElement>(null)
  const valueRef = useChatInputDraft({ sessionId, taskId, value, onChange })
  const voicePermitted = can(voicePermission) && (typeof window === 'undefined' || !window.location.pathname.startsWith('/share/'))
  const voiceAllowed = useSpeechEnabled(projectId || imageAttach?.projectId || '', voicePermitted) && !externalVoiceActive
  const voiceDisabled = disabled || stopping || (running && !allowSendWhileRunning) || !voiceAllowed
  const voice = useVoiceInput({
    ownerKey: `${projectId || imageAttach?.projectId || ''}:${taskId || sessionId || ''}`,
    projectId: projectId || imageAttach?.projectId, disabled: voiceDisabled, compact: isCompact,
    value, cursor: slashCursor, continuous: true,
    onInsert: (text, cursor) => {
      if (!text) return
      const before = valueRef.current
      const position = Math.min(cursor, before.length)
      const next = before.slice(0, position) + text + before.slice(position)
      undoSnapshotRef.current = { before, after: next }
      valueRef.current = next; onChange(next); setSlashCursor(position + text.length)
      requestAnimationFrame(() => focusMarkdownCursor(next, position + text.length))
    },
  })
  const connectors = useChatConnectors({ enabled: connectorsEnabled, projectId,
    sessionId: taskId ? `task:${taskId}` : sessionId || undefined,
    engineId: skillEngine || config?.engine || config?.defaultEngine || '',
    locked: disabled || running, value, onChange })
  const canSend = !connectors.blocked && !disabled
    && !voice.active
    && !roleBinding?.loading
    && !workflowSkill?.loading
    && (!running || allowSendWhileRunning)
    && !stopping
    && value.trim().length > 0
  const compactVoice = isCompact && voiceAllowed && voice.active
  const stopped = Boolean(
    running && onStop && (compactVoice || !(allowSendWhileRunning && value.trim().length > 0)),
  )
  const imageAlt = t('md.image')
  const pastedTextLabel = t('chatInput.pastedText')
  const inputSegments = splitComposerSegments(value)
  const hasImage = inputSegments.some((segment) => segment.type === 'image')
  const hasPastedText = inputSegments.some((segment) => segment.type === 'pasted-text')
  const draftPreview = compactVoice ? inputSegments
    .map(segment => {
      if (segment.type === 'image') return segment.alt || imageAlt
      if (segment.type === 'pasted-text') return pastedTextLabel
      return segment.markdown.trim()
    })
    .filter(Boolean).join(' ') : ''
  const textSegmentCount = inputSegments.filter((segment, index) => (
    segment.type === 'text' && !isInterAttachmentWhitespace(inputSegments, index)
  )).length
  const thinkingEffortLabel: Record<string, string> = {
    auto: t('coord.thinkingLevels.auto'),
    none: t('coord.thinkingLevels.none'),
    minimal: t('coord.thinkingLevels.minimal'),
    low: t('coord.thinkingLevels.low'),
    medium: t('coord.thinkingLevels.medium'),
    high: t('coord.thinkingLevels.high'),
    xhigh: t('coord.thinkingLevels.xhigh'),
    max: t('coord.thinkingLevels.max'),
    ultra: t('coord.thinkingLevels.ultra'),
  }
  const effectiveDefaultThinkingEffort = config?.defaultThinkingEffort
  const thinkingEffortDisplay = config?.thinkingEffort
    ? thinkingEffortLabel[config.thinkingEffort] ?? config.thinkingEffort
    : effectiveDefaultThinkingEffort
      ? `${t('coord.thinkingEffortDefault')}（${
        thinkingEffortLabel[effectiveDefaultThinkingEffort] ?? effectiveDefaultThinkingEffort
      }）`
      : t('coord.thinkingEffortDefault')

  const effectiveEngine = skillEngine || config?.engine || config?.defaultEngine || ''
  useEffect(() => { setPermissionField(null) }, [effectiveEngine])
  const declaredPermissionModes = config?.engines.find(engine => engine.id === effectiveEngine)?.permission_modes
  const allPermissionOptions = [
    { value: '', label: t('chatSession.permissionDefault') },
    { value: 'read-only', label: t('chatSession.permissionReadOnly') },
    { value: 'workspace-write', label: t('chatSession.permissionWorkspaceWrite') },
    { value: 'danger-full-access', label: t('chatSession.permissionFullAccess') },
    { value: 'auto', label: t('chatSession.permissionAuto') },
    { value: 'ask', label: t('chatSession.permissionAsk') },
  ]
  const legacyPermissionOptions = allPermissionOptions.filter(option =>
    !option.value || declaredPermissionModes === undefined || declaredPermissionModes.includes(option.value),
  )
  const nativeFields = config?.engines.find(engine => engine.id === effectiveEngine)?.permission_config_options
  const nativeMenu = nativeFields === undefined ? null : nativePermissionMenu(
    effectiveEngine, nativeFields, permission?.value ?? '', t('enginePermission.inherit'), permissionField, t,
  )
  const permissionOptions = nativeMenu?.options ?? legacyPermissionOptions
  const permissionLabel = (nativeMenu && permission?.value && !permission.value.startsWith('native-permissions:v1:')
    ? allPermissionOptions.find(option => option.value === permission.value)?.label
    : nativeMenu?.label) ?? (
    allPermissionOptions.find(option => option.value === permission?.value)?.label
    ?? t('chatSession.permissionDefault')
  )
  const showPermissions = nativeFields === undefined || nativeFields.length > 0 || Boolean(permission?.value)
  const planActive = plan?.active ?? false
  const inputItems = availableCommands === undefined
    ? inspectedItems
    : [
        ...availableCommands,
        ...inspectedItems.filter((item) => item.kind === 'skill'),
      ]
  const inputQuery = slashInputQuery(value, slashCursor)
  const slashActive = inputQuery !== null
  const filteredItems = inputItems.filter((item) => {
    if (item.kind === 'skill' && !can('skill.read')) return false
    const query = (inputQuery ?? '').toLocaleLowerCase()
    return !query
      || item.name.toLocaleLowerCase().startsWith(query)
  })
  const skillMenuVisible = slashActive
    && slashDismissedValue !== value
    && Boolean(projectId && effectiveEngine)
    && (skillsLoading || skillsError || filteredItems.length > 0)
  const mentionQuery = mentions ? taskStepMentionQuery(value, slashCursor) : null
  const filteredMentions = (mentions?.options ?? []).filter((option) => {
    const query = (mentionQuery?.query ?? '').toLocaleLowerCase()
    return !query
      || option.label.toLocaleLowerCase().includes(query)
      || option.id.toLocaleLowerCase().includes(query)
  })
  const mentionMenuVisible = filteredMentions.length > 0
    && (manualMentionValue === value || (mentionQuery !== null && mentionDismissedValue !== value))

  useEffect(() => {
    setMentionIndex(0)
  }, [mentionQuery?.query])

  useEffect(() => {
    if (!inputFocusedRef.current) setSlashCursor(value.length)
  }, [value])

  useEffect(() => {
    allSelectedRef.current = false
    setAllSelected(false)
  }, [value])

  useEffect(() => {
    if (!slashActive || !projectId || !effectiveEngine) return
    let cancelled = false
    setSkillsLoading(true)
    setSkillsError(false)
    void engineApi.inspect(effectiveEngine, projectId)
      .then((result) => {
        if (!cancelled) {
          setInspectedItems(result.input_items ?? result.skills.map((skill) => ({
            kind: 'skill',
            name: skill.name,
            description: skill.description,
            insert_text: `/${skill.name} `,
            action: 'prompt',
          })))
        }
      })
      .catch(() => {
        if (!cancelled) {
          setInspectedItems([])
          setSkillsError(true)
        }
      })
      .finally(() => {
        if (!cancelled) setSkillsLoading(false)
      })
    return () => { cancelled = true }
  }, [effectiveEngine, projectId, slashActive])

  const focusMarkdownCursor = (markdown: string, cursor: number) => {
    const segments = splitComposerSegments(markdown)
    let textIndex = -1
    const target = segments.find((segment, segmentIndex) => {
      if (segment.type !== 'text' || isInterAttachmentWhitespace(segments, segmentIndex)) return false
      textIndex += 1
      return cursor >= segment.start && cursor <= segment.end
    }) as MarkdownTextSegment | undefined
    const element = segmentRefs.current.get(Math.max(0, textIndex))
    if (!target || !element) return
    const localCursor = Math.max(0, Math.min(cursor - target.start, target.markdown.length))
    textareaRef.current = element
    element.focus({ preventScroll: true })
    element.setSelectionRange(localCursor, localCursor)
  }

  const {
    uploadingImage, dragActive, setDragActive, handleAttachments, handleAttachPaste, handleDrop,
  } = useChatInputAttachments({
    imageAttach,
    valueRef,
    cursor: slashCursor,
    draftOwner: taskId ? `task:${taskId}` : sessionId,
    onChange,
    onCursorChange: setSlashCursor,
    undoSnapshotRef,
    focusCursor: focusMarkdownCursor,
  })

  const handleKeyDown = (event: React.KeyboardEvent<HTMLTextAreaElement>) => {
    const modifier = event.metaKey || event.ctrlKey
    const key = event.key.toLocaleLowerCase()
    if (
      modifier && !event.shiftKey && key === 'z'
      && undoSnapshotRef.current?.after === value
    ) {
      event.preventDefault()
      const restored = undoSnapshotRef.current.before
      undoSnapshotRef.current = null
      onChange(restored)
      setSlashCursor(restored.length)
      requestAnimationFrame(() => focusMarkdownCursor(restored, restored.length))
      return
    }
    if ((hasImage || hasPastedText) && modifier && key === 'a') {
      event.preventDefault()
      allSelectedRef.current = true
      setAllSelected(true)
      for (const element of segmentRefs.current.values()) {
        element.setSelectionRange(0, element.value.length)
      }
      return
    }
    if (allSelectedRef.current && (key === 'backspace' || key === 'delete')) {
      event.preventDefault()
      undoSnapshotRef.current = { before: value, after: '' }
      allSelectedRef.current = false
      setAllSelected(false)
      setSlashCursor(0)
      setSlashDismissedValue(null)
      setStatusOpen(false)
      onChange('')
      requestAnimationFrame(() => focusMarkdownCursor('', 0))
      return
    }
    if (allSelectedRef.current && !(modifier && key === 'c')) {
      allSelectedRef.current = false
      setAllSelected(false)
    }
    if (mentionMenuVisible) {
      if (event.key === 'ArrowDown') {
        event.preventDefault()
        setMentionIndex((index) => Math.min(index + 1, filteredMentions.length - 1))
        return
      }
      if (event.key === 'ArrowUp') {
        event.preventDefault()
        setMentionIndex((index) => Math.max(0, index - 1))
        return
      }
      if (event.key === 'Escape') {
        event.preventDefault()
        setManualMentionValue(null)
        setMentionDismissedValue(value)
        return
      }
      if (event.key === 'Enter' || event.key === 'Tab') {
        if (event.nativeEvent.isComposing) return
        event.preventDefault()
        const option = filteredMentions[mentionIndex] ?? filteredMentions[0]
        if (option) selectMention(option.id)
        return
      }
    }
    if (skillMenuVisible) {
      if (event.key === 'ArrowDown') {
        event.preventDefault()
        setSkillIndex((index) => Math.min(index + 1, Math.max(0, filteredItems.length - 1)))
        return
      }
      if (event.key === 'ArrowUp') {
        event.preventDefault()
        setSkillIndex((index) => Math.max(0, index - 1))
        return
      }
      if (event.key === 'Escape') {
        event.preventDefault()
        setSlashDismissedValue(value)
        return
      }
      if (event.key === 'Enter' || event.key === 'Tab') {
        if (event.nativeEvent.isComposing) return
        event.preventDefault()
        const item = filteredItems[skillIndex] ?? filteredItems[0]
        if (item) selectInputItem(item)
        return
      }
    }
    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing && canSend && !isCompact) {
      event.preventDefault()
      onSend()
    }
  }

  const handleClick = () => {
    if (stopped) onStop?.()
    else if (canSend) {
      const field = document.activeElement
      onSend()
      if (isCompact && field instanceof HTMLTextAreaElement && composerRoot.current?.contains(field)) {
        field.blur()
      }
    }
  }

  const showVoiceButton = isCompact && voiceAllowed && !stopped && !running && !value.trim()
  const buttonDisabled = showVoiceButton ? voiceDisabled || voice.active : stopped ? stopping : !canSend
  const engineId = config?.engine || config?.defaultEngine || 'claude'
  const source = config?.onModelSourceChange ? config.modelSource : undefined
  const named = Boolean(source?.startsWith('orchestration:'))
  const orchestration = useOrchestrationConfig(named)
  const chainName = named
    ? orchestration?.chains?.find(chain => 'orchestration:' + chain.id === source)?.name
      ?? t(orchestration ? 'modelOrchestration.deletedChain' : 'coord.modelSourceOrchestration')
    : source === 'orchestration' ? t('modelOrchestration.defaultChain') : undefined

  const applySelection = (item: Pick<EngineInputItem, 'insert_text'>) => {
    const selection = applySlashInputItem(value, slashCursor, item)
    onChange(selection.value)
    setSlashCursor(selection.cursor)
    setSlashDismissedValue(selection.value)
    requestAnimationFrame(() => {
      focusMarkdownCursor(selection.value, selection.cursor)
    })
  }

  const selectInputItem = (item: EngineInputItem) => {
    setStatusOpen(false)
    switch (item.action) {
      case 'toggle_plan':
        if (!plan) {
          applySelection(item)
          return
        }
        applySelection({ insert_text: '' })
        plan.onChange(!planActive)
        return
      case 'open_model':
        if (!config) {
          applySelection(item)
          return
        }
        applySelection({ insert_text: '' })
        setConfigFocus('model')
        setConfigOpen(true)
        return
      case 'open_reasoning':
        if (!config) {
          applySelection(item)
          return
        }
        applySelection({ insert_text: '' })
        setConfigFocus('reasoning')
        setConfigOpen(true)
        return
      case 'show_status':
        applySelection({ insert_text: '' })
        setStatusOpen(true)
        return
      case 'prompt':
      default:
        applySelection(item)
    }
  }

  const selectMention = (id: string) => {
    if (!mentions) return
    setManualMentionValue(null)
    const selection = applyTaskStepMention(value, slashCursor)
    onChange(selection.value)
    mentions.onSelect(id)
    setSlashCursor(selection.cursor)
    setMentionDismissedValue(selection.value)
    requestAnimationFrame(() => {
      focusMarkdownCursor(selection.value, selection.cursor)
    })
  }

  const handleCopy = (event: ClipboardEvent<HTMLDivElement>) => {
    if (!allSelectedRef.current || !event.clipboardData) return
    event.preventDefault()
    event.clipboardData.setData('text/plain', value)
    event.clipboardData.setData('text/markdown', value)
  }

  const updateTextSegment = (
    segment: MarkdownTextSegment,
    nextText: string,
    localCursor: number,
  ) => {
    undoSnapshotRef.current = null
    allSelectedRef.current = false
    setAllSelected(false)
    onChange(value.slice(0, segment.start) + nextText + value.slice(segment.end))
    setSlashCursor(segment.start + localCursor)
    setSlashDismissedValue(null)
    setSkillIndex(0)
    setStatusOpen(false)
  }

  const removeAttachmentSegment = (segment: MarkdownImageSegment | MarkdownPastedTextSegment) => {
    undoSnapshotRef.current = null
    const nextValue = removeMarkdownAttachment(value, segment)
    const nextCursor = Math.min(segment.start, nextValue.length)
    valueRef.current = nextValue
    onChange(nextValue)
    setSlashCursor(nextCursor)
    requestAnimationFrame(() => focusMarkdownCursor(nextValue, nextCursor))
  }

  const handleSegmentKeyDown = (
    event: React.KeyboardEvent<HTMLTextAreaElement>,
    segment: MarkdownTextSegment,
    segmentIndex: number,
  ) => {
    const element = event.currentTarget
    if (element.selectionStart === element.selectionEnd) {
      const adjacentImageIndex = event.key === 'ArrowLeft' && element.selectionStart === 0
        ? segmentIndex - 1
        : event.key === 'ArrowRight' && element.selectionStart === segment.markdown.length
          ? segmentIndex + 1
          : -1
      if (inputSegments[adjacentImageIndex]?.type === 'image') {
        event.preventDefault()
        imageSegmentRefs.current.get(adjacentImageIndex)?.focus({ preventScroll: true })
        return
      }
      const adjacent = event.key === 'Backspace' && element.selectionStart === 0
        ? inputSegments[segmentIndex - 1]
        : event.key === 'Delete' && element.selectionStart === segment.markdown.length
          ? inputSegments[segmentIndex + 1]
          : undefined
      if (adjacent && adjacent.type !== 'text') {
        event.preventDefault()
        removeAttachmentSegment(adjacent)
        return
      }
    }
    handleKeyDown(event)
  }

  const textIndexBySegment = new Map<number, number>()
  let mappedTextIndex = -1
  inputSegments.forEach((segment, index) => {
    if (segment.type === 'text' && !isInterAttachmentWhitespace(inputSegments, index)) {
      mappedTextIndex += 1
      textIndexBySegment.set(index, mappedTextIndex)
    }
  })
  const segmentHandlersRef = useRef({
    inputSegments,
    textIndexBySegment,
    textSegmentCount,
    updateTextSegment,
    handleSegmentKeyDown,
    pasteHandler: imageAttach ? handleAttachPaste : onPaste,
  })
  useLayoutEffect(() => {
    segmentHandlersRef.current = {
      inputSegments,
      textIndexBySegment,
      textSegmentCount,
      updateTextSegment,
      handleSegmentKeyDown,
      pasteHandler: imageAttach ? handleAttachPaste : onPaste,
    }
  })
  const boundTextIndexRef = useRef(new Map<number, number>())
  const segmentCallbacksRef = useRef(new Map<number, {
    onElement: (element: HTMLTextAreaElement | null) => void
    onCommitText: (text: string, localCursor: number) => void
    onCursorMove: (localCursor: number) => void
    onKeyDown: (event: React.KeyboardEvent<HTMLTextAreaElement>) => void
  }>())
  const getSegmentCallbacks = (segmentIndex: number) => {
    let callbacks = segmentCallbacksRef.current.get(segmentIndex)
    if (!callbacks) {
      callbacks = {
        onElement: (element) => {
          const current = segmentHandlersRef.current
          if (element) {
            const currentTextIndex = current.textIndexBySegment.get(segmentIndex) ?? 0
            boundTextIndexRef.current.set(segmentIndex, currentTextIndex)
            segmentRefs.current.set(currentTextIndex, element)
            inputSegmentRefs.current.set(segmentIndex, element)
            if (!textareaRef.current || currentTextIndex === current.textSegmentCount - 1) {
              textareaRef.current = element
            }
          } else {
            const previousTextIndex = boundTextIndexRef.current.get(segmentIndex)
            boundTextIndexRef.current.delete(segmentIndex)
            if (previousTextIndex !== undefined && segmentRefs.current.get(previousTextIndex) === inputSegmentRefs.current.get(segmentIndex)) {
              segmentRefs.current.delete(previousTextIndex)
            }
            inputSegmentRefs.current.delete(segmentIndex)
          }
        },
        onCommitText: (text, localCursor) => {
          const segment = segmentHandlersRef.current.inputSegments[segmentIndex]
          if (segment?.type === 'text') segmentHandlersRef.current.updateTextSegment(segment, text, localCursor)
        },
        onCursorMove: (localCursor) => {
          const segment = segmentHandlersRef.current.inputSegments[segmentIndex]
          if (segment?.type === 'text') setSlashCursor(segment.start + localCursor)
        },
        onKeyDown: (event) => {
          const segment = segmentHandlersRef.current.inputSegments[segmentIndex]
          if (segment?.type === 'text') segmentHandlersRef.current.handleSegmentKeyDown(event, segment, segmentIndex)
        },
      }
      segmentCallbacksRef.current.set(segmentIndex, callbacks)
    }
    return callbacks
  }
  useLayoutEffect(() => {
    const next = new Map<number, HTMLTextAreaElement>()
    for (const [segmentIndex, mappedIndex] of segmentHandlersRef.current.textIndexBySegment) {
      const element = inputSegmentRefs.current.get(segmentIndex)
      if (element) {
        boundTextIndexRef.current.set(segmentIndex, mappedIndex)
        next.set(mappedIndex, element)
      }
    }
    segmentRefs.current = next
    const last = next.get(segmentHandlersRef.current.textSegmentCount - 1)
    if (last && (!textareaRef.current || !textareaRef.current.isConnected)) {
      textareaRef.current = last
    }
  }, [value])
  const handleCompositionFieldChange = useCallback((field: HTMLTextAreaElement | null) => {
    composingFieldRef.current = field
  }, [])
  const handleFocusElement = useCallback((element: HTMLTextAreaElement) => {
    textareaRef.current = element
    inputFocusedRef.current = true
    setFocused(true)
  }, [])
  const handleBlurElement = useCallback((element: HTMLTextAreaElement, relatedTarget: EventTarget | null) => {
    if (!element.parentElement?.contains(relatedTarget as Node | null)) {
      inputFocusedRef.current = false
      setFocused(false)
    }
  }, [])
  const handleStablePaste = useCallback((event: ClipboardEvent<HTMLTextAreaElement>) => {
    segmentHandlersRef.current.pasteHandler?.(event)
  }, [])
  const hasPasteHandler = Boolean(imageAttach || onPaste)

  // Permission selection always lives inside the engine settings menu (PC mirrors the
  // compact layout); the toolbar keeps a standalone pill only as the compact fallback
  // when the row cannot join the menu but a step reset exists.
  const permissionInConfig = Boolean(config && permission && showPermissions)
  const prioritizePermissions = isCompact && !permissionInConfig && Boolean(resetStep)
  const permissionControl = permission && showPermissions && (
    <>
      <button
        ref={permissionButtonRef}
        type="button"
        className={permissionInConfig ? 'chat-input-config-row' : 'chat-input-pill'}
        data-kind="permission"
        data-open={permissionMenu.anchor != null}
        data-selected={Boolean(permission.value)}
        disabled={permission.disabled}
        onClick={() => { setPermissionField(null); permissionMenu.anchor ? permissionMenu.close() : permissionMenu.openFrom(permissionButtonRef.current) }}
        aria-expanded={permissionMenu.anchor != null}
        title={t('chatSession.permissionLabel')}
      >
        {permissionInConfig ? (
          <>
            <span className="coordinator-config-label">{t('chatSession.permissionTitle')}</span>
            <span className="coordinator-config-value">{permissionLabel}</span>
            <Icon name="chevron-right" size={11} strokeWidth={2.5} className="coordinator-config-chevron" />
          </>
        ) : (
          <>
            <Icon name="shield" size={12} strokeWidth={1.8} color={permission.value ? 'var(--accent)' : 'var(--meta)'} />
            <span>{permissionLabel}</span>
            <Icon name="chevron-down" size={9} strokeWidth={2.5} className="chat-input-pill-chevron" />
          </>
        )}
      </button>
      {permissionMenu.anchor && (
        <FloatingMenu
          anchor={permissionMenu.anchor}
          triggerRef={permissionButtonRef}
          options={permissionOptions}
          value={permission.value}
          icon="shield"
          side="top"
          width={216}
          title={permissionField ? nativeMenu?.title : t('chatSession.permissionTitle')}
          searchable={false}
          onSelect={(mode) => {
            if (mode.startsWith(PERMISSION_FIELD)) setPermissionField(mode.slice(PERMISSION_FIELD.length))
            else if (mode === PERMISSION_BACK) setPermissionField(null)
            else permission.onChange(mode)
          }}
          onClose={permissionMenu.close}
        />
      )}
    </>
  )

  return (
    <div className="chat-input-root" ref={composerRoot}>
      {(roleBinding?.error || roleBinding?.missing) && <div className="chat-role-binding-error" role="alert">
        {roleBinding.error || t('roleCenter.missingChatRole')}
        {roleBinding.error && <button type="button" onClick={roleBinding.onRetry} disabled={roleBinding.loading}>{t('roleCenter.retry')}</button>}
      </div>}
      {statusOpen && !skillMenuVisible && !mentionMenuVisible && (
        <div className="chat-command-status" role="status">
          <div className="chat-command-status-header">
            <strong>{t('chatInput.statusTitle')}</strong>
            <button type="button" onClick={() => setStatusOpen(false)} aria-label={t('common.close')}>×</button>
          </div>
          <div>{t('chatInput.statusEngine')}: {engineLabel(engineId)}</div>
          <div>{t('chatInput.statusModel')}: {config?.model || t('chatInput.defaultModel')}</div>
          <div>{t('chatInput.statusReasoning')}: {thinkingEffortDisplay}</div>
          <div>{t('chatInput.statusPermission')}: {permissionLabel}</div>
          <div>{t('chatInput.statusPlan')}: {planActive ? t('chatInput.statusEnabled') : t('chatInput.statusDisabled')}</div>
          {context && <div>{t('chatInput.statusContext')}: {Math.round(context.percent)}%</div>}
        </div>
      )}
      {mentionMenuVisible && mentions && (
        <div
          className="chat-skill-menu chat-mention-menu"
          role="listbox"
          aria-label={mentions.menuLabel}
        >
          {filteredMentions.map((option, index) => (
            <button
              key={option.id}
              type="button"
              role="option"
              aria-selected={index === mentionIndex}
              className="chat-skill-menu-item"
              data-selected={index === mentionIndex}
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => selectMention(option.id)}
            >
              <span
                className="chat-skill-menu-icon"
                aria-hidden="true"
                style={{ color: option.color || 'var(--accent)' }}
              >
                {option.icon ?? '@'}
              </span>
              <span className="chat-skill-menu-name">{option.label}</span>
            </button>
          ))}
        </div>
      )}
      {skillMenuVisible && (
        <div
          className="chat-skill-menu"
          role="listbox"
          aria-label={t('chatInput.skillMenu')}
        >
          {skillsLoading ? (
            <div className="chat-skill-menu-status" role="status">
              <span className="task-status-spinner" aria-hidden="true" />
              {t('chatInput.skillsLoading')}
            </div>
          ) : skillsError ? (
            <div className="chat-skill-menu-status" role="status">
              {t('chatInput.skillsLoadFailed')}
            </div>
          ) : filteredItems.map((item, index) => (
            <button
              key={`${item.kind}:${item.name}`}
              type="button"
              role="option"
              aria-selected={index === skillIndex}
              className="chat-skill-menu-item"
              data-selected={index === skillIndex}
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => selectInputItem(item)}
            >
              <span className="chat-skill-menu-icon" aria-hidden="true">
                <Icon name={inputItemIcon(item)} size={14} strokeWidth={1.7} />
              </span>
              <span className="chat-skill-menu-name">/{item.name}</span>
              <span className="chat-skill-menu-copy">
                {item.description && (
                  <span className="chat-skill-menu-description">{item.description}</span>
                )}
                {item.input_hint && <span className="chat-skill-menu-hint">{item.input_hint}</span>}
              </span>
            </button>
          ))}
        </div>
      )}
      <div
        className="chat-input-frame"
        data-focused={focused}
        data-compact-voice={compactVoice || undefined}
        data-voice-stop={compactVoice && stopped || undefined}
        data-dragging={imageAttach ? dragActive : undefined}
        onDragEnter={imageAttach ? (event) => {
          if (!Array.from(event.dataTransfer?.types || []).includes('Files')) return
          event.preventDefault()
          setDragActive(true)
        } : undefined}
        onDragOver={imageAttach ? (event) => {
          if (!Array.from(event.dataTransfer?.types || []).includes('Files')) return
          event.preventDefault()
          event.dataTransfer.dropEffect = 'copy'
        } : undefined}
        onDragLeave={imageAttach ? (event) => {
          if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
            setDragActive(false)
          }
        } : undefined}
        onDrop={imageAttach ? handleDrop : undefined}
      >
        {imageAttach && dragActive && (
          <div className="chat-input-drop-hint" aria-hidden="true">
            <Icon name="paperclip" size={14} strokeWidth={1.8} />
            <span>{t('chatInput.dropHint')}</span>
          </div>
        )}
        <div
          className="chat-input-editor"
          onBlurCapture={() => { composingFieldRef.current = null }}
          data-context-chips={Boolean(roleBinding?.name || connectors.hasSelection || hasPastedText) || undefined}
          data-voice-mode={voice.mode || undefined}
          data-all-selected={allSelected || undefined}
          style={{ minHeight, maxHeight }}
          onTouchStart={(event) => {
            const touch = event.touches[0]
            editorTapRef.current = event.target === event.currentTarget && event.touches.length === 1
              ? { x: touch.clientX, y: touch.clientY, startedAt: Date.now() } : null
          }}
          onTouchMove={(event) => {
            const tap = editorTapRef.current
            const touch = event.touches[0]
            if (tap && (event.touches.length !== 1 || Math.hypot(touch.clientX - tap.x, touch.clientY - tap.y) > 10)) {
              editorTapRef.current = null
            }
          }}
          onTouchCancel={() => { editorTapRef.current = null }}
          onTouchEnd={(event) => {
            const tap = editorTapRef.current
            editorTapRef.current = null
            const touch = event.changedTouches[0]
            // Focus during the physical tap: mobile browsers can omit the
            // synthetic click after scrolling an overflow container.
            if (!tap || event.touches.length || !touch || disabled || voice.active
              || Date.now() - tap.startedAt >= 500
              || Math.hypot(touch.clientX - tap.x, touch.clientY - tap.y) > 10) return
            segmentRefs.current.get(textSegmentCount - 1)?.focus({ preventScroll: true })
          }}
          onCopy={handleCopy}
          onMouseDownCapture={() => {
            if (!allSelectedRef.current) return
            allSelectedRef.current = false
            setAllSelected(false)
          }}
          onClick={(event) => {
            if (event.target !== event.currentTarget) return
            const lastInput = segmentRefs.current.get(textSegmentCount - 1)
            lastInput?.focus({ preventScroll: true })
          }}
        >
          {roleBinding?.name && <ComposerContextChip className="composer-context-chip--role" name={roleBinding.name}
            icon={roleBinding.loading ? <span className="task-status-spinner" aria-hidden="true" /> : <Icon name="drama" size={14} />}
            unavailable={roleBinding.missing} disabled={roleBinding.disabled} onOpen={roleBinding.onOpen} onRemove={roleBinding.onRemove}
            openLabel={t('roleCenter.boundRoleLabel', { name: roleBinding.name })} removeLabel={t('roleCenter.removeChatRole')}
            nameClassName="chat-role-binding-name" removeClassName="chat-role-binding-remove" />}
          {connectors.tags}
          {(() => {
            let textIndex = -1
            return inputSegments.map((segment, segmentIndex) => {
              if (segment.type === 'image') {
                return (
                  <div
                    key={`image:${segment.start}:${segment.markdown}`}
                    className="chat-input-image-block"
                    contentEditable={false}
                  >
                    <button
                      ref={(element) => {
                        if (element) imageSegmentRefs.current.set(segmentIndex, element)
                        else imageSegmentRefs.current.delete(segmentIndex)
                      }}
                      type="button"
                      className="chat-input-image"
                      aria-label={`${t('md.preview')}：${segment.alt || imageAlt}`}
                      title={t('md.preview')}
                      onClick={() => setPreviewImage(segment)}
                      onKeyDown={(event) => {
                        if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
                          event.preventDefault()
                          const textSegmentIndex = event.key === 'ArrowLeft'
                            ? segmentIndex - 1
                            : segmentIndex + 1
                          const element = inputSegmentRefs.current.get(textSegmentIndex)
                          if (element) {
                            element.focus({ preventScroll: true })
                            const cursor = event.key === 'ArrowLeft' ? element.value.length : 0
                            element.setSelectionRange(cursor, cursor)
                          }
                          return
                        }
                        if (event.key !== 'Backspace' && event.key !== 'Delete') return
                        event.preventDefault()
                        removeAttachmentSegment(segment)
                      }}
                    >
                      <DirectImage
                        src={markdownUrlResolver?.(segment.url)
                          ?? resolveMarkdownImageSrc(segment.url, imageAttach?.projectId)}
                        alt={segment.alt || imageAlt}
                      />
                    </button>
                    <button
                      type="button"
                      className="chat-input-image-remove"
                      aria-label={`${t('common.delete')}：${segment.alt || imageAlt}`}
                      title={t('common.delete')}
                      disabled={disabled}
                      onClick={() => removeAttachmentSegment(segment)}
                    >
                      <Icon name="x" size={10} strokeWidth={2.4} />
                    </button>
                  </div>
                )
              }

              if (segment.type === 'pasted-text') {
                return (
                  <ComposerContextChip
                    key={`pasted-text:${segment.start}`}
                    className="chat-input-pasted-text"
                    name={pastedTextLabel}
                    icon={<Icon name="file" size={14} />}
                    disabled={disabled}
                    onRemove={() => removeAttachmentSegment(segment)}
                    removeLabel={`${t('common.delete')}：${pastedTextLabel}`}
                  />
                )
              }

              if (isInterAttachmentWhitespace(inputSegments, segmentIndex)) return null
              textIndex += 1
              const currentTextIndex = textIndex
              const isLastText = currentTextIndex === textSegmentCount - 1
              const inlineWithAttachment = !segment.markdown.includes('\n') && (
                (inputSegments[segmentIndex - 1]?.type ?? 'text') !== 'text'
                || (inputSegments[segmentIndex + 1]?.type ?? 'text') !== 'text'
              )
              const segmentCallbacks = getSegmentCallbacks(segmentIndex)
              return (
                <ChatInputTextSegment
                  key={`text:${segmentIndex}`}
                  markdown={segment.markdown}
                  placeholder={inputSegments.length === 1 ? placeholder : undefined}
                  disabled={disabled}
                  readOnly={voice.active}
                  rows={rows}
                  inlineWithAttachment={inlineWithAttachment}
                  inlineWithContext={segmentIndex === 0 && !segment.markdown.includes('\n') && Boolean(roleBinding?.name || connectors.hasSelection)}
                  externalRef={isLastText ? inputRef : undefined}
                  onElement={segmentCallbacks.onElement}
                  onCompositionFieldChange={handleCompositionFieldChange}
                  onCommitText={segmentCallbacks.onCommitText}
                  onCursorMove={segmentCallbacks.onCursorMove}
                  onFocusElement={handleFocusElement}
                  onBlurElement={handleBlurElement}
                  onKeyDown={segmentCallbacks.onKeyDown}
                  onPaste={hasPasteHandler ? handleStablePaste : undefined}
                />
              )
            })
          })()}
        </div>
        {voiceAllowed && <VoiceInputControls voice={voice} compact={compactVoice} draftPreview={draftPreview} />}
        <div className="chat-input-toolbar">
          <div className="chat-input-toolbar-scroll">
            {left}
            {mentions?.buttonLabel && <button type="button" className="chat-input-pill"
              aria-label={mentions.buttonLabel} title={mentions.buttonLabel} aria-expanded={mentionMenuVisible}
              disabled={disabled || !mentions.options.length}
              onClick={() => {
                if (mentionMenuVisible) {
                  setManualMentionValue(null)
                  setMentionDismissedValue(value)
                  return
                }
                setMentionIndex(0)
                setManualMentionValue(value)
                requestAnimationFrame(() => focusMarkdownCursor(value, slashCursor))
              }}><Icon name="at-sign" /></button>}
            {connectors.control}
            {(imageAttach || roleBinding || workflowSkill || connectors.active || camera || (responseReview && !showReviewDirect)) && (
            <>
              {imageAttach && <>
              <input
                ref={attachInputRef}
                type="file"
                accept="image/*"
                multiple
                hidden
                disabled={uploadingImage}
                onChange={(e) => {
                  void handleAttachments(Array.from(e.target.files || []))
                  e.target.value = ''
                }}
              />
              <input
                ref={attachFileInputRef}
                type="file"
                multiple
                hidden
                disabled={uploadingImage}
                onChange={(e) => {
                  void handleAttachments(Array.from(e.target.files || []))
                  e.target.value = ''
                }}
              />
              </>}
              <div className="chat-input-attach-anchor">
                <button
                  type="button"
                  className="chat-input-attach"
                  data-selected={hasImage}
                  data-open={attachMenuOpen}
                  disabled={uploadingImage}
                  title={uploadingImage
                    ? t('chatInput.uploading')
                    : t('chatInput.attachMenuTitle')}
                  aria-label={t('chatInput.attachMenuTitle')}
                  aria-expanded={attachMenuOpen}
                  onClick={() => setAttachMenuOpen((open) => !open)}
                >
                  {uploadingImage
                    ? <span className="task-status-spinner" aria-hidden="true" />
                    : (
                      <Icon
                        name="plus"
                        size={15}
                        strokeWidth={1.8}
                        className="chat-input-attach-plus"
                      />
                    )}
                  {hasImage && !uploadingImage && (
                    <span
                      aria-hidden="true"
                      className="chat-input-attach-indicator"
                    >
                      <Icon name="check" size={6} strokeWidth={4} color="var(--accent-fg)" />
                    </span>
                  )}
                </button>
                {attachMenuOpen && (
                  <ResponsivePopover title={t('chatInput.attachMenuTitle')} onClose={() => setAttachMenuOpen(false)} className="chat-input-menu chat-input-attach-menu">
                      {responseReview && !showReviewDirect && <button type="button" className="chat-input-menu-item"
                        data-selected={responseReview.enabled} onClick={() => { setAttachMenuOpen(false); responseReview.open() }}>
                        <span className="chat-input-menu-icon"><Icon name="shield" size={14} strokeWidth={1.8}/></span>
                        <span className="chat-input-menu-name">{t('chatResponseReview.title')}</span>
                        {responseReview.enabled && <Icon name="check" size={13} className="chat-input-menu-check-icon"/>}
                      </button>}
                      {imageAttach && <>
                      <button
                        type="button"
                        className="chat-input-menu-item"
                        onClick={() => {
                          setAttachMenuOpen(false)
                          attachInputRef.current?.click()
                        }}
                      >
                        <span className="chat-input-menu-icon">
                          <Icon name="image" size={14} strokeWidth={1.8} />
                        </span>
                        <span className="chat-input-menu-name">{t('chatInput.attachImage')}</span>
                      </button>
                      <button
                        type="button"
                        className="chat-input-menu-item"
                        onClick={() => {
                          setAttachMenuOpen(false)
                          attachFileInputRef.current?.click()
                        }}
                      >
                        <span className="chat-input-menu-icon">
                          <Icon name="paperclip" size={14} strokeWidth={1.8} />
                        </span>
                        <span className="chat-input-menu-name">{t('chatInput.attachFile')}</span>
                      </button>
                      </>}
                      {camera && <button type="button" className="chat-input-menu-item" data-camera-menu-toggle
                        disabled={disabled || camera.disabled} data-selected={camera.enabled}
                        onClick={() => { setAttachMenuOpen(false); camera.toggle() }}>
                        <span className="chat-input-menu-icon">{camera.opening ? <span className="task-status-spinner" aria-hidden="true" /> : <Icon name="camera" size={14} />}</span>
                        <span className="chat-input-menu-name">{t(camera.enabled ? 'digitalPerson.closeCamera' : 'digitalPerson.openCamera')}</span>
                        {camera.enabled && <Icon name="check" size={13} className="chat-input-menu-check-icon" />}
                      </button>}
                      {connectors.active && <button type="button" className="chat-input-menu-item" disabled={disabled || running}
                        onClick={() => { setAttachMenuOpen(false); connectors.open() }}>
                        <span className="chat-input-menu-icon"><Icon name="plug" size={14} /></span>
                        <span className="chat-input-menu-name">{t('connectors.title')}</span>
                      </button>}
                      {roleBinding && <button type="button" className="chat-input-menu-item" disabled={roleBinding.disabled}
                        onClick={() => { setAttachMenuOpen(false); roleBinding.onOpen() }}>
                        <span className="chat-input-menu-icon">{roleBinding.loading ? <span className="task-status-spinner" aria-hidden="true" /> : <Icon name="drama" size={14} strokeWidth={1.8} />}</span>
                        <span className="chat-input-menu-name">{t('roleCenter.chooseForChat')}</span>
                      </button>}
                      {workflowSkill && <button type="button" className="chat-input-menu-item"
                        disabled={workflowSkill.disabled} data-selected={workflowSkill.active}
                        onClick={() => { setAttachMenuOpen(false); if (workflowSkill.active) workflowSkill.onRemove(); else void workflowSkill.onLoad() }}>
                        <span className="chat-input-menu-icon">{workflowSkill.loading ? <span className="task-status-spinner" aria-hidden="true" /> : <Icon name="workflow" size={14} strokeWidth={1.8} />}</span>
                        <span className="chat-input-menu-name">{t('chatInput.workflowMode')}</span>
                        {workflowSkill.active && <Icon name="check" size={13} className="chat-input-menu-check-icon" />}
                      </button>}
                      {plan && (
                        <button
                          type="button"
                          className="chat-input-menu-item"
                          data-selected={planActive}
                          disabled={plan.disabled}
                          onClick={() => {
                            setAttachMenuOpen(false)
                            plan.onChange(!planActive)
                          }}
                        >
                          <span className="chat-input-menu-icon">
                            <Icon name="lightbulb" size={14} strokeWidth={1.8} />
                          </span>
                          <span className="chat-input-menu-name">{t('chatInput.attachPlanMode')}</span>
                          {planActive && (
                            <Icon name="check" size={13} strokeWidth={2.2} className="chat-input-menu-check-icon" />
                          )}
                        </button>
                      )}
                      {goal && (
                        <button
                          type="button"
                          className="chat-input-menu-item"
                          data-selected={goal.active}
                          disabled={goal.disabled}
                          onClick={() => {
                            setAttachMenuOpen(false)
                            goal.onChange(!goal.active)
                          }}
                        >
                          <span className="chat-input-menu-icon">
                            <Icon name="radio" size={14} strokeWidth={1.8} />
                          </span>
                          <span className="chat-input-menu-name">{t('chatInput.attachGoalMode')}</span>
                          {goal.active && (
                            <Icon name="check" size={13} strokeWidth={2.2} className="chat-input-menu-check-icon" />
                          )}
                        </button>
                      )}
                  </ResponsivePopover>
                )}
              </div>
            </>
          )}
          {resetStep && (
            <button
              type="button"
              className="chat-input-pill chat-input-reset-step"
              data-reset-step
              data-active={resetStep.active}
              disabled={resetStep.disabled}
              onClick={() => resetStep.onChange(!resetStep.active)}
              aria-pressed={resetStep.active}
              title={resetStep.title ?? t('chatInput.resetStepTitle')}
            >
              <Icon name="radio" size={12} strokeWidth={1.8} />
              <span>{resetStep.label ?? t('chatInput.resetStep')}</span>
            </button>
          )}
          {prioritizePermissions && permissionControl}
          {workflowSkill && (workflowSkill.active || workflowSkill.loading) && <button
            type="button" className="chat-input-pill" data-kind="workflow-skill" data-active={workflowSkill.active}
            disabled={workflowSkill.disabled} title={t('chatInput.removeWorkflowSkill')}
            onClick={workflowSkill.onRemove}>
            {workflowSkill.loading ? <span className="task-status-spinner" aria-hidden="true" /> : <Icon name="workflow" size={12} strokeWidth={1.8} />}
            <span>{t('chatInput.workflowMode')}</span><Icon name="x" size={11} />
          </button>}
          {replacePlanWithReview && responseReview ? (
            <button type="button" className="chat-input-pill" data-kind="response-review" data-active="true"
              aria-label={t('chatResponseReview.title')} onClick={responseReview.open}>
              <Icon name="shield" size={12} strokeWidth={1.8}/>
              <span className="chat-response-review-toolbar-label">
                <span aria-hidden="true">{t('chatInput.planMode')}</span><span>{t('chatResponseReview.short')}</span>
              </span>
            </button>
          ) : plan && (
            <button
              type="button"
              className="chat-input-pill"
              data-kind="plan"
              data-active={planActive}
              disabled={plan.disabled}
              onClick={() => plan.onChange(!planActive)}
              aria-pressed={planActive}
              title={t('chatInput.planModeTitle')}
            >
              <Icon name="lightbulb" size={12} strokeWidth={1.8} color={planActive ? '#f5a623' : 'var(--meta)'} />
              <span>
                {t('chatInput.planMode')}
              </span>
            </button>
          )}
          {showReviewDirect && responseReview && <button type="button" className="chat-input-pill"
            data-kind="response-review" data-active={responseReview.enabled} aria-label={t('chatResponseReview.title')}
            onClick={responseReview.open}>
            <Icon name="shield" size={12} strokeWidth={1.8}/><span>{t('chatResponseReview.short')}</span>
          </button>}
          <div className="chat-input-toolbar-spacer" />
          <ChatInputUsage
            managed={quota === undefined && !(projectId || imageAttach?.projectId || config?.projectId || '').startsWith('share:')}
            projectId={projectId || imageAttach?.projectId || config?.projectId}
            selectedEngine={effectiveEngine}
            selectedProvider={config?.providerId || ''}
            conversationKey={sessionId || taskId || ''}
            active={quotaActive}
            context={context}
            contextDetailsTarget={contextDetailsTarget}
            quota={quota}
            onRefreshQuota={onRefreshQuota}
            quotaRefreshing={quotaRefreshing}
            compact={isCompact}
          />
          {config && (
            <div className="chat-input-config-anchor">
              <button
                type="button"
                className="chat-input-pill"
                data-kind="config"
                data-open={configOpen}
                disabled={config.disabled && !(permissionInConfig && !permission?.disabled)}
                onClick={() => { setConfigFocus(null); setConfigOpen((open) => !open) }}
                aria-expanded={configOpen}
                title={t('chatInput.engineModelTitle')}
              >
                {config.saving && <span className="task-status-spinner" aria-hidden="true" />}
                <Icon name="sparkles" size={11} strokeWidth={1.8} color="var(--accent)" />
                <span className="chat-input-config-engine" title={chainName}>{chainName ?? engineLabel(engineId)}</span>
                <span className="chat-input-config-separator">·</span>
                <span className="chat-input-config-model" title={config.model || undefined}>
                  {config.model || t(chainName ? 'modelOrchestration.follow' : 'chatInput.defaultModel')}
                </span>
                {(config.thinkingEffort || effectiveDefaultThinkingEffort) && (
                  <>
                    <span className="chat-input-config-separator">·</span>
                    <span className="chat-input-config-effort">
                      {thinkingEffortDisplay}
                    </span>
                  </>
                )}
                <Icon name="chevron-down" size={9} strokeWidth={2.5} className="chat-input-pill-chevron" />
              </button>
              {configOpen && (
                <ResponsivePopover title={t('chatInput.engineModelDialog')} onClose={() => setConfigOpen(false)} className="chat-input-config-menu">
                    {config.onReset && (
                      <button
                        type="button"
                        className="chat-input-menu-reset"
                        disabled={config.disabled}
                        onClick={() => { config.onReset?.(); setConfigOpen(false) }}
                      >
                        <Icon name="refresh" size={14} strokeWidth={2} />
                        {t('chatInput.resetDefault')}
                      </button>
                    )}
                    <CoordinatorConfigBar
                      projectId={config.projectId}
                      variant="menu"
                      menuFooter={permissionInConfig ? permissionControl : undefined}
                      autoOpenField={configFocus}
                      engines={config.engines}
                      engine={config.engine}
                      defaultEngine={config.defaultEngine}
                      model={config.model}
                      fastModel={config.fastModel}
                      visionModel={config.visionModel}
                      thinkingEffort={config.thinkingEffort}
                      defaultThinkingEffort={config.defaultThinkingEffort}
                      providers={config.providers}
                      providerId={config.providerId}
                      showVision={config.showVision}
                      disabled={config.disabled}
                      error={config.error}
                      notice={config.notice}
                      hint={config.hint}
                      engineTitle={config.engineTitle}
                      stepFields={config.stepFields}
                      permissionFields={config.permissionFields}
                      serviceTier={config.serviceTier}
                      onServiceTierChange={config.onServiceTierChange}
                      stepValues={config.stepValues}
                      onStepFieldChange={config.onStepFieldChange && ((key, value) => {
                        if (config.onStepFieldChange?.(key, value) === false) setConfigOpen(false)
                      })}
                      requireCoordinator={config.requireCoordinator}
                      allowDefault={config.allowDefault}
                      modelSource={config.modelSource}
                      onModelSourceChange={config.onModelSourceChange}
                      onEngineChange={(id) => {
                        const accepted = config.onEngineChange(id) !== false
                        if (accepted && id !== effectiveEngine) permission?.onChange('')
                        setConfigOpen(accepted)
                      }}
                      onProviderChange={(id) => { setConfigOpen((config.onProviderChange?.(id) ?? true) !== false) }}
                      onModelChange={config.onModelChange}
                      onFastModelChange={config.onFastModelChange}
                      onVisionModelChange={config.onVisionModelChange}
                      onThinkingEffortChange={config.onThinkingEffortChange}
                    />
                </ResponsivePopover>
              )}
            </div>
          )}
          {!permissionInConfig && !prioritizePermissions && permissionControl}
            {enhance && value.trim() && (
              enhance.enhancing ? (
                <span
                  className="task-status-spinner chat-input-enhance-spinner"
                  title={t('chatInput.enhancing')}
                  aria-label={t('chatInput.enhancing')}
                />
              ) : (
                <button
                  type="button"
                  className="chat-input-pill"
                  data-kind="enhance"
                  data-enhanced={enhance.enhanced}
                  disabled={running}
                  onClick={enhance.enhanced ? enhance.onRevert : enhance.onEnhance}
                  title={enhance.enhanced ? t('chatInput.enhanceRevert') : t('chatInput.enhancePrompt')}
                >
                  <Icon name={enhance.enhanced ? 'rotate-ccw' : 'sparkles'} size={12} strokeWidth={1.8} color={enhance.enhanced ? 'var(--meta)' : 'var(--accent)'} />
                  <span>
                    {enhance.enhanced ? t('chatInput.enhanceRevert') : t('chatInput.enhancePrompt')}
                  </span>
                </button>
              )
            )}
          </div>
          {voiceAllowed && (!isCompact || value.trim() || (running && allowSendWhileRunning)) && <VoiceMicrophone voice={voice} disabled={voiceDisabled} />}
          <button
            type="button"
            className="chat-input-send"
            data-state={stopped ? 'stopped' : showVoiceButton ? 'voice' : canSend ? 'active' : 'idle'}
            // Keep the tap target in place until release. Focusing the button
            // on press can dismiss the IME and move it before the click lands.
            onMouseDown={isCompact && !stopped ? (event) => {
              if (event.button === 0 && inputFocusedRef.current) event.preventDefault()
            } : undefined}
            onMouseUp={isCompact && !stopped ? (event) => {
              const field = composingFieldRef.current
              if (event.button !== 0 || !field || field.ownerDocument.activeElement !== field) return
              // End the active candidate before click reads the committed draft.
              field.blur()
              field.focus({ preventScroll: true })
            } : undefined}
            onClick={showVoiceButton ? () => void voice.start() : handleClick}
            disabled={buttonDisabled}
            aria-label={showVoiceButton ? t('speech.title') : stopped
              ? stopping ? t('chatInput.stopping') : t('common.stop')
              : canSend
                ? title || t('chatInput.send')
                : running
                  ? t('chatInput.generating')
                  : t('chatInput.send')}
            title={showVoiceButton ? t('speech.title') : stopped
              ? stopping ? t('chatInput.stopping') : (stopTitle ?? t('chatInput.stopGenerating'))
              : canSend
                ? title || t('chatInput.send')
                : running
                  ? t('chatInput.generating')
                  : title || t('chatInput.send')}
          >
            {showVoiceButton ? (
              <Icon name="mic" size={18} />
            ) : stopped && stopping ? (
              <span className="task-status-spinner" aria-hidden="true" />
            ) : stopped ? (
              <div className="chat-input-stop-glyph" />
            ) : running && !canSend ? (
              <span className="task-status-spinner" aria-hidden="true" />
            ) : (
              <SkinnedComposerSendIcon />
            )}
          </button>
        </div>
      </div>
      {previewImage && (
        <ImagePreview
          src={previewImage.url}
          alt={previewImage.alt}
          projectId={imageAttach?.projectId}
          onClose={() => setPreviewImage(null)}
        />
      )}
    </div>
  )
}

export default function SharedChatInput(props: ChatInputProps) {
  return <ChatInputCamera projectId={props.projectId || props.imageAttach?.projectId}
    ownerKey={`${props.projectId || props.imageAttach?.projectId || ''}:${props.taskId || props.sessionId || ''}`}
    content={props.value} onSend={props.onSend}>
    {send => <ChatInput {...props} onSend={send} />}
  </ChatInputCamera>
}
