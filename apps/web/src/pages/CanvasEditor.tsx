import './CanvasEditor.css'
import { useFlowProposalConfirmation } from '../hooks/useFlowProposalConfirmation'
import { useGatewayProjectPermissions } from '../hooks/useGatewayProjectPermissions'
import { useCompactLayout } from '../hooks/useCompactLayout'
import { useEffect, useRef, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import Button from '../components/Button'
import WorkflowDetailLoadStatus from '../components/WorkflowDetailLoadStatus'
import Icon from '../components/Icon'
import FlowCanvas, { type FlowCanvasHandle } from '../components/FlowCanvas'
import WorkflowDebugControls, { type WorkflowDebugHandle } from '../components/WorkflowDebugControls'
import AiFlowEditorPanel from '../components/AiFlowEditorPanel'
import ConfirmDialog from '../components/ConfirmDialog'
import Select from '../components/Select'
import { useProjectStore } from '../stores/projectStore'
import { useI18n, localizeErrorDisplay } from '../i18n'
import { useOnboardingStore } from '../stores/onboardingStore'
import { resolveCanvasProject } from '../utils/canvasProjectLoad'

/* ══════════════════════════════════════════
   Workflow editor page — project/workflow shell
   around the reusable FlowCanvas component.
   ══════════════════════════════════════════ */

function CanvasEditorInner() {
  const { t } = useI18n()
  const compact = useCompactLayout()
  const navigate = useNavigate()
  const [searchParams] = useSearchParams()
  const activeProject = useProjectStore((s) => s.activeProject)
  const { can, bound } = useGatewayProjectPermissions(activeProject?.id)
  const canEdit = can('workflow.edit')
  const setActiveProject = useProjectStore((s) => s.setActiveProject)
  const saveSteps = useProjectStore((s) => s.saveSteps)
  const fetchProjects = useProjectStore((s) => s.fetchProjects)
  const activeWorkflowId = useProjectStore(s => s.activeWorkflowId)
  const setActiveWorkflow = useProjectStore(s => s.setActiveWorkflow)
  const dirty = useProjectStore(s => s.canvasDirty)
  const setCanvasDirty = useProjectStore(s => s.setCanvasDirty)
  const wfParam = searchParams.get('workflow')
  const projectParam = searchParams.get('project')
  const activeWorkflow = activeProject?.workflows?.find((workflow) => workflow.id === activeWorkflowId)
  const [confirmLeave, setConfirmLeave] = useState(false)
  const [pendingWfId, setPendingWfId] = useState<string | null>(null)
  const [aiPanelOpen, setAiPanelOpen] = useState(false)
  const proposalConfirmation = useFlowProposalConfirmation(`${activeProject?.id}:${activeWorkflowId}`)
  const [aiGenBusy, setAiGenBusy] = useState(false)
  const [aiConfirmClose, setAiConfirmClose] = useState(false)
  const [aiApplyError, setAiApplyError] = useState('')
  const canvasRef = useRef<FlowCanvasHandle>(null)
  const debugRef = useRef<WorkflowDebugHandle>(null)
  const canDebug = canEdit && !bound && activeProject && activeProject.type !== 'remote' && activeWorkflowId
  const onboardingWorkflowId = useOnboardingStore((state) => state.workflowId)
  const canvasHintSeen = useOnboardingStore((state) => state.canvasHintSeen)
  const markCanvasHintSeen = useOnboardingStore((state) => state.markCanvasHintSeen)
  const showOnboardingHint = searchParams.get('onboarding') === '1'
    && !canvasHintSeen
    && activeWorkflowId === onboardingWorkflowId

  useEffect(() => {
    if (!projectParam) {
      const state = useProjectStore.getState()
      if (state.activeWorkflowId && state.activeProject?.steps === undefined && !state.workflowLoadError) {
        void state.setActiveWorkflow(state.activeWorkflowId)
      }
      return
    }

    let cancelled = false
    const doLoad = async () => {
      const state = useProjectStore.getState()
      const match = await resolveCanvasProject({
        projectName: projectParam,
        activeProject: state.activeProject,
        projects: state.projects,
        refreshProjects: fetchProjects,
        getProjects: () => useProjectStore.getState().projects,
      })
      if (match && !cancelled) {
        const current = useProjectStore.getState()
        const projectChanged = current.activeProject?.id !== match.id
        if (projectChanged) setActiveProject(match)
        const targetWf = wfParam
          ? match.workflows?.find(w => w.id === wfParam)
          : match.workflows?.find(w => w.is_default) || match.workflows?.[0]
        if (targetWf && (projectChanged || current.activeWorkflowId !== targetWf.id || current.activeProject?.steps === undefined)) {
          await setActiveWorkflow(targetWf.id)
        }
      }
    }
    void doLoad()
    return () => { cancelled = true }
  }, [projectParam, wfParam, activeProject?.id, activeWorkflowId, fetchProjects, setActiveProject, setActiveWorkflow])

  const switchWorkflow = (id: string) => {
    setActiveWorkflow(id || null)
    setCanvasDirty(false)
    navigate(`/canvas?project=${encodeURIComponent(activeProject?.name || '')}&workflow=${encodeURIComponent(id)}`, { replace: true })
  }

  const requestCloseAiPanel = () => {
    if (aiGenBusy) { setAiConfirmClose(true); return }
    setAiPanelOpen(false)
  }

  const toggleAiPanel = () => {
    if (!activeProject?.id) return
    if (aiPanelOpen) {
      requestCloseAiPanel()
      return
    }
    setAiPanelOpen(true)
    setAiConfirmClose(false)
  }

  const applyAiSteps = async (steps: any) => {
    if (!activeProject) return
    setAiApplyError('')
    canvasRef.current?.loadSteps(steps)
    if (!compact) return
    try {
      await saveSteps(activeProject.id, steps)
      setActiveProject({ ...activeProject, steps })
      setCanvasDirty(false)
    } catch (reason) {
      setAiApplyError(t('flow.saveFailed', {
        error: reason instanceof Error ? reason.message : t('flow.networkError'),
      }))
      return false
    }
  }

  if (activeWorkflowId && activeProject?.steps === undefined) {
    return <WorkflowDetailLoadStatus />
  }

  return (
    <div className={`canvas-editor-shell${aiPanelOpen ? ' canvas-editor-shell--assistant' : ''}`} style={{ position: 'relative', flex: 1, minHeight: 0, display: 'flex', flexDirection: 'row', alignItems: 'stretch' }}>
      <div className="canvas-editor-content" style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column' }}>
      <FlowCanvas
        toolbarLayout="workspace"
        readOnly={!canEdit}
        initialSteps={activeProject?.steps}
        projectId={activeProject?.id}
        workflowId={activeWorkflowId || undefined}
        onDirtyChange={setCanvasDirty}
        onSave={async (steps) => {
          if (!activeProject) return
          await saveSteps(activeProject.id, steps)
          setActiveProject({ ...activeProject, steps })
        }}
        toolbarLeft={
          <Button
            variant="ghost"
            aria-label={t('canvas.backBoardAria')}
            title={t('canvas.backBoardTitle')}
            onClick={() => {
              if (dirty) { setConfirmLeave(true); return }
              setCanvasDirty(false)
              navigate('/tasks')
            }}
            className="canvas-editor-back-button"
          >
            <Icon name="chevron-left" size={16} />
          </Button>
        }
        title={<div className="canvas-editor-workflow-heading">
          <span className="canvas-editor-workflow-caption">{t('flow.editorTitle')}</span>
          {(activeProject?.workflows || []).length > 1 ? <Select
            className="canvas-editor-workflow-select"
            aria-label={t('flow.editorTitle')}
            title={activeWorkflow?.name}
            value={activeWorkflowId || ''}
            onChange={e => {
              const id = e.target.value
              if (dirty) { setPendingWfId(id); return }
              switchWorkflow(id)
            }}
          >
            {(activeProject?.workflows || []).map(wf => <option key={wf.id} value={wf.id}>
              {wf.name}{wf.is_default ? t('canvas.defaultSuffix') : ''}
            </option>)}
          </Select> : <strong title={activeWorkflow?.name}>{activeWorkflow?.name || t('flow.editorTitle')}</strong>}
        </div>}
        toolbarMid={can('workflow.ai_edit') ? <Button
          variant="ghost"
          className="ai-flow-entry-button canvas-editor-assistant-button"
          title={activeProject?.id ? t('canvas.aiEditTitle') : t('canvas.aiEditNoProject')}
          disabled={!activeProject?.id || !canEdit}
          aria-label={t('canvas.aiEdit')}
          aria-expanded={aiPanelOpen}
          onClick={toggleAiPanel}
        ><Icon name="sparkles" size={14} /><span>{t('canvas.aiEdit')}</span></Button> : null}
        onDebugHistory={canDebug ? () => debugRef.current?.openHistory() : undefined}
        onDebugStep={canDebug ? nodeId => debugRef.current?.open(nodeId) : undefined}
        toolbarRight={canDebug
          ? <WorkflowDebugControls ref={debugRef} key={activeProject.id + ':' + activeWorkflowId} project={activeProject}
              sourceId={activeWorkflowId} showHistoryButton={false} readDraft={() => canvasRef.current?.getDraft()} /> : null}
        ref={canvasRef}
      />

      {showOnboardingHint && (
        <aside className="onboarding-canvas-hint" role="status">
          <div className="onboarding-canvas-hint-icon"><Icon name="workflow" size={18} strokeWidth={2} /></div>
          <div>
            <strong>{t('onboarding.canvasHintTitle')}</strong>
            <p>{t('onboarding.canvasHintBody')}</p>
            <Button variant="primary" onClick={markCanvasHintSeen}>{t('onboarding.canvasHintDismiss')}</Button>
          </div>
        </aside>
      )}

      </div>

      {/* Desktop: inline side panel. Mobile: full-screen editor overlay. */}
      {canEdit && can('workflow.ai_edit') && aiPanelOpen && <div className="ai-flow-editor-host">
        <AiFlowEditorPanel
          projectId={activeProject?.id || ''}
          workflowId={activeWorkflowId || undefined}
          workflowName={activeWorkflow?.name || ''}
          getCanvasSteps={() => canvasRef.current?.getSteps()}
          onPreview={(steps) => canvasRef.current?.previewSteps(steps)}
          onProposal={(steps) => {
            if (dirty && !compact) return proposalConfirmation.request(steps, () => applyAiSteps(steps))
            return applyAiSteps(steps)
          }}
          onRestore={(steps) => { void applyAiSteps(steps) }}
          onBusyChange={setAiGenBusy}
          onRequestClose={requestCloseAiPanel}
          title={t('canvas.aiEditFlowTitle')}
        />
        {aiApplyError && <div className="ai-flow-editor-error" role="alert">{localizeErrorDisplay(aiApplyError)}</div>}
      </div>}

      {/* AI panel: close while generating */}
      <ConfirmDialog
        open={aiConfirmClose}
        title={t('canvas.aiGeneratingTitle')}
        message={t('canvas.aiGeneratingMessage')}
        confirmText={t('common.close')}
        onConfirm={() => { setAiConfirmClose(false); setAiPanelOpen(false) }}
        onCancel={() => setAiConfirmClose(false)}
      />

      {/* AI proposal overwrites manual canvas edits */}
      <ConfirmDialog
        open={proposalConfirmation.steps !== null}
        title={t('canvas.proposalOverwriteTitle')}
        message={t('canvas.proposalOverwriteMessage')}
        confirmText={t('canvas.applyProposal')}
        danger
        onConfirm={() => void proposalConfirmation.confirm()}
        onCancel={proposalConfirmation.cancel}
      />

      {/* Unsaved changes confirm dialogs */}
      <ConfirmDialog
        open={confirmLeave}
        title={t('canvas.unsavedTitle')}
        message={t('canvas.unsavedLeaveMessage')}
        confirmText={t('canvas.leave')}
        onConfirm={() => { setConfirmLeave(false); setCanvasDirty(false); navigate('/tasks') }}
        onCancel={() => setConfirmLeave(false)}
      />
      <ConfirmDialog
        open={pendingWfId !== null}
        title={t('canvas.unsavedTitle')}
        message={t('canvas.unsavedSwitchMessage')}
        confirmText={t('canvas.switch')}
        onConfirm={() => { if (pendingWfId !== null) switchWorkflow(pendingWfId); setPendingWfId(null) }}
        onCancel={() => setPendingWfId(null)}
      />
    </div>
  )
}

export default function CanvasEditor() {
  return <CanvasEditorInner />
}
