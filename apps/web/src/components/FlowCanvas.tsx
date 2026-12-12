import { useCompactLayout } from '../hooks/useCompactLayout'
import MobileSheet from './MobileSheet'
import FlowBookmark, { BookmarkContext, loadBookmarks, saveBookmarks } from './FlowBookmark'
import { useOrchestrationConfig } from '../hooks/useOrchestrationConfig'
import { createContext, useContext, forwardRef, useCallback, useEffect, useImperativeHandle, useRef, useState, type Ref } from 'react'
import Button from './Button'
import { FlowCanvasWorkspaceToolbar, FlowCanvasEditTools, type FlowCanvasToolbarActions } from './FlowCanvasToolbar'
import ConfirmDialog from './ConfirmDialog'
import {
  ReactFlow, Controls, Background, Panel, addEdge,
  useNodesState, useEdgesState,
  type Node, type Edge, type Connection, type NodeTypes,
  Handle, Position, useReactFlow, ReactFlowProvider,
} from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import {
  engineApi,
  type EngineInfo,
} from '../api/client'
import { DEFAULT_OUTPUT_TYPE } from '../config/outputTypes'
import { DEFAULT_EXECUTION_ENGINE, publishEngineMetadata } from '../engineMeta'
import { copyText } from '../utils/clipboard'
import { useI18n } from '../i18n'
import { useEngineRevision } from '../stores/engineAvailabilityStore'
import { findWorkflowExecutionWarnings, type WorkflowExecutionWarning } from '../utils/workflowExecutionWarnings'
import WorkflowExecutionWarningDialog from './WorkflowExecutionWarningDialog'
import { STEP_TYPE_PATTERN, randomStepColor, DEFAULT_MAX_RETURN_ROUNDS, emptyReview, normalizeMaxReturnRounds, canvasToFlowNodes, canvasToFlowEdges, loadCanvasData, type StepNodeData } from './flowCanvasData'
import NodeConfigPanel from './NodeConfigPanel'
import FlowNodeCopyDialog from './FlowNodeCopyDialog'
import FlowTemplateDialog from './FlowTemplateDialog'
import FlowCanvasJsonDialogs from './FlowCanvasJsonDialogs'
import './FlowCanvas.css'
import './FlowProposalPreview.css'
import FlowProposalBadge from './FlowProposalBadge'
import Spinner from './Spinner'
import { useFlowProposalPreview } from '../hooks/useFlowProposalPreview'
import { layoutProposalNodes } from '../utils/flowProposalPreview'

/* ══════════════════════════════════════════
   Reusable flow canvas editor — shared by the
   workflow editor page and the settings template
   editor. Owns nodes/edges state, dirty tracking,
   import/export and the node config panel.
   ══════════════════════════════════════════ */

/* ══════════════════════════════════════════
   Step Node component
   ══════════════════════════════════════════ */

const handleStyle: React.CSSProperties = {
  width: 10, height: 10, background: 'var(--bg)', border: '2px solid var(--border)',
  transform: 'translateY(-50%)',
}

/* ── Port layout constants ── */
const NODE_WIDTH = 280
const HEADER_H = 56
const PROMPT_H = 28
const PORT_ROW_H = 20
const SUB_ROW_H = 16
const PORT_PAD = 8

const ChainConfig = createContext<ReturnType<typeof useOrchestrationConfig>>(undefined)

