import ProjectAuditSettings from './ProjectAuditSettings'
import { gatewayWorkspacePath } from '../utils/gatewayWorkspacePath'
import ProjectStorageSettings from './ProjectStorageSettings'
import ResizablePanel from './ResizablePanel'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  chatSessionApi,
  projectApi,
  type Project,
  type ProjectSettingsResult,
} from '../api/client'
import { useI18n, localizeErrorDisplay } from '../i18n'
import { useProjectStore } from '../stores/projectStore'
import { useChatListStore } from '../stores/chatSessionStore'
import Button from './Button'
import ConcurrencyLimitInput from './ConcurrencyLimitInput'
import Field from './Field'
import Input from './Input'
import MarkdownEditor from './MarkdownEditor'
import QuickButtonEditor, { type QuickButtonDraft, quickButtonToDraft, quickButtonFromDraft } from './QuickButtonEditor'
import SkillCenterSettings from '../pages/SkillCenterSettings'
import ProjectSharingTabs from './ProjectSharingTabs'
import { useProjectSettingsDraftGuard } from './useProjectSettingsDraftGuard'
import { useGatewayProjectPermissions } from '../hooks/useGatewayProjectPermissions'
import '../pages/SettingsPage.css'

interface ProjectSettingsPanelProps {
  project: Project | null
  onClose: () => void
  onProjectRenamed?: (name: string) => void
}

type TabKey = 'general' | 'assistant' | 'quickButtons' | 'skills' | 'concurrency' | 'share' | 'audit'

function randomId(): string {
  return `qb-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`
}

interface ConcurrencyDraft {
  maxTasks: string
  maxChats: string
  scheduleExempt: boolean
}

export default function ProjectSettingsPanel(props: ProjectSettingsPanelProps) {
  return <LocalProjectSettingsPanel {...props} />
}

