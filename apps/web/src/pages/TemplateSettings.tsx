import { useFlowProposalConfirmation } from '../hooks/useFlowProposalConfirmation'
import SettingsHelpButton from '../components/SettingsHelpButton'
import { visibleTemplates } from '../utils/contentLocale'
import ResizablePanel from '../components/ResizablePanel'
import { useCallback, useEffect, useId, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import Button from '../components/Button'
import FlowCanvas, { type FlowCanvasHandle } from '../components/FlowCanvas'
import AiFlowEditorPanel from '../components/AiFlowEditorPanel'
import ConfirmDialog from '../components/ConfirmDialog'
import Field from '../components/Field'
import Input from '../components/Input'
import Icon from '../components/Icon'
import Textarea from '../components/Textarea'
import {
  fetchTemplates,
  invalidateTemplates,
  templateApi,
  type TemplateInfo,
} from '../api/client'
import { useI18n, localizeErrorDisplay } from '../i18n'
import { useProjectStore } from '../stores/projectStore'
import './TemplateSettings.css'

const TEMPLATE_ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/

/* ══════════════════════════════════════════
   Settings → Workflow Templates
   List / create / edit / delete workflow
   templates. Editing uses the reusable FlowCanvas
   (same canvas as the workflow editor) and saves
   via the daemon template API.
   ══════════════════════════════════════════ */

export default function TemplateSettings() {
  const { t, locale } = useI18n()
  const activeProject = useProjectStore((state) => state.activeProject)
  const [templates, setTemplates] = useState<TemplateInfo[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [editing, setEditing] = useState<TemplateInfo | null>(null)
  const [canvasDirty, setCanvasDirty] = useState(false)
  const [metaDirty, setMetaDirty] = useState(false)
  const [descriptionOpen, setDescriptionOpen] = useState(false)
  const descriptionId = useId()
  const [confirmClose, setConfirmClose] = useState(false)
  const [meta, setMeta] = useState({ id: '', name: '', description: '' })
  const [createOpen, setCreateOpen] = useState(false)
  const [newDraft, setNewDraft] = useState({ id: '', name: '', description: '' })
  const [createError, setCreateError] = useState('')
  const [creating, setCreating] = useState(false)
  const [deleting, setDeleting] = useState<TemplateInfo | null>(null)
  const [deletingBusy, setDeletingBusy] = useState(false)
  const [aiPanelOpen, setAiPanelOpen] = useState(false)
  const [aiGenBusy, setAiGenBusy] = useState(false)
  const [aiConfirmClose, setAiConfirmClose] = useState(false)
  const proposalConfirmation = useFlowProposalConfirmation(`template:${editing?.id}`)
  const canvasRef = useRef<FlowCanvasHandle>(null)

  // Dirty when either the canvas (FlowCanvas) or metadata (name/desc/id) changed
  const editorDirty = canvasDirty || metaDirty

  const requestCloseAiPanel = () => {
    if (aiGenBusy) { setAiConfirmClose(true); return }
    setAiPanelOpen(false)
  }

  const toggleAiPanel = () => {
    if (aiPanelOpen) {
      requestCloseAiPanel()
      return
    }
    setAiPanelOpen(true)
    setAiConfirmClose(false)
  }

  const refresh = useCallback(async (force = false) => {
    try {
      const { templates: list } = await fetchTemplates(force)
      setTemplates(list)
      setError('')
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : t('templateSettings.loadFailed'))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { void refresh() }, [refresh])

  const openEditor = async (template: TemplateInfo) => {
    setError('')
    try {
      const full = await templateApi.get(template.id)
      setEditing({ ...full, custom: Boolean(template.custom) })
      setMeta({
        id: full.id || '',
        name: full.name || '',
        description: full.description || '',
      })
      setCanvasDirty(false)
      setMetaDirty(false)
      setAiPanelOpen(false)
      setAiConfirmClose(false)
      proposalConfirmation.cancel()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : t('templateSettings.loadTemplateFailed'))
    }
  }

  const closeEditor = () => {
    setEditing(null)
    setDescriptionOpen(false)
    setCanvasDirty(false)
    setMetaDirty(false)
    setAiPanelOpen(false)
    setAiConfirmClose(false)
    proposalConfirmation.cancel()
  }

  const metaError = (() => {
    if (!editing) return ''
    const id = meta.id.trim()
    if (!id) return ''
    if (!TEMPLATE_ID_PATTERN.test(id)) {
      return t('templateSettings.idPattern')
    }
    if (templates.some((template) => template.id === id && template.id !== editing.id)) {
      return t('templateSettings.idDuplicate', { id })
    }
    return ''
  })()

  const saveTemplate = async (steps: any) => {
    const id = meta.id.trim()
    const name = meta.name.trim()
    if (!id) throw new Error(t('templateSettings.idRequired'))
    if (!TEMPLATE_ID_PATTERN.test(id)) {
      throw new Error(t('templateSettings.idPattern'))
    }
    if (!name) throw new Error(t('templateSettings.nameRequired'))
    if (id !== editing?.id && templates.some((template) => template.id === id)) {
      throw new Error(t('templateSettings.idDuplicate', { id }))
    }
    const description = meta.description.trim()
    await templateApi.save({ id, name, description, steps })
    setEditing((prev) => (prev ? { ...prev, id, name, description, steps, custom: true } : prev))
    setMeta((m) => ({ ...m, id, name, description }))
    setMetaDirty(false)
    invalidateTemplates()
    await refresh(true)
  }

  const createTemplate = async () => {
    const id = newDraft.id.trim()
    const name = newDraft.name.trim()
    const description = newDraft.description.trim()
    if (!id) { setCreateError(t('templateSettings.enterId')); return }
    if (!TEMPLATE_ID_PATTERN.test(id)) {
      setCreateError(t('templateSettings.idPatternShort'))
      return
    }
    if (templates.some((template) => template.id === id)) {
      setCreateError(t('templateSettings.idDuplicate', { id }))
      return
    }
    if (!name) { setCreateError(t('templateSettings.enterName')); return }
    setCreating(true)
    try {
      await templateApi.save({ id, name, description, steps: { nodes: [], connections: [] } })
      setCreateOpen(false)
      setNewDraft({ id: '', name: '', description: '' })
      setCreateError('')
      invalidateTemplates()
      await refresh(true)
      await openEditor({ id, name, description, nodeCount: 0, custom: true })
    } catch (reason) {
      setCreateError(reason instanceof Error ? reason.message : t('templateSettings.createFailed'))
    } finally {
      setCreating(false)
    }
  }

  const deleteTemplate = async () => {
    if (!deleting) return
    setDeletingBusy(true)
    try {
      await templateApi.del(deleting.id)
      setDeleting(null)
      invalidateTemplates()
      await refresh(true)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : t('templateSettings.deleteFailed'))
      setDeleting(null)
    } finally {
      setDeletingBusy(false)
    }
  }

  return (
    <div className="template-settings">
      <div className="template-settings-header">
        <div className="template-settings-heading">
          <h1 style={{ fontSize: 'calc(20px * var(--font-scale))', fontWeight: 650, marginBottom: 6 }}>{t('templateSettings.title')}<SettingsHelpButton section="templates" /></h1>
          <p style={{ color: 'var(--muted)', fontSize: 'calc(13px * var(--font-scale))' }}>
            {t('templateSettings.introPart1')} <code style={{ fontFamily: 'var(--font-mono)', fontSize: 'calc(13px * var(--font-scale))' }}>~/.workstep/data/templates/</code>{' '}
            {t('templateSettings.introPart2')}<code style={{ fontFamily: 'var(--font-mono)', fontSize: 'calc(13px * var(--font-scale))' }}>default: true</code>{t('templateSettings.introPart3')}
          </p>
        </div>
        <Button variant="primary" onClick={() => { setCreateOpen(true); setCreateError('') }}>
          {t('templateSettings.newTemplate')}
        </Button>
      </div>

      {error && (
        <div style={{ marginBottom: 12, fontSize: 'calc(13px * var(--font-scale))', color: 'var(--danger)' }}>{localizeErrorDisplay(error)}</div>
      )}

      {loading ? (
        <div style={{ padding: '18px 4px', fontSize: 'calc(13px * var(--font-scale))', color: 'var(--meta)' }}>{t('templateSettings.loading')}</div>
      ) : templates.length === 0 ? (
        <div style={{ padding: '18px 4px', fontSize: 'calc(13px * var(--font-scale))', color: 'var(--meta)' }}>{t('templateSettings.noTemplates')}</div>
      ) : (
        <div className="template-settings-list">
          {visibleTemplates(templates, locale).map((template) => (
            <div
              key={template.id}
              className="template-settings-card"
            >
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                  <span style={{ fontSize: 'calc(13px * var(--font-scale))', fontWeight: 600 }}>{template.name}</span>
                  <span style={{
                    fontSize: 'calc(11px * var(--font-scale))', padding: '1px 7px', borderRadius: 99, flexShrink: 0,
                    background: template.custom
                      ? (template.default
                        ? 'color-mix(in oklab, var(--success), transparent 90%)'
                        : 'color-mix(in oklab, var(--accent), transparent 88%)')
                      : 'var(--surface)',
                    color: template.custom ? (template.default ? 'var(--success)' : 'var(--accent)') : 'var(--muted)',
                    border: '1px solid var(--border-soft)',
                  }}>
                    {template.custom ? (template.default ? t('layout.default') : t('templateSettings.custom')) : t('templateSettings.builtin')}
                  </span>
                </div>
                {template.description && (
                  <div style={{ fontSize: 'calc(13px * var(--font-scale))', color: 'var(--meta)', marginTop: 3, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                    {template.description}
                  </div>
                )}
              </div>
              <span style={{ fontSize: 'calc(11px * var(--font-scale))', color: 'var(--meta)', flexShrink: 0 }}>{t('templateSettings.nodeCount', { count: template.nodeCount })}</span>
              <div className="template-settings-card-actions">
              <Button variant="ghost" style={{ height: 28, padding: '0 10px', fontSize: 'calc(13px * var(--font-scale))' }} onClick={() => void openEditor(template)}>
                {t('common.edit')}
              </Button>
              {template.custom && !template.default && (
                <Button variant="ghost" style={{ height: 28, padding: '0 10px', fontSize: 'calc(13px * var(--font-scale))', color: 'var(--danger)' }} onClick={() => setDeleting(template)}>
                  {t('common.delete')}
                </Button>
              )}
              </div>
            </div>
          ))}
        </div>
      )}

      {/* New template modal */}
      {createOpen && (
        <div className="modal-overlay" style={{ zIndex: 300 }} onClick={() => setCreateOpen(false)}>
          <ResizablePanel className="modal" style={{ width: 460 }} onClick={(e) => e.stopPropagation()}>
            <div className="modal-header">
              <span className="modal-title">{t('templateSettings.createTitle')}</span>
              <Button variant="icon" aria-label={t('common.close')} onClick={() => setCreateOpen(false)}>✕</Button>
            </div>
            <div className="modal-body">
              <Field label={t('templateSettings.idField')} htmlFor="tpl-id" error={createError}>
              <Input
                id="tpl-id"
                value={newDraft.id}
                onChange={(e) => { setNewDraft({ ...newDraft, id: e.target.value }); setCreateError('') }}
                placeholder={t('templateSettings.idPlaceholder')}
                autoFocus
              />
              </Field>
              <Field label={t('templateSettings.nameField')} htmlFor="tpl-name">
              <Input
                id="tpl-name"
                value={newDraft.name}
                onChange={(e) => { setNewDraft({ ...newDraft, name: e.target.value }); setCreateError('') }}
                placeholder={t('templateSettings.namePlaceholder')}
              />
              </Field>
              <Field label={t('templateSettings.descField')} htmlFor="tpl-desc">
              <Input
                id="tpl-desc"
                value={newDraft.description}
                onChange={(e) => { setNewDraft({ ...newDraft, description: e.target.value }); setCreateError('') }}
                placeholder={t('templateSettings.descPlaceholder')}
              />
              </Field>
            </div>
            <div className="modal-footer">
              <Button variant="ghost" onClick={() => setCreateOpen(false)}>{t('common.cancel')}</Button>
              <Button variant="primary" disabled={creating} loading={creating} onClick={() => void createTemplate()}>
                {t('templateSettings.createAndEdit')}
              </Button>
            </div>
          </ResizablePanel>
        </div>
      )}

      {/* Template editor overlay — portaled to body so the settings modal's
          overflow/backdrop-filter cannot clip the fullscreen canvas */}
      {editing && createPortal(
        <div className="template-editor-overlay">
          <div className="template-editor-meta">
            <Button
              className="template-editor-meta-back"
              variant="ghost"
              aria-label={t('templateSettings.backAria')}
              title={t('templateSettings.backTitle')}
              onClick={() => { if (editorDirty) { setConfirmClose(true); return } closeEditor() }}
            >
              {t('templateSettings.back')}
            </Button>
            <span className="template-editor-meta-title">
              {t('templateSettings.metaTitle')}
            </span>
            <div className="template-editor-meta-spacer" />
            <div className="template-editor-meta-fields">
              <Input
                className="template-editor-meta-id"
                value={meta.id}
                onChange={(e) => { setMeta({ ...meta, id: e.target.value }); setMetaDirty(true) }}
                placeholder={t('templateSettings.idPlaceholderShort')}
                title={t('templateSettings.idTitle')}
                spellCheck={false}
              />
              <Input
                className="template-editor-meta-name"
                value={meta.name}
                onChange={(e) => { setMeta({ ...meta, name: e.target.value }); setMetaDirty(true) }}
                placeholder={t('templateSettings.namePlaceholderShort')}
                title={t('templateSettings.nameTitle')}
              />
              <Button
                className="template-editor-description-toggle"
                size="sm"
                type="button"
                aria-label={t('templateSettings.descTitle')}
                aria-expanded={descriptionOpen}
                aria-controls={descriptionId}
                onClick={() => setDescriptionOpen((open) => !open)}
              >
                {t('templateSettings.descField')}
                <Icon name="chevron-down" size={14} />
              </Button>
            </div>
            {metaDirty && <span className="template-editor-meta-unsaved">{t('templateSettings.metaUnsaved')}</span>}
          </div>
          <div id={descriptionId} className="template-editor-description" hidden={!descriptionOpen}>
            <Textarea
              aria-label={t('templateSettings.descTitle')}
              rows={3}
              value={meta.description}
              onChange={(e) => { setMeta({ ...meta, description: e.target.value }); setMetaDirty(true) }}
              placeholder={t('templateSettings.descPlaceholderShort')}
            />
          </div>
          {metaError && (
            <div style={{
              padding: '6px 14px', fontSize: 'calc(13px * var(--font-scale))', color: 'var(--danger)', flexShrink: 0,
              background: 'color-mix(in oklab, var(--danger), transparent 92%)',
              borderBottom: '1px solid var(--border-soft)',
            }}>
              {localizeErrorDisplay(metaError)}
            </div>
          )}
          <div style={{ flex: 1, minHeight: 0, display: 'flex', alignItems: 'stretch' }}>
            <div style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column' }}>
              <FlowCanvas
                ref={canvasRef}
                initialSteps={editing.steps || { nodes: [], connections: [] }}
                onSave={saveTemplate}
                onDirtyChange={setCanvasDirty}
                showTemplatePicker={false}
                title={t('templateSettings.editorTitle')}
                saveLabel={t('flow.saveTemplate')}
                hint={null}
                toolbarMid={
                  <Button
                    variant="ghost"
                    title={t('templateSettings.aiEditTitle')}
                    aria-expanded={aiPanelOpen}
                    onClick={toggleAiPanel}
                    style={{ height: 28, fontSize: 'calc(13px * var(--font-scale))', whiteSpace: 'nowrap' }}
                  >
                    {t('canvas.aiEdit')}
                  </Button>
                }
              />
            </div>
            {aiPanelOpen && (
              <AiFlowEditorPanel
                projectId={activeProject?.id || ''}
                workflowId={`template:${editing.id}`}
                workflowName={meta.name}
                getCanvasSteps={() => canvasRef.current?.getSteps()}
                onPreview={(steps) => canvasRef.current?.previewSteps(steps)}
                onProposal={(steps) => {
                  if (canvasDirty) return proposalConfirmation.request(steps, () => canvasRef.current?.loadSteps(steps))
                  canvasRef.current?.loadSteps(steps)
                }}
                onRestore={(steps) => canvasRef.current?.loadSteps(steps)}
                onBusyChange={setAiGenBusy}
                onRequestClose={requestCloseAiPanel}
                title={t('templateSettings.aiEditTitle')}
              />
            )}
          </div>
        </div>,
        document.body,
      )}

      {createPortal(
        <>
          <ConfirmDialog
            open={aiConfirmClose}
            title={t('canvas.aiGeneratingTitle')}
            message={t('canvas.aiGeneratingMessage')}
            confirmText={t('common.close')}
            onConfirm={() => { setAiConfirmClose(false); setAiPanelOpen(false) }}
            onCancel={() => setAiConfirmClose(false)}
          />

          <ConfirmDialog
            open={proposalConfirmation.steps !== null}
            title={t('canvas.proposalOverwriteTitle')}
            message={t('canvas.proposalOverwriteMessage')}
            confirmText={t('canvas.applyProposal')}
            danger
            onConfirm={() => void proposalConfirmation.confirm()}
            onCancel={proposalConfirmation.cancel}
          />

          {/* Unsaved changes confirm */}
          <ConfirmDialog
            open={confirmClose}
            title={t('canvas.unsavedTitle')}
            message={t('templateSettings.unsavedMessage')}
            confirmText={t('layout.discardChanges')}
            danger
            onConfirm={() => { setConfirmClose(false); closeEditor() }}
            onCancel={() => setConfirmClose(false)}
          />

          {/* Delete template confirm */}
          <ConfirmDialog
            open={deleting !== null}
            title={t('templateSettings.deleteTitle')}
            message={deleting ? t('templateSettings.deleteMessage', { name: deleting.name }) : undefined}
            confirmText={t('common.delete')}
            danger
            onConfirm={() => void deleteTemplate()}
            onCancel={() => { if (!deletingBusy) setDeleting(null) }}
          />
        </>,
        document.body,
      )}
    </div>
  )
}
