import { useProjectStore } from '../stores/projectStore'
import type { AssistantChatMessage } from '../stores/assistantStore'
import { isGatewayRemoteBrowser } from '../utils/gatewayRemote'
import { isWebRtcRemoteBrowser } from '../webrtc/webrtcLocation'
import { request } from './transport'

export interface RoundtableMember {
  id: string
  name: string
  role: string
  prompt: string
  version: number
  engine?: string
  model?: string | null
  provider_id?: string | null
}

export interface RoundtableMessage extends Omit<AssistantChatMessage, 'status'> {
  status: string | null
  agent_id?: string | null
}

export interface RoundtableEntry {
  id: string
  kind: 'fact' | 'assumption' | 'suggestion' | 'decision' | 'conclusion' | 'plan'
  content: string
  agent_id?: string | null
  source_ids?: string[]
  round_id?: string
  status?: string
}

export interface RoundtableSnapshot {
  session_id: string
  title?: string
  archived?: boolean
  paused: boolean
  active_round_id?: string | null
  active_agent_id?: string | null
  members: RoundtableMember[]
  latest_message_by_member?: Record<string, string>
  messages: RoundtableMessage[]
  topic: {
    id: string
    title: string
    summary?: string
    entries: RoundtableEntry[]
    assignments?: Array<{ agent_id: string; task: string; round_id?: string }>
    plan?: Pick<RoundtableEntry, 'id' | 'content'> | null
    past_plans?: Array<Pick<RoundtableEntry, 'id' | 'content'>>
  } | null
  rounds: Array<{ id: string; status: string; target_agent_id?: string | null; message_id: string; error?: string | null }>
  drafts: Array<{ id: string; content: string; target_agent_id?: string | null }>
}

export interface RoundtablePlan {
  id: string
  title: string
  content: string
  status: 'current' | 'stale'
}

export function supportsRoundtable(projectId: string) {
  const project = useProjectStore.getState().projects.find(item => item.id === projectId)
  return Boolean(project && project.type !== 'remote' && !isGatewayRemoteBrowser() && !isWebRtcRemoteBrowser())
}

const base = (sessionId: string) => `/chat-sessions/${encodeURIComponent(sessionId)}/roundtable`
const route = (sessionId: string, projectId: string, suffix = '') =>
  `${base(sessionId)}${suffix}?project_id=${encodeURIComponent(projectId)}`

function change<T>(sessionId: string, projectId: string, suffix: string, body: unknown = {}, method = 'POST', key?: string) {
  return request<T>(route(sessionId, projectId, suffix), {
    method,
    body: JSON.stringify(body && typeof body === 'object' ? { ...body, project_id: projectId } : { project_id: projectId }),
    headers: key ? { 'Idempotency-Key': key } : undefined,
  })
}

export const roundtableApi = {
  get: (sessionId: string, projectId: string) => request<RoundtableSnapshot>(route(sessionId, projectId)),
  getMessage: (sessionId: string, projectId: string, messageId: string) =>
    request<RoundtableMessage>(`/chat-sessions/${encodeURIComponent(sessionId)}/messages/${encodeURIComponent(messageId)}?project_id=${encodeURIComponent(projectId)}`),
  getPlan: (sessionId: string, projectId: string, planId: string) =>
    request<RoundtablePlan>(route(sessionId, projectId, `/plans/${encodeURIComponent(planId)}`)),
  handoffPlan: (sessionId: string, projectId: string, planId: string, workflowId: string) =>
    change<{ task_id: string }>(sessionId, projectId, `/plans/${encodeURIComponent(planId)}/handoff`, { workflow_id: workflowId }),
  send: (
    sessionId: string, projectId: string,
    payload: { content: string; target_agent_id?: string } | { draft_id: string },
    key: string,
  ) => change<{ round_id: string; message_id: string }>(sessionId, projectId, '/messages', payload, 'POST', key),
  stop: (sessionId: string, projectId: string) => change(sessionId, projectId, '/stop'),
  resume: (sessionId: string, projectId: string) => change(sessionId, projectId, '/resume'),
  updateMember: (
    sessionId: string, projectId: string, member: RoundtableMember,
    patch: Partial<Pick<RoundtableMember, 'prompt' | 'model' | 'provider_id'>>,
  ) => change(sessionId, projectId, `/members/${encodeURIComponent(member.id)}`, { ...patch, version: member.version }, 'PATCH'),
  reset: (sessionId: string, projectId: string, member?: RoundtableMember) =>
    change(sessionId, projectId, '/reset', member ? { agent_id: member.id, version: member.version } : {}),
  addDraft: (sessionId: string, projectId: string, content: string, targetId?: string) =>
    change(sessionId, projectId, '/drafts', { content, target_agent_id: targetId }),
  removeDraft: (sessionId: string, projectId: string, id: string) =>
    request(route(sessionId, projectId, `/drafts/${encodeURIComponent(id)}`), { method: 'DELETE' }),
}