function LocalProjectSettingsPanel({
  project,
  onClose,
  onProjectRenamed,
}: ProjectSettingsPanelProps) {
  const { t } = useI18n()
  const projectId = project?.id
  const { bound, can } = useGatewayProjectPermissions(projectId)
  const [activeTab, setActiveTab] = useState<TabKey>('general')

  // ── aggregate data ────────────────────────────────────────────────
  const [settings, setSettings] = useState<ProjectSettingsResult | null>(null)
  const [loadError, setLoadError] = useState('')
  const [loading, setLoading] = useState(false)
  const pendingLoad = useRef<string | null>(null)
  const currentProject = useRef(projectId)
  currentProject.current = projectId

  // ── general tab ───────────────────────────────────────────────────
  const [nameDraft, setNameDraft] = useState('')
  const [nameSaving, setNameSaving] = useState(false)
  const [nameError, setNameError] = useState('')
  const [nameSaved, setNameSaved] = useState(false)

  // ── assistant tab ─────────────────────────────────────────────────
  const [promptDraft, setPromptDraft] = useState('')
  const [reviewPromptDraft, setReviewPromptDraft] = useState<string | null>(null)
  const reviewPromptValue = reviewPromptDraft ?? ''
  const [promptSaving, setPromptSaving] = useState(false)
  const [promptError, setPromptError] = useState('')
  const [promptSaved, setPromptSaved] = useState(false)
  const [buttonsDraft, setButtonsDraft] = useState<QuickButtonDraft[]>([])
  const [buttonsSaving, setButtonsSaving] = useState(false)
  const [buttonsError, setButtonsError] = useState('')
  const [buttonsSaved, setButtonsSaved] = useState(false)
  const [selectedQuickButtonId, setSelectedQuickButtonId] = useState('')
  const saveQuickButtonsToStore = useChatListStore((state) => state.saveQuickButtons)

  // ── concurrency tab ───────────────────────────────────────────────
  const [concurrencyDraft, setConcurrencyDraft] = useState<ConcurrencyDraft>({
    maxTasks: '',
    maxChats: '',
    scheduleExempt: false,
  })
  const [concurrencySaving, setConcurrencySaving] = useState(false)
  const [concurrencyError, setConcurrencyError] = useState('')
  const [concurrencySaved, setConcurrencySaved] = useState(false)

  const { hasLoaded, markLoaded, markSaved, requestClose, confirmation } = useProjectSettingsDraftGuard(projectId,
    { name: nameDraft.trim(), prompt: promptDraft, reviewPrompt: reviewPromptValue, buttons: buttonsDraft, concurrency: concurrencyDraft },
    nameSaving || promptSaving || buttonsSaving || concurrencySaving, onClose)

  const tabs = useMemo(() => ([
    { key: 'general', label: t('projectSettings.tabs.general') },
    { key: 'assistant', label: t('projectSettings.tabs.assistant') },
    { key: 'quickButtons', label: t('projectSettings.tabs.quickButtons') },
    { key: 'skills', label: t('skillCenter.nav') },
    { key: 'concurrency', label: t('projectSettings.tabs.concurrency') },
    ...(!bound && project?.type !== 'remote' && !gatewayWorkspacePath()
      ? [{ key: 'audit' as const, label: t('projectAudit.title') }] : []),
    ...(project?.type !== 'remote'
      ? [{ key: 'share' as const, label: t('projectSettings.tabs.share') }] : []),
  ] as { key: TabKey; label: string }[]).filter(tab => tab.key === 'general' || tab.key === 'share' || tab.key === 'audit'
    || can(tab.key === 'assistant' ? 'session.config' : tab.key === 'quickButtons' ? 'action.manage'
      : tab.key === 'skills' ? 'skill.read' : 'project.settings')), [t, project?.type, can, bound])
  const visibleTab = tabs.some(tab => tab.key === activeTab) ? activeTab : 'general'
  const needsSettings = !bound || ['assistant', 'quickButtons', 'concurrency'].includes(visibleTab)

  useEffect(() => {
    if (activeTab === 'share' && project?.type === 'remote') setActiveTab('general')
  }, [activeTab, project?.type])

  const loadSettings = useCallback(async () => {
    if (!projectId || !needsSettings || hasLoaded(projectId) || pendingLoad.current === projectId) return
    pendingLoad.current = projectId
    setLoading(true)
    setLoadError('')
    try {
      const result = await projectApi.settings(projectId, !bound)
      if (currentProject.current !== projectId) return
      setSettings(result)
      setNameDraft(result.name)
      setPromptDraft(result.chat_system_prompt || '')
      setReviewPromptDraft(result.chat_review_prompt || null)
      const quickButtons = (result.quick_buttons || []).map((button: any) => quickButtonToDraft({ ...button, id: button.id || randomId() }))
      setButtonsDraft(quickButtons)
      setSelectedQuickButtonId(quickButtons[0]?.id || '')
      const override = result.concurrency?.project
      const effective = result.concurrency?.effective
      const concurrency = {
        maxTasks: String(override?.max_tasks ?? effective?.max_tasks ?? 0),
        maxChats: String(override?.max_chats ?? effective?.max_chats ?? 0),
        scheduleExempt: override?.schedule_exempt ?? effective?.schedule_exempt ?? false,
      }
      setConcurrencyDraft(concurrency)
      markLoaded(projectId, { name: result.name.trim(), prompt: result.chat_system_prompt || '', reviewPrompt: result.chat_review_prompt || '', buttons: quickButtons, concurrency })
    } catch (reason) {
      if (currentProject.current === projectId) setLoadError(reason instanceof Error ? reason.message : t('projectSettings.loadFailed'))
    } finally {
      if (pendingLoad.current === projectId) pendingLoad.current = null
      if (currentProject.current === projectId) setLoading(false)
    }
  }, [projectId, t, bound, needsSettings, hasLoaded, markLoaded])

  useEffect(() => {
    void loadSettings()
  }, [loadSettings])

  if (!project) return null

  // ── save handlers ─────────────────────────────────────────────────

  const saveName = async () => {
    if (!can('project.settings') || bound || !project || project.type === 'remote' || nameSaving) return
    const trimmed = nameDraft.trim()
    if (!trimmed || trimmed === project.name) {
      setNameError('')
      return
    }
    setNameSaving(true)
    setNameError('')
    setNameSaved(false)
    try {
      await useProjectStore.getState().renameProject(project.path, trimmed)
      markSaved('name', trimmed)
      setNameSaved(true)
      onProjectRenamed?.(trimmed)
    } catch (reason) {
      setNameError(reason instanceof Error ? reason.message : t('projectSettings.saveFailed'))
    } finally {
      setNameSaving(false)
    }
  }

  const promptChanged = promptDraft !== (settings?.chat_system_prompt || '')
  const reviewPromptChanged = reviewPromptValue !== (settings?.chat_review_prompt || '')
  const savePrompts = async () => {
    if (!can('session.config') || !projectId || promptSaving) return
    setPromptSaving(true)
    setPromptError('')
    setPromptSaved(false)
    try {
      const saved = await chatSessionApi.saveProjectPrompts(projectId, {
        prompt: promptChanged ? promptDraft : undefined,
        review_prompt: reviewPromptChanged ? reviewPromptValue : undefined,
      })
      if (currentProject.current !== projectId) return
      const prompt = saved.prompt ?? promptDraft
      const reviewPrompt = saved.review_prompt ?? reviewPromptValue
      setPromptDraft(prompt)
      setReviewPromptDraft(reviewPrompt || null)
      setSettings(current => current && { ...current, chat_system_prompt: prompt, chat_review_prompt: reviewPrompt })
      markSaved('prompt', prompt)
      markSaved('reviewPrompt', reviewPrompt)
      setPromptSaved(true)
    } catch (reason) {
      setPromptError(reason instanceof Error ? reason.message : t('projectSettings.saveFailed'))
    } finally {
      setPromptSaving(false)
    }
  }

  const saveQuickButtons = async () => {
    if (!can('action.manage') || !projectId || buttonsSaving) return
    for (const button of buttonsDraft) {
      if (!button.label.trim()) {
        setSelectedQuickButtonId(button.id)
        setButtonsError(t('chatSession.buttonLabelRequired'))
        return
      }
      if (button.kind === 'action' && (!button.actionId.trim() || !button.scriptPath.trim())) {
        setSelectedQuickButtonId(button.id)
        setButtonsError('Please set the Action ID and select the script file first')
        return
      }
    }
    setButtonsSaving(true)
    setButtonsError('')
    setButtonsSaved(false)
    try {
      const savedButtons = await saveQuickButtonsToStore(
        projectId,
        buttonsDraft.map(quickButtonFromDraft),
      )
      const savedDraft = savedButtons.map(quickButtonToDraft)
      markSaved('buttons', savedDraft)
      setButtonsDraft(savedDraft)
      setButtonsSaved(true)
    } catch (reason) {
      setButtonsError(reason instanceof Error ? reason.message : t('projectSettings.saveFailed'))
    } finally {
      setButtonsSaving(false)
    }
  }

  const concurrencyValid = /^\d+$/.test(concurrencyDraft.maxTasks.trim()) && /^\d+$/.test(concurrencyDraft.maxChats.trim())
  const saveConcurrency = async () => {
    if (!can('project.settings') || !projectId || concurrencySaving) return
    const parseLimit = (value: string): number => {
      const trimmed = value.trim()
      if (trimmed === '') return NaN
      return /^\d+$/.test(trimmed) ? Number(trimmed) : NaN
    }
    const maxTasks = parseLimit(concurrencyDraft.maxTasks)
    const maxChats = parseLimit(concurrencyDraft.maxChats)
    if (Number.isNaN(maxTasks) || Number.isNaN(maxChats)) {
      setConcurrencyError(t('projectSettings.concurrency.invalidNumber'))
      return
    }
    setConcurrencySaving(true)
    setConcurrencyError('')
    setConcurrencySaved(false)
    try {
      const result = await projectApi.setConcurrency(projectId, {
        maxTasks,
        maxChats,
        scheduleExempt: concurrencyDraft.scheduleExempt,
      })
      const override = result.project
      const savedConcurrency = {
        maxTasks: String(override.max_tasks ?? 0),
        maxChats: String(override.max_chats ?? 0),
        scheduleExempt: override.schedule_exempt === true,
      }
      markSaved('concurrency', savedConcurrency)
      setConcurrencyDraft(savedConcurrency)
      setConcurrencySaved(true)
    } catch (reason) {
      setConcurrencyError(reason instanceof Error ? reason.message : t('projectSettings.saveFailed'))
    } finally {
      setConcurrencySaving(false)
    }
  }

  const effective = settings?.concurrency?.effective
  const formatEffective = (value: number) =>
    value === 0 ? t('projectSettings.concurrency.unlimited') : String(value)

  const tabBodyStyle: React.CSSProperties = {
    display: 'flex',
    flexDirection: 'column',
    gap: 14,
  }

  return (
    <>
    {confirmation}
    <div className="modal-overlay settings-dialog-overlay" onClick={requestClose}>
      <ResizablePanel
        className="modal settings-dialog-panel"
        role="dialog"
        aria-modal="true"
        aria-label={`${t('projectSettings.title')} · ${project.name}`}
        onClick={(event) => event.stopPropagation()}
      >
        <div className="modal-header" style={{ flexShrink: 0, paddingLeft: 20 }}>
          <span className="modal-title">{t('projectSettings.title')} · {project.name}</span>
          <Button variant="icon" aria-label={t('common.close')} onClick={requestClose}>✕</Button>
        </div>
        <div className="project-settings-layout" style={{ display: 'flex', flex: 1, minHeight: 0 }}>
          {/* ── left index ── */}
          <nav
            aria-label={t('projectSettings.title')}
            style={{
              width: 190, flexShrink: 0, borderRight: '1px solid var(--border-soft)',
              padding: '12px 10px', display: 'flex', flexDirection: 'column', gap: 2,
              overflowY: 'auto',
            }}
          >
            {tabs.map((tab) => (
              <button
                key={tab.key}
                type="button"
                onClick={() => setActiveTab(tab.key)}
                aria-current={visibleTab === tab.key ? 'page' : undefined}
                style={{
                  display: 'flex', alignItems: 'center', gap: 9, width: '100%', border: 'none',
                  borderRadius: 8, padding: '8px 10px', cursor: 'pointer', textAlign: 'left',
                  background: visibleTab === tab.key ? 'var(--bg)' : 'transparent',
                  color: visibleTab === tab.key ? 'var(--fg)' : 'var(--muted)',
                  fontSize: 'calc(13px * var(--font-scale))', fontWeight: visibleTab === tab.key ? 650 : 500,
                }}
              >
                {tab.label}
              </button>
            ))}
          </nav>
          {/* ── right scrollable content ── */}
          <section
            aria-label={tabs.find((tab) => tab.key === visibleTab)?.label}
            style={{ flex: 1, minWidth: 0, padding: '16px 22px 22px', overflowY: 'auto' }}
          >
            <div style={{
              fontSize: 'calc(15px * var(--font-scale))', fontWeight: 700, fontFamily: 'var(--font-display)',
              color: 'var(--fg)', marginBottom: 14, flexShrink: 0,
            }}>
              {tabs.find((tab) => tab.key === visibleTab)?.label}
            </div>
            {loadError && (
              <div role="status" style={{ color: 'var(--danger)', fontSize: 'calc(12px * var(--font-scale))', marginBottom: 12 }}>
                {localizeErrorDisplay(loadError)}
              </div>
            )}
            {loading && !settings ? (
              <div style={{ color: 'var(--muted)', fontSize: 'calc(13px * var(--font-scale))' }}>
                {t('common.loading')}
              </div>
            ) : visibleTab === 'general' ? (
              <div style={tabBodyStyle}>
                {!bound && project.type !== 'remote' && <ProjectStorageSettings projectId={project.id} />}
                {bound || !can('project.settings') ? <p>{t('projectSettings.general.name')}：{project.name}</p> : <Field label={t('projectSettings.general.name')} error={nameError || undefined}>
                  <div style={{ display: 'flex', gap: 8 }}>
                    <Input
                      value={project.type === 'remote' ? project.name : nameDraft}
                      disabled={project.type === 'remote'}
                      onChange={(event) => { setNameDraft(event.target.value); setNameError(''); setNameSaved(false) }}
                      placeholder={t('projectSettings.general.namePlaceholder')}
                      style={{ flex: 1 }}
                    />
                    <Button
                      variant="primary"
                      loading={nameSaving}
                      disabled={project.type === 'remote' || !nameDraft.trim() || nameDraft.trim() === project.name}
                      onClick={() => void saveName()}
                    >
                      {t('common.save')}
                    </Button>
                  </div>
                  {nameSaved && (
                    <div role="status" style={{ color: 'var(--success)', fontSize: 'calc(12px * var(--font-scale))' }}>
                      {t('projectSettings.general.nameSaved')}
                    </div>
                  )}
                </Field>}
                {!bound && <Field label={t('projectSettings.general.path')}>
                  <div style={{
                    padding: '9px 12px', borderRadius: 8, border: '1px solid var(--border)',
                    background: 'var(--surface)', color: 'var(--muted)',
                    fontSize: 'calc(12px * var(--font-scale))', fontFamily: 'var(--font-mono)',
                    wordBreak: 'break-all',
                  }}>
                    {project.path}
                  </div>
                </Field>}
              </div>
            ) : visibleTab === 'assistant' ? (
              <div style={tabBodyStyle}>
                <Field
                  label={t('projectSettings.assistant.systemPrompt')}
                  help={t('projectSettings.assistant.systemPromptHint')}
                  htmlFor="project-chat-system-prompt"
                >
                  <MarkdownEditor
                    id="project-chat-system-prompt"
                    value={promptDraft}
                    onChange={(value) => { setPromptDraft(value); setPromptError(''); setPromptSaved(false) }}
                    projectId={projectId}
                    imagePrefix="system-prompt"
                    placeholder={t('chatSession.systemPromptPlaceholder')}
                    minHeight={180}
                    maxHeight={300}
                    disabled={promptSaving}
                  />
                </Field>
                <Field label={t('projectSettings.assistant.reviewPrompt')} htmlFor="project-chat-review-prompt"
                  error={promptError || undefined}>
                  <MarkdownEditor
                    id="project-chat-review-prompt"
                    value={reviewPromptDraft ?? t('chatResponseReview.defaultRequirements')}
                    onChange={(value) => { setReviewPromptDraft(value); setPromptError(''); setPromptSaved(false) }}
                    placeholder=""
                    allowAttachments={false}
                    maxLength={20000}
                    disabled={promptSaving}
                  />
                </Field>
                <div className="settings-prompt-actions">
                  <Button variant="primary" loading={promptSaving} disabled={!promptChanged && !reviewPromptChanged}
                    onClick={() => void savePrompts()}>
                    {t('common.save')}
                  </Button>
                  {promptSaved && <span className="settings-prompt-saved" role="status">{t('projectSettings.assistant.promptSaved')}</span>}
                </div>
              </div>
            ) : visibleTab === 'quickButtons' ? (
              <QuickButtonEditor
                projectId={projectId || ''}
                buttons={buttonsDraft}
                onChange={setButtonsDraft}
                selectedId={selectedQuickButtonId}
                onSelect={setSelectedQuickButtonId}
                onSave={() => void saveQuickButtons()}
                saving={buttonsSaving}
                saved={buttonsSaved}
                error={buttonsError}
                onEdited={() => { setButtonsError(''); setButtonsSaved(false) }}
              />
            ) : visibleTab === 'audit' ? (
              <ProjectAuditSettings key={project.id} projectId={project.id} />
            ) : visibleTab === 'skills' ? (
              <SkillCenterSettings project={project} embedded onConversationStarted={onClose} />
            ) : visibleTab === 'concurrency' ? (
              <div style={tabBodyStyle}>
                <p style={{ margin: 0, color: 'var(--muted)', fontSize: 'calc(12px * var(--font-scale))' }}>
                  {t('projectSettings.concurrency.hint')}
                </p>
                <div style={{
                  display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: 12,
                }}>
                  <Field
                    label={t('projectSettings.concurrency.maxTasks')}
                    help={t('projectSettings.concurrency.projectLevelHint')}
                    error={concurrencyError || undefined}
                  >
                    <ConcurrencyLimitInput
                      id="project-max-tasks"
                      value={concurrencyDraft.maxTasks}
                      unlimitedLabel={t('projectSettings.concurrency.unlimited')}
                      onValueChange={(value) => { setConcurrencyDraft((current) => ({ ...current, maxTasks: value })); setConcurrencySaved(false) }}
                    />
                  </Field>
                  <Field
                    label={t('projectSettings.concurrency.maxChats')}
                    help={t('projectSettings.concurrency.projectLevelHint')}
                  >
                    <ConcurrencyLimitInput
                      id="project-max-chats"
                      value={concurrencyDraft.maxChats}
                      unlimitedLabel={t('projectSettings.concurrency.unlimited')}
                      onValueChange={(value) => { setConcurrencyDraft((current) => ({ ...current, maxChats: value })); setConcurrencySaved(false) }}
                    />
                  </Field>
                </div>
                <Field label={t('projectSettings.concurrency.scheduleExempt')} help={t('projectSettings.concurrency.scheduleExemptHint')}>
                  <label style={{ display: 'inline-flex', alignItems: 'center', gap: 8, cursor: 'pointer' }}>
                    <input
                      type="checkbox"
                      role="switch"
                      checked={concurrencyDraft.scheduleExempt}
                      onChange={(event) => setConcurrencyDraft((current) => ({ ...current, scheduleExempt: event.target.checked }))}
                      style={{ width: 16, height: 16, accentColor: 'var(--accent)' }}
                    />
                    <span style={{ fontSize: 'calc(13px * var(--font-scale))', color: 'var(--fg)' }}>
                      {t('projectSettings.concurrency.scheduleExempt')}
                    </span>
                  </label>
                </Field>
                {effective && (
                  <div style={{
                    borderRadius: 10, padding: '10px 14px',
                    background: 'color-mix(in oklab, var(--accent), transparent 93%)',
                    border: '1px solid color-mix(in oklab, var(--accent), transparent 78%)',
                  }}>
                    <div style={{ fontSize: 'calc(12px * var(--font-scale))', fontWeight: 650, color: 'var(--fg)', marginBottom: 6 }}>
                      {t('projectSettings.concurrency.effective')}
                    </div>
                    <div style={{ display: 'flex', gap: 20, flexWrap: 'wrap', fontSize: 'calc(12px * var(--font-scale))', color: 'var(--fg-2)' }}>
                      <span>
                        {t('projectSettings.concurrency.maxTasks')}：
                        <strong>{formatEffective(effective.max_tasks)}</strong>
                      </span>
                      <span>
                        {t('projectSettings.concurrency.maxChats')}：
                        <strong>{formatEffective(effective.max_chats)}</strong>
                      </span>
                      <span>
                        {t('projectSettings.concurrency.scheduleExempt')}：
                        <strong>{effective.schedule_exempt ? t('common.yes') : t('common.no')}</strong>
                      </span>
                    </div>
                  </div>
                )}
                <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                  <Button variant="primary" loading={concurrencySaving} disabled={!concurrencyValid} onClick={() => void saveConcurrency()}>
                    {t('projectSettings.concurrency.save')}
                  </Button>
                  {concurrencySaved && (
                    <span role="status" style={{ color: 'var(--success)', fontSize: 'calc(12px * var(--font-scale))' }}>
                      {t('projectSettings.concurrency.saved')}
                    </span>
                  )}
                </div>
              </div>
            ) : (
              <ProjectSharingTabs projectId={projectId || ''} />
            )}
          </section>
        </div>
      </ResizablePanel>
    </div>
    </>
  )
}