function StepNode({ data }: { data: StepNodeData }) {
  const { t } = useI18n()
  const isDispatch = data.kind === 'task_dispatch'
  const config = useContext(ChainConfig)
  const source = data.config?.model_source
  const chainName = source === 'orchestration' ? t('modelOrchestration.defaultChain')
    : source?.startsWith('orchestration:')
      ? config?.chains?.find(chain => 'orchestration:' + chain.id === source)?.name
        ?? t(config ? 'modelOrchestration.deletedChain' : 'coord.modelSourceOrchestration')
      : ''
  const engineText = isDispatch
    ? t('flow.newDispatchStep')
    : chainName || data.engine || t('settings.defaultExecutionEngine')
  const hasPrompt = !!data.prompt && !isDispatch
  const topOffset = (hasPrompt ? HEADER_H + PROMPT_H : HEADER_H) + PORT_PAD

  // Calculate Y for each input handle + collect sub-output Y positions
  const inputYs: number[] = []
  const subOutputYs: number[] = [] // flat list of all sub-output Y centers
  let cursor = topOffset
  data.inputs.forEach((inp) => {
    inputYs.push(cursor + PORT_ROW_H / 2)
    cursor += PORT_ROW_H
    inp.outputs.forEach(() => {
      subOutputYs.push(cursor + SUB_ROW_H / 2)
      cursor += SUB_ROW_H
    })
  })

  // Legacy/source stages may declare outputs without input-owned rows.
  const standaloneOutputs = subOutputYs.length ? [] : data.outputs
  const outputYs = [...subOutputYs]
  standaloneOutputs.forEach(() => {
    outputYs.push(cursor + SUB_ROW_H / 2)
    cursor += SUB_ROW_H
  })

  const totalH = Math.max(cursor + PORT_PAD, topOffset + 20)

  return (
    <div style={{
      width: NODE_WIDTH, height: totalH,
      background: 'var(--bg)',
      border: `1.5px solid ${data.color || 'var(--border)'}`,
      borderRadius: 'var(--radius-md)',
      boxShadow: '0 2px 8px rgba(0,0,0,0.06)',
      fontFamily: 'var(--font-body)', position: 'relative',
    }}>
      <FlowProposalBadge data={data} />
      {/* Input handles — one per input */}
      {inputYs.length > 0
        ? inputYs.map((y, i) => (
            <Handle key={`in-${i}`} id={`in-${i}`} type="target" position={Position.Left}
              style={{ ...handleStyle, top: y }} />
          ))
        : <Handle id="in-0" type="target" position={Position.Left} style={{ ...handleStyle, top: '50%' }} />
      }
      {/* Output handles — one per sub-output, aligned to sub-output rows */}
      {!isDispatch && (outputYs.length > 0
        ? outputYs.map((y, i) => (
            <Handle key={`out-${i}`} id={`out-${i}`} type="source" position={Position.Right}
              style={{ ...handleStyle, top: y }} />
          ))
        : <Handle id="out-0" type="source" position={Position.Right} style={{ ...handleStyle, top: '50%' }} />
      )}

      {/* Header */}
      <div style={{ height: HEADER_H, padding: '0 12px', borderBottom: '1px solid var(--border-soft)', display: 'flex', alignItems: 'center', gap: 8 }}>
        <div style={{ width: 24, height: 24, flexShrink: 0, borderRadius: 6, background: `${data.color}20`, color: data.color, display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: 'calc(13px * var(--font-scale))', fontWeight: 600 }}>
          {data.label.charAt(0)}
        </div>
        <span title={data.label} style={{ fontSize: 'calc(13px * var(--font-scale))', fontWeight: 600, lineHeight: 1.3, flex: 1, minWidth: 0, whiteSpace: 'normal', overflowWrap: 'anywhere' }}>{data.label}</span>
        <span title={engineText} style={{ maxWidth: 96, flexShrink: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', fontSize: 'calc(11px * var(--font-scale))', padding: '2px 6px', borderRadius: 4, background: 'var(--surface)', color: 'var(--muted)' }}>{engineText}</span>
      </div>

      {hasPrompt && (
        <div style={{ height: PROMPT_H, padding: '0 12px', fontSize: 'calc(11px * var(--font-scale))', color: 'var(--muted)', borderBottom: '1px solid var(--border-soft)', display: 'flex', alignItems: 'center', overflow: 'hidden', whiteSpace: 'nowrap', textOverflow: 'ellipsis' }}>
          {data.prompt.substring(0, 50)}{data.prompt.length > 50 ? '...' : ''}
        </div>
      )}

      {/* Input labels + sub-output labels — absolute positioned */}
      {standaloneOutputs.map((output, index) => (
        <div key={`output-${index}`} className="flow-standalone-output"
          style={{ top: outputYs[index] - SUB_ROW_H / 2 }}>
          <span>↳</span><span className="flow-standalone-output-name">{output.name}</span><span>{output.type}</span>
        </div>
      ))}
      {data.inputs.map((inp, i) => {
        const labelTop = inputYs[i] - PORT_ROW_H / 2
        return (
          <div key={`inp-${i}`}>
            {/* Input row */}
            <div style={{ position: 'absolute', top: labelTop, left: 14, right: 14, height: PORT_ROW_H, display: 'flex', alignItems: 'center', gap: 4, fontSize: 'calc(11px * var(--font-scale))', color: 'var(--muted)' }}>
              <div style={{ width: 6, height: 6, borderRadius: '50%', background: 'var(--accent)', flexShrink: 0 }} />
              <span style={{ flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{inp.name}</span>
              <span style={{ fontSize: 'calc(11px * var(--font-scale))', color: 'var(--meta)', background: 'var(--surface)', padding: '0 3px', borderRadius: 2 }}>{inp.type}</span>
            </div>
            {/* Sub-output rows */}
            {inp.outputs.map((sub, j) => {
              let subTop = labelTop + PORT_ROW_H
              for (let k = 0; k < j; k++) subTop += SUB_ROW_H
              return (
                <div key={`sub-${j}`} style={{ position: 'absolute', top: subTop, left: 28, right: 14, height: SUB_ROW_H, display: 'flex', alignItems: 'center', gap: 3, fontSize: 'calc(11px * var(--font-scale))', color: 'var(--meta)' }}>
                  <span>↳</span>
                  <span style={{ flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{sub.name}</span>
                  <span style={{ fontSize: 'calc(11px * var(--font-scale))', background: 'var(--surface)', padding: '0 2px', borderRadius: 2 }}>{sub.type}</span>
                  <div style={{ width: 6, height: 6, borderRadius: '50%', background: 'var(--success)', flexShrink: 0 }} />
                </div>
              )
            })}
          </div>
        )
      })}
    </div>
  )
}

const nodeTypes: NodeTypes = { step: StepNode, bookmark: FlowBookmark }

/* ══════════════════════════════════════════
   Flow Canvas component
   ══════════════════════════════════════════ */

export interface FlowCanvasProps {
  /** Canvas JSON ({ nodes, connections } or legacy { steps }). */
  initialSteps?: any
  /** Source nodes cannot be deleted from a task-local workflow. */
  taskWorkflowSource?: any
  readOnly?: boolean
  /** Persist the edited canvas; FlowCanvas manages dirty state + toast. */
  onSave: (steps: any) => Promise<void> | void
  onDirtyChange?: (dirty: boolean) => void
  onDebugStep?: (nodeId: string) => void
  /** Project id — used by MarkdownEditor to upload images into the project. */
  projectId?: string
  workflowId?: string
  /** Toolbar slot rendered before the title (e.g. back button). */
  toolbarLeft?: React.ReactNode
  /** Toolbar slot rendered after the dirty indicator (e.g. workflow switcher). */
  toolbarMid?: React.ReactNode
  /** Toolbar slot on the right, before the built-in canvas actions. */
  toolbarRight?: React.ReactNode
  toolbarLayout?: 'inline' | 'workspace'
  onDebugHistory?: () => void
  title?: React.ReactNode
  saveLabel?: string
  hint?: React.ReactNode
  showTemplatePicker?: boolean
  /** Imperative handle: get/validate/replace the canvas steps. */
  ref?: Ref<FlowCanvasHandle>
}

export interface FlowCanvasHandle {
  /** Display-only assistant proposal; null restores the authoritative canvas. */
  previewSteps: (steps: any | null) => void
  /** Current canvas steps JSON ({ nodes, connections }). */
  getSteps: () => any
  getDraft: () => { workflow: any; error: string | null }
  /** Structural validation; returns an error message or null. */
  validate: () => string | null
  getExecutionWarnings: () => WorkflowExecutionWarning[]
  /** Replace the canvas content (marks the canvas dirty). */
  loadSteps: (steps: any) => void
}

function FlowCanvasInner({
  initialSteps,
  taskWorkflowSource,
  onSave,
  onDirtyChange,
  onDebugStep,
  projectId,
  workflowId,
  toolbarLeft,
  toolbarMid,
  toolbarRight,
  toolbarLayout = 'inline',
  onDebugHistory,
  title,
  saveLabel,
  hint,
  showTemplatePicker = true,
  readOnly: requestedReadOnly = false,
  ref,
}: FlowCanvasProps) {
  const { t } = useI18n()
  const compactLayout = useCompactLayout()
  const readOnly = requestedReadOnly
  const { fitView } = useReactFlow()
  const initial = loadCanvasData(initialSteps)
  const protectedKeys = new Set((taskWorkflowSource?.nodes || []).map((node: any) => node.type || node.key))
  const protectNodes = (items: Node[]) => items.map((node) => ({ ...node,
    deletable: !protectedKeys.has((node.data as StepNodeData).key),
  }))
  const [nodes, setNodes, onNodesChange] = useNodesState([...protectNodes(canvasToFlowNodes(initial.nodes)), ...loadBookmarks(initialSteps)])
  const chainConfig = useOrchestrationConfig(nodes.some(node =>
    (node.data as StepNodeData).config?.model_source?.startsWith('orchestration:')))
  const [edges, setEdges, onEdgesChange] = useEdgesState(canvasToFlowEdges(initial.connections, initial.nodes))
  const proposalPreview = useFlowProposalPreview(nodes, edges)
  const interactionLocked = readOnly || proposalPreview.previewing || proposalPreview.applying
  const [previewNode, setPreviewNode] = useState<StepNodeData | null>(null)
  const [selectedNode, setSelectedNode] = useState<StepNodeData | null>(null)
  const [nodeConfigDraft, setNodeConfigDraft] = useState<StepNodeData | null>(null)
  const [nodeConfigError, setNodeConfigError] = useState('')
  const [nodeConfigDirty, setNodeConfigDirty] = useState(false)
  const [showJson, setShowJson] = useState(false)
  const [showImport, setShowImport] = useState(false)
  const [showTemplateModal, setShowTemplateModal] = useState(false)
  const [contextMenu, setContextMenu] = useState<{ x: number; y: number; nodeId: string } | null>(null)
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null)
  const [copyOpen, setCopyOpen] = useState(false)
  const [availableEngines, setAvailableEngines] = useState<EngineInfo[]>([])
  const engineRevision = useEngineRevision()
  const [defaultExecutionEngine, setDefaultExecutionEngine] = useState(DEFAULT_EXECUTION_ENGINE)
  const [enginesLoading, setEnginesLoading] = useState(true)
  const [enginesError, setEnginesError] = useState('')
  const [saveMsg, setSaveMsg] = useState('')
  const [saveMsgKind, setSaveMsgKind] = useState<'success' | 'error'>('success')
  const [saveWarnings, setSaveWarnings] = useState<WorkflowExecutionWarning[]>([])
  const [dirty, setDirtyState] = useState(false)

  const setDirty = useCallback((value: boolean) => {
    setDirtyState(value)
  }, [])
  useEffect(() => { onDirtyChange?.(dirty || nodeConfigDirty) }, [dirty, nodeConfigDirty, onDirtyChange])

  useEffect(() => {
    setEnginesLoading(true)
    engineApi.list()
      .then(({ engines }) => {
        publishEngineMetadata(engines)
        setAvailableEngines(engines)
        setEnginesError('')
      })
      .catch((error) => {
        setAvailableEngines([])
        setEnginesError(error instanceof Error ? error.message : t('common.unknownError'))
      })
      .finally(() => setEnginesLoading(false))
    // engineRevision：设置页改了引擎状态后重新拉取，节点的步骤引擎下拉即时跟随禁用状态。
  }, [engineRevision])

  useEffect(() => {
    if (readOnly) return
    engineApi.executionConfig()
      .then((config) => setDefaultExecutionEngine(config.resolved_engine || DEFAULT_EXECUTION_ENGINE))
      .catch(() => setDefaultExecutionEngine(DEFAULT_EXECUTION_ENGINE))
  }, [readOnly])

  // Reload canvas when the source steps change (workflow/template switch)
  const stepsKey = JSON.stringify(initialSteps ?? null)
  const loadedKey = useRef<string | null>(null)
  const savedStepsKey = useRef<string | null>(null)
  useEffect(() => {
    if (loadedKey.current === stepsKey) return
    loadedKey.current = stepsKey
    if (savedStepsKey.current === stepsKey) {
      savedStepsKey.current = null
      setDirty(false)
      return
    }
    savedStepsKey.current = null
    proposalPreview.clear()
    const { nodes: nn, connections: nc } = loadCanvasData(initialSteps)
    setNodes([...protectNodes(canvasToFlowNodes(nn)), ...loadBookmarks(initialSteps)])
    setEdges(canvasToFlowEdges(nc, nn))
    setSelectedNode(null)
    setNodeConfigError('')
    setDirty(false)
    setTimeout(() => fitView({ padding: 0.2 }), 100)
  }, [stepsKey]) // eslint-disable-line

  useEffect(() => proposalPreview.clear(), [projectId, workflowId]) // eslint-disable-line react-hooks/exhaustive-deps

  // Warn on page leave when there are unsaved changes
  useEffect(() => {
    if (!dirty) return
    const handler = (e: BeforeUnloadEvent) => { e.preventDefault() }
    window.addEventListener('beforeunload', handler)
    return () => window.removeEventListener('beforeunload', handler)
  }, [dirty])

  // Keyboard: Delete selected
  useEffect(() => {
    if (interactionLocked) return
    const handler = (e: KeyboardEvent) => {
      if (e.key === 'Delete' || e.key === 'Backspace') {
        const tag = (e.target as HTMLElement)?.tagName
        if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return
        const deletedNodeIds = new Set(nodes.filter((node) => node.selected).map((node) => node.id))
        if (deletedNodeIds.size > 0 || edges.some((edge) => edge.selected)) setDirty(true)
        setNodes((nds) => nds.filter((node) => !deletedNodeIds.has(node.id)))
        setEdges((eds) => eds.filter((edge) => (
          !edge.selected
          && !deletedNodeIds.has(edge.source)
          && !deletedNodeIds.has(edge.target)
        )))
        if (selectedNode && deletedNodeIds.has(String(selectedNode.nodeId))) {
          setSelectedNode(null)
          setNodeConfigError('')
        }
      }
    }
    window.addEventListener('keydown', handler)
    return () => window.removeEventListener('keydown', handler)
  }, [setNodes, setEdges, interactionLocked, nodes, edges, selectedNode, setDirty])

  const onEdgeDoubleClick = useCallback((_: React.MouseEvent, edge: Edge) => {
    setEdges((eds) => eds.filter((e) => e.id !== edge.id))
  }, [setEdges])

  const onNodeDoubleClick = useCallback((_: React.MouseEvent, node: Node) => {
    if (node.type === 'bookmark') return
    setSelectedNode(node.data as StepNodeData)
    setContextMenu(null)
  }, [])

  const onNodeContextMenu = useCallback((e: React.MouseEvent, node: Node) => {
    e.preventDefault()
    if (node.type === 'bookmark') return
    setContextMenu({ x: e.clientX, y: e.clientY, nodeId: node.id })
  }, [])

  const deleteNode = useCallback((nodeId: string) => {
    const target = nodes.find((node) => node.id === nodeId)
    if (target?.deletable === false) return
    setDirty(true)
    setNodes((nds) => nds.filter((n) => n.id !== nodeId))
    setEdges((eds) => eds.filter((e) => e.source !== nodeId && e.target !== nodeId))
    if (selectedNode && String(selectedNode.nodeId) === nodeId) {
      setSelectedNode(null)
      setNodeConfigError('')
    }
    setContextMenu(null)
  }, [nodes, setNodes, setEdges, selectedNode, setDirty])

  const handleAddNode = () => {
    const id = Date.now()
    const maxId = Math.max(0, ...nodes.map((n) => (n.data as StepNodeData).nodeId))
    const nodeId = maxId + 1
    const newNode: Node = {
      id: String(nodeId), type: 'step',
      position: { x: 300 + Math.random() * 200, y: 150 + Math.random() * 200 },
      data: { nodeId, key: `step_${id}`, label: t('flow.newStep'), kind: 'llm', autoStart: true, engine: '', model: '', color: randomStepColor(), prompt: '', maxReturnRounds: DEFAULT_MAX_RETURN_ROUNDS, review: { mode: 'manual', auto: false, maxRetries: 1, engine: '', model: '', prompt: '' }, inputs: [{ name: 'input', type: DEFAULT_OUTPUT_TYPE, outputs: [{ name: 'output', type: DEFAULT_OUTPUT_TYPE }] }], outputs: [{ name: 'output', type: DEFAULT_OUTPUT_TYPE }] } as StepNodeData,
    }
    setNodes((nds) => [...nds, newNode])
    setDirty(true)
  }

  const handleAddDispatchNode = () => {
    const id = Date.now()
    const maxId = Math.max(0, ...nodes.map((n) => (n.data as StepNodeData).nodeId))
    const nodeId = maxId + 1
    const newNode: Node = {
      id: String(nodeId), type: 'step',
      position: { x: 300 + Math.random() * 200, y: 150 + Math.random() * 200 },
      data: {
        nodeId, key: `handoff_${id}`, label: t('flow.newDispatchStep'), kind: 'task_dispatch', autoStart: true, color: '#eb6c36', engine: '', model: '', prompt: '', maxReturnRounds: DEFAULT_MAX_RETURN_ROUNDS,
        inputs: [{ name: t('flow.upstreamInputs'), type: DEFAULT_OUTPUT_TYPE, outputs: [] }], outputs: [], config: {},
        dispatch: { targetProjectId: '', targetWorkflowId: '', targetStartStepKey: '', startMode: 'inherit' },
      } as StepNodeData,
    }
    setNodes((nds) => [...nds, newNode])
    setDirty(true)
  }

  const handleCopyNode = (source: StepNodeData) => {
    const id = Date.now()
    const maxId = Math.max(0, ...nodes.map((n) => (n.data as StepNodeData).nodeId))
    const nodeId = maxId + 1
    const newNode: Node = {
      id: String(nodeId), type: 'step',
      position: { x: 300 + Math.random() * 200, y: 150 + Math.random() * 200 },
      data: {
        ...source,
        nodeId,
        key: `step_${id}`,
        inputs: JSON.parse(JSON.stringify(source.inputs || [])),
        outputs: JSON.parse(JSON.stringify(source.outputs || [])),
        review: source.review ? JSON.parse(JSON.stringify(source.review)) : { mode: 'manual', auto: false, maxRetries: 1, engine: '', model: '', prompt: '' },
        maxReturnRounds: normalizeMaxReturnRounds(source.maxReturnRounds),
      } as StepNodeData,
    }
    setNodes((nds) => [...nds, newNode])
    setDirty(true)
    setCopyOpen(false)
    setSaveMsg(t('flow.copyNodeDone'))
    setSaveMsgKind('success')
    setTimeout(() => setSaveMsg(''), 5000)
  }

  const handleAutoLayout = useCallback(() => {
    const stepNodes = nodes.filter(node => node.type !== 'bookmark')
    const levels: Record<string, number> = {}
    const inDeg: Record<string, number> = {}
    stepNodes.forEach((n) => { inDeg[n.id] = 0 })
    edges.forEach((e) => { inDeg[e.target] = (inDeg[e.target] || 0) + 1 })

    const queue = stepNodes.filter((n) => inDeg[n.id] === 0).map((n) => n.id)
    const visited = new Set<string>()
    while (queue.length > 0) {
      const nid = queue.shift()!
      if (visited.has(nid)) continue
      visited.add(nid)
      const lvl = levels[nid] || 0
      edges.filter((e) => e.source === nid).forEach((e) => {
        levels[e.target] = Math.max(levels[e.target] || 0, lvl + 1)
        inDeg[e.target]--
        if (inDeg[e.target] === 0) queue.push(e.target)
      })
    }
    stepNodes.forEach((n) => { if (levels[n.id] === undefined) levels[n.id] = 0 })

    const groups: Record<number, string[]> = {}
    stepNodes.forEach((n) => {
      const l = levels[n.id]
      if (!groups[l]) groups[l] = []
      groups[l].push(n.id)
    })

    setNodes((nds) => nds.map((n) => ({
      ...n,
      position: n.type === 'bookmark' ? n.position : { x: 100 + (levels[n.id] || 0) * 320, y: 100 + (groups[levels[n.id] || 0]?.indexOf(n.id) || 0) * 180 },
    })))
    setTimeout(() => fitView({ padding: 0.2 }), 100)
  }, [nodes, edges, setNodes, fitView])

  // Build canvas-editor JSON for save/preview
  const buildCanvasJsonFromNodes = (nds: typeof nodes, conns: typeof edges) => {
    const idToNum = new Map(nds.map((n) => [n.id, (n.data as StepNodeData).nodeId]))
    const nodesArr = nds.filter(n => n.type !== 'bookmark').map((n) => {
      const d = n.data as StepNodeData
      return {
        id: d.nodeId, type: d.key, title: d.label, color: d.color,
        autoStart: Boolean(d.autoStart),
        reuseSuccess: d.reuseSuccess === true,
        position: n.position, engine: d.engine, model: d.model,
        prompt: d.prompt,
        kind: d.kind || 'llm',
        dispatch: d.dispatch,
        quickButtons: d.quickButtons || [],
        config: d.config || {},
        maxReturnRounds: normalizeMaxReturnRounds(d.maxReturnRounds),
        review: d.review || emptyReview(),
        inputs: d.inputs, outputs: d.outputs,
      }
    })
    const connsArr = conns.filter((edge) => (
      idToNum.has(edge.source) && idToNum.has(edge.target)
    )).map((e) => {
      const sourceHandle = e.sourceHandle || 'out-0'
      const targetHandle = e.targetHandle || 'in-0'
      return {
        from: idToNum.get(e.source) || 0,
        fromPort: parseInt(sourceHandle.replace('out-', '')) || 0,
        to: idToNum.get(e.target) || 0,
        toPort: parseInt(targetHandle.replace('in-', '')) || 0,
        kind: (e.data as { kind?: string })?.kind === 'dashed' ? 'dashed' : 'solid',
      }
    })
    return { nodes: nodesArr, connections: connsArr, bookmarks: saveBookmarks(nds), inheritProjectQuickButtons: initialSteps?.inheritProjectQuickButtons === true, ...(Array.isArray(initialSteps?.projectQuickButtonIds) ? { projectQuickButtonIds: initialSteps.projectQuickButtonIds } : {}), quickButtons: Array.isArray(initialSteps?.quickButtons) ? initialSteps.quickButtons : [] }
  }
  const buildCanvasJson = () => buildCanvasJsonFromNodes(nodes, edges)

  const computeStepError = (candidateNodes = nodes): string | null => {
    if (nodeConfigError) return t('flow.stepConfigIncomplete', { error: nodeConfigError })
    const stepTypes = candidateNodes.filter(node => node.type !== 'bookmark').map((node, index) => {
      const data = node.data as StepNodeData
      return {
        index,
        label: data.label || t('flow.stepN', { index: index + 1 }),
        value: (data.key ?? '').trim(),
      }
    })
    const missingType = stepTypes.find((step) => !step.value)
    if (missingType) {
      return t('flow.stepTypeRequired', { label: missingType.label })
    }
    const missingDispatch = candidateNodes.find((node) => {
      const data = node.data as StepNodeData
      return data.kind === 'task_dispatch' && (!data.dispatch?.targetProjectId || !data.dispatch.targetWorkflowId || !data.dispatch.targetStartStepKey)
    })
    if (missingDispatch) return t('flow.dispatchConfigRequired')
    const stepsById = new Map(candidateNodes.map(node => [node.id, node.data as StepNodeData]))
    if (edges.some(edge => edge.data?.kind === 'dashed' &&
      stepsById.get(edge.source)?.outputs?.[Number(edge.sourceHandle?.replace('out-', '') ?? 0)]?.global)) {
      return t('flow.globalReturnConnection')
    }
    const invalidType = stepTypes.find((step) => !STEP_TYPE_PATTERN.test(step.value))
    if (invalidType) {
      return t('flow.stepTypeInvalid', { label: invalidType.label })
    }
    const seenTypes = new Map<string, string>()
    for (const step of stepTypes) {
      const previousLabel = seenTypes.get(step.value)
      if (previousLabel) {
        return t('flow.stepTypeDuplicate', { type: step.value, prev: previousLabel, label: step.label })
      }
      seenTypes.set(step.value, step.label)
    }
    return null
  }

  const collectDraftNodes = () => {
    const activeDraft = selectedNode && nodeConfigDraft?.nodeId === selectedNode.nodeId
      ? { ...nodeConfigDraft, key: (nodeConfigDraft.key ?? '').trim() }
      : null
    const nodesToSave = activeDraft
      ? nodes.map((node) => node.id === String(activeDraft.nodeId) ? { ...node, data: activeDraft } : node)
      : nodes
    return { activeDraft, nodesToSave }
  }

  useImperativeHandle(ref, () => ({
    previewSteps: (steps) => { if (!readOnly || steps === null) proposalPreview.previewSteps(steps) },
    getSteps: () => buildCanvasJson(),
    getDraft: () => {
      const { nodesToSave } = collectDraftNodes()
      return { workflow: buildCanvasJsonFromNodes(nodesToSave, edges), error: computeStepError(nodesToSave) }
    },
    validate: () => computeStepError(),
    getExecutionWarnings: () => findWorkflowExecutionWarnings(buildCanvasJson()),
    loadSteps: (steps: any) => {
      const { nodes: nn, connections: nc } = loadCanvasData(steps)
      const nextNodes = [...protectNodes(layoutProposalNodes(nodes, canvasToFlowNodes(nn))), ...loadBookmarks(steps)]
      const nextEdges = canvasToFlowEdges(nc, nn)
      // A saved source echo must not replace transient nodes halfway through the animation.
      savedStepsKey.current = JSON.stringify(steps ?? null)
      proposalPreview.animateApply({ nodes: nextNodes, edges: nextEdges })
      setNodes(nextNodes)
      setEdges(nextEdges)
      setSelectedNode(null)
      setNodeConfigError('')
      setDirty(true)
      setTimeout(() => fitView({ padding: 0.2 }), 100)
    },
  }), [nodes, edges, nodeConfigError, nodeConfigDraft, selectedNode, ref, readOnly, proposalPreview]) // eslint-disable-line react-hooks/exhaustive-deps

  const applyTemplateSteps = (steps: unknown) => {
    const { nodes: templateNodes, connections } = loadCanvasData(steps)
    setNodes([...canvasToFlowNodes(templateNodes), ...loadBookmarks(steps as Parameters<typeof loadBookmarks>[0])])
    setEdges(canvasToFlowEdges(connections, templateNodes))
    setSelectedNode(null)
    setNodeConfigError('')
    setDirty(true)
    setTimeout(() => fitView({ padding: 0.2 }), 100)
  }

  const templateFeedback = (message: string, kind: 'success' | 'error', duration = 5000) => {
    setSaveMsg(message)
    setSaveMsgKind(kind)
    setTimeout(() => setSaveMsg(''), duration)
  }

  const onConnect = useCallback((params: Connection) => {
    const { source, target } = params
    if (!source || !target || source === target) return  // self-loop is invalid
    const sourceNode = nodes.find((node) => node.id === source)
    if ((sourceNode?.data as StepNodeData | undefined)?.kind === 'task_dispatch') return
    setEdges((eds) => {
      // A solid edge source -> target would create a cycle iff `target` can
      // already reach `source` through existing solid edges. In that case the
      // new connection is a rework-feedback edge and becomes dashed.
      const solidFrom = new Map<string, string[]>()
      for (const ed of eds) {
        if (ed.data?.kind === 'dashed') continue
        const list = solidFrom.get(ed.source) || []
        list.push(ed.target)
        solidFrom.set(ed.source, list)
      }
      const visited = new Set<string>()
      const stack = [target]
      let wouldCycle = false
      while (stack.length) {
        const key = stack.pop()!
        if (key === source) { wouldCycle = true; break }
        if (visited.has(key)) continue
        visited.add(key)
        stack.push(...(solidFrom.get(key) || []))
      }
      const kind = wouldCycle ? 'dashed' : 'solid'
      return addEdge({
        ...params,
        data: { kind },
        style: kind === 'dashed'
          ? { stroke: 'var(--warn)', strokeWidth: 2, strokeDasharray: '8 4' }
          : { stroke: 'var(--accent)', strokeWidth: 2 },
      }, eds)
    })
    setDirty(true)
  }, [nodes, setEdges, setDirty])

  const handleSave = async (confirmedWarnings = false) => {
    if (readOnly) return
    const { activeDraft, nodesToSave } = collectDraftNodes()
    const stepError = computeStepError(nodesToSave)
    if (stepError) {
      setSaveMsg(t('flow.saveFailed', { error: stepError }))
      setSaveMsgKind('error')
      setTimeout(() => setSaveMsg(''), 5000)
      return
    }

    const steps = buildCanvasJsonFromNodes(nodesToSave, edges)
    const warnings = findWorkflowExecutionWarnings(steps)
    if (warnings.length && !confirmedWarnings) {
      setSaveWarnings(warnings)
      return
    }
    try {
      savedStepsKey.current = JSON.stringify(steps)
      await onSave(steps)
      if (activeDraft) {
        setNodes(nodesToSave)
        setSelectedNode(activeDraft)
        setNodeConfigDraft(activeDraft)
        setNodeConfigDirty(false)
      }
      setDirty(false)
      setSaveMsg(t('flow.saveSuccess'))
      setSaveMsgKind('success')
      setTimeout(() => setSaveMsg(''), 2000)
    } catch (e) {
      savedStepsKey.current = null
      console.error('Save failed:', e)
      setSaveMsg(t('flow.saveFailed', { error: e instanceof Error ? e.message : t('flow.networkError') }))
      setSaveMsgKind('error')
      setTimeout(() => setSaveMsg(''), 5000)
    }
  }

  const handleExportJson = () => {
    const text = JSON.stringify(buildCanvasJson(), null, 2)
    setShowJson(true)
    void copyText(text).then((ok) => {
      setSaveMsg(ok ? t('flow.copyJsonSuccess') : t('flow.copyJsonFailedHint'))
      setSaveMsgKind(ok ? 'success' : 'error')
    })
    setTimeout(() => setSaveMsg(''), 3000)
  }

  useEffect(() => {
    if (!contextMenu) return
    const handler = () => setContextMenu(null)
    document.addEventListener('click', handler)
    return () => document.removeEventListener('click', handler)
  }, [contextMenu])

  const toolbarActions: FlowCanvasToolbarActions = {
    onTemplates: showTemplatePicker ? () => setShowTemplateModal(true) : undefined,
    onExport: handleExportJson,
    onImport: () => setShowImport(true),
    onLayout: handleAutoLayout,
    onAddStep: handleAddNode,
    onAddDispatch: handleAddDispatchNode,
    onBookmark: () => {
      const id = `${Date.now()}-${Math.random().toString(36).slice(2)}`
      setNodes(nds => [...nds, ...loadBookmarks({ bookmarks: [{ id, text: '', position: { x: 300, y: 150 } }] })])
      setDirty(true)
      setTimeout(() => fitView({ padding: 0.2 }), 100)
    },
    onCopy: () => setCopyOpen(true),
  }

  return (
    <div style={{ position: 'relative', flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column' }}>
      {/* Toast notification */}
      {saveMsg && (
        <div style={{
          position: 'fixed', top: 16, left: '50%', transform: 'translateX(-50%)', zIndex: 600,
          padding: '8px 20px', borderRadius: 'var(--radius-sm)',
          background: saveMsgKind === 'success' ? 'var(--success)' : 'var(--danger)',
          color: 'var(--accent-fg)', fontSize: 'calc(13px * var(--font-scale))', fontWeight: 500,
          boxShadow: '0 4px 12px rgba(0,0,0,0.15)',
        }}>
          {saveMsg}
        </div>
      )}

      <MobileSheet open={readOnly && Boolean(previewNode)} title={previewNode?.label || t('mobile.viewNode')} onClose={() => setPreviewNode(null)}>
        {previewNode && <dl className="mobile-node-config">
          <div><dt>{t('flow.stepKey')}</dt><dd>{previewNode.key}</dd></div>
          <div><dt>{t('flow.autoStart')}</dt><dd>{t(previewNode.autoStart ? 'common.yes' : 'common.no')}</dd></div>
          {previewNode.kind === 'task_dispatch' ? <div><dt>{t('flow.dispatchTarget')}</dt><dd><pre>{JSON.stringify(previewNode.dispatch, null, 2)}</pre></dd></div> : <>
            <div><dt>{t('flow.engine')}</dt><dd>{previewNode.engine || t('settings.defaultExecutionEngine')}</dd></div>
            <div><dt>{t('flow.modelOptional')}</dt><dd>{previewNode.model || t('flow.engineDefaultModel')}</dd></div>
            <div><dt>{t('flow.prompt')}</dt><dd className="mobile-node-prompt">{previewNode.prompt || t('common.none')}</dd></div>
            {Object.keys(previewNode.config || {}).length > 0 && <div><dt>{t('flow.stepConfig')}</dt><dd><pre>{JSON.stringify(previewNode.config, null, 2)}</pre></dd></div>}
            <div><dt>{t('flow.stepReview')}</dt><dd>{t(previewNode.review?.auto ? 'flow.autoReview' : 'flow.manualReview')}</dd></div>
            {previewNode.review?.prompt && <div><dt>{t('flow.reviewPrompt')}</dt><dd className="mobile-node-prompt">{previewNode.review.prompt}</dd></div>}
          </>}
          <div><dt>{t('flow.inputArtifacts')}</dt><dd>{previewNode.inputs?.map(input => input.name).join('、') || t('common.none')}</dd></div>
          <div><dt>{t('flow.outputName')}</dt><dd>{previewNode.outputs?.map(output => output.name).join('、') || t('common.none')}</dd></div>
        </dl>}
      </MobileSheet>
      {/* Toolbar */}
      {toolbarLayout === 'workspace' ? <FlowCanvasWorkspaceToolbar
        title={title ?? t('flow.editorTitle')} left={toolbarLeft} mid={toolbarMid} right={toolbarRight}
        dirty={dirty || nodeConfigDirty} readOnly={readOnly} actions={toolbarActions}
        onSave={() => void handleSave()} onDebugHistory={onDebugHistory} saveLabel={saveLabel}
      /> : <div className="flow-canvas-toolbar">
        {toolbarLeft && <div className="flow-canvas-toolbar-slot flow-canvas-toolbar-left">{toolbarLeft}</div>}
        <span className="flow-canvas-toolbar-title" style={{ fontFamily: 'var(--font-display)', fontWeight: 600, fontSize: 'calc(13px * var(--font-scale))', whiteSpace: 'nowrap' }}>{title ?? t('flow.editorTitle')}</span>
        {toolbarMid && <div className="flow-canvas-toolbar-slot flow-canvas-toolbar-mid">{toolbarMid}</div>}
        <div className="flow-canvas-toolbar-spacer" />
        {toolbarRight && <div className="flow-canvas-toolbar-slot flow-canvas-toolbar-right">{toolbarRight}</div>}
        {dirty && <span style={{ color: 'var(--warn-text)', fontSize: 'calc(11px * var(--font-scale))', marginLeft: 12 }}>{t('flow.dirtyHint')}</span>}
         {hint !== undefined && <span style={{ fontSize: 'calc(13px * var(--font-scale))', color: 'var(--meta)', marginRight: 10 }}>{hint ?? t('flow.hint')}</span>}
        {!readOnly && <>
        <FlowCanvasEditTools actions={toolbarActions} />
        <Button variant="primary" onClick={() => void handleSave()} style={dirty ? { background: 'var(--danger)', borderColor: 'var(--danger)' } : undefined}>{saveLabel ?? t('common.save')}</Button>
        </>}
      </div>}
      {(proposalPreview.previewing || proposalPreview.applying) && <div className="flow-proposal-status" role="status" aria-live="polite">
        {proposalPreview.applying && <Spinner />}
        <span>{t(proposalPreview.previewing ? 'aiFlow.canvasPreview' : 'aiFlow.canvasApplied')}</span>
        {proposalPreview.previewing && <Button variant="ghost" size="sm" onClick={proposalPreview.clear}>{t('aiFlow.dismissPreview')}</Button>}
      </div>}
      {readOnly && <p className="mobile-canvas-notice" role="status">{t('mobile.canvasReadOnly')}</p>}

      <div style={{ flex: 1, display: 'flex', overflow: 'hidden' }}>
        <div style={{ flex: 1 }} onClick={() => { if (selectedNode && !nodeConfigDirty) { setNodeConfigError(""); setSelectedNode(null); setNodeConfigDirty(false); } } }>
          <ChainConfig.Provider value={chainConfig}>
          <BookmarkContext.Provider value={{ readOnly, onChange: () => setDirty(true) }}>
          <ReactFlow className="flow-canvas-workspace" nodes={proposalPreview.nodes} edges={proposalPreview.edges}
            onNodesChange={interactionLocked ? changes => { proposalPreview.onDisplayNodesChange(changes); onNodesChange(changes.filter(change => (change.type === 'dimensions' || change.type === 'select') && nodes.some(node => node.id === change.id))) } : changes => { onNodesChange(changes); if (changes.some(change => change.type === 'position' || change.type === 'remove' || (change.type === 'dimensions' && Boolean(change.resizing)))) setDirty(true) }} onEdgesChange={interactionLocked ? undefined : onEdgesChange}
            nodesDraggable={!interactionLocked} nodesConnectable={!interactionLocked} edgesReconnectable={!interactionLocked}
            onNodeClick={proposalPreview.previewing || proposalPreview.applying ? undefined : compactLayout && !readOnly
              ? (event, node) => {
                  event.stopPropagation()
                  if (node.type === 'bookmark') return
                  setSelectedNode(node.data as StepNodeData)
                  setNodeConfigDirty(false)
                }
              : readOnly
                ? (event, node) => { event.stopPropagation(); if (node.type !== 'bookmark') setPreviewNode(node.data as StepNodeData) }
                : undefined}
            onConnect={interactionLocked ? undefined : onConnect} onNodeDoubleClick={interactionLocked ? undefined : onNodeDoubleClick}
            onNodeContextMenu={interactionLocked ? undefined : onNodeContextMenu} onEdgeDoubleClick={interactionLocked ? undefined : onEdgeDoubleClick}
            nodeTypes={nodeTypes} fitView minZoom={0.1} deleteKeyCode={null}
            connectionLineStyle={{ stroke: 'var(--meta)', strokeWidth: 2, strokeDasharray: '5 5' }}
            style={{ background: 'var(--surface)' }}>
            {toolbarLayout === 'workspace' && !readOnly && <Panel position="top-right" className="flow-canvas-tools-panel">
              <FlowCanvasEditTools actions={toolbarActions} workspace />
            </Panel>}
            <Controls position="top-right" showInteractive={!readOnly} /><Background gap={20} size={1} color="var(--border)" />
          </ReactFlow>
          </BookmarkContext.Provider>
          </ChainConfig.Provider>
        </div>

        {/* Config panel */}
        {selectedNode && (
          <div style={{ display: readOnly ? 'none' : 'contents' }}>
          <NodeConfigPanel
            node={selectedNode}
            lockedSource={loadCanvasData(taskWorkflowSource).nodes.find((node) => node.key === selectedNode.key)}
            engines={availableEngines}
            enginesLoading={enginesLoading}
            enginesError={enginesError}
            defaultExecutionEngine={defaultExecutionEngine}
            unavailableKeys={nodes
              .map((node) => node.data as StepNodeData)
              .filter((node) => node.nodeId !== selectedNode.nodeId)
              .map((node) => node.key)}
            onValidationChange={setNodeConfigError}
            onDraftChange={setNodeConfigDraft}
            onSave={(data) => {
              setNodes((nds) => nds.map((n) =>
                n.id === String(data.nodeId) ? { ...n, data } : n
              ))
              setSelectedNode(data)
              setNodeConfigDraft(data)
              setNodeConfigError('')
              setDirty(true)
            }}
            onRequestDelete={() => setConfirmDeleteId(String(selectedNode.nodeId))}
            onDirtyChange={setNodeConfigDirty}
            projectId={projectId}
            workflowId={workflowId}
            onClose={() => {
              setNodeConfigError('')
              setSelectedNode(null)
            }}
          />
          </div>
        )}
      </div>

      {/* Context menu */}
      {!readOnly && contextMenu && (
        <div style={{ position: 'fixed', left: contextMenu.x, top: contextMenu.y, background: 'var(--bg)', border: '1px solid var(--border)', borderRadius: 'var(--radius-sm)', boxShadow: 'var(--elev-raised)', padding: '4px 0', zIndex: 500, minWidth: 140 }}>
          <div onClick={() => { const n = nodes.find((nd) => nd.id === contextMenu.nodeId); if (n) { setSelectedNode(n.data as StepNodeData); setNodeConfigDirty(false); } setContextMenu(null) }}
            style={{ padding: '8px 16px', fontSize: 'calc(13px * var(--font-scale))', cursor: 'pointer' }}
            onMouseEnter={(e) => e.currentTarget.style.background = 'var(--surface)'}
            onMouseLeave={(e) => e.currentTarget.style.background = 'transparent'}>
            {t('flow.editStep')}
          </div>
          {onDebugStep && <Button type="button" variant="ghost" className="flow-canvas-debug-menu-action" onClick={() => {
            onDebugStep(contextMenu.nodeId)
            setContextMenu(null)
          }}>{t('canvas.debugFromStep')}</Button>}
          <div onClick={() => { setConfirmDeleteId(contextMenu.nodeId); setContextMenu(null) }}
            style={{ padding: '8px 16px', fontSize: 'calc(13px * var(--font-scale))', cursor: 'pointer', color: 'var(--danger)' }}
            onMouseEnter={(e) => e.currentTarget.style.background = 'var(--surface)'}
            onMouseLeave={(e) => e.currentTarget.style.background = 'transparent'}>
            🗑 {t('common.delete')}
          </div>
        </div>
      )}

      {!readOnly && showTemplatePicker && (
        <FlowTemplateDialog open={showTemplateModal} onClose={() => setShowTemplateModal(false)}
          getSteps={buildCanvasJson} onApply={applyTemplateSteps} onFeedback={templateFeedback} />
      )}

      {!readOnly && copyOpen && (
        <FlowNodeCopyDialog onClose={() => setCopyOpen(false)} onCopy={handleCopyNode} />
      )}

      <FlowCanvasJsonDialogs exportOpen={showJson} importOpen={!readOnly && showImport}
        onCloseExport={() => setShowJson(false)} onCloseImport={() => setShowImport(false)}
        getSteps={buildCanvasJson} onImport={applyTemplateSteps} onFeedback={templateFeedback} />

      {/* Delete confirm dialog */}
      <WorkflowExecutionWarningDialog
        warnings={saveWarnings}
        onConfirm={() => { setSaveWarnings([]); void handleSave(true) }}
        onCancel={() => setSaveWarnings([])}
      />
      <ConfirmDialog
        open={!readOnly && confirmDeleteId !== null}
        title={t('flow.deleteStepTitle')}
        message={t('flow.deleteStepMessage')}
        confirmText={t('common.delete')}
        danger
        onConfirm={() => { if (confirmDeleteId) { deleteNode(confirmDeleteId); setConfirmDeleteId(null) } }}
        onCancel={() => setConfirmDeleteId(null)}
      />

    </div>
  )
}

export default forwardRef<FlowCanvasHandle, FlowCanvasProps>(
  function FlowCanvas(props, ref) {
    return (
      <ReactFlowProvider>
        <FlowCanvasInner {...props} ref={ref} />
      </ReactFlowProvider>
    )
  },
)
