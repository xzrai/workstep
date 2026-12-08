import { useProjectStore } from '../stores/projectStore'
import type { AssistantChatMessage } from '../stores/assistantStore'
import { request } from './transport'

export interface RoundtableMember {
  id: string
  name: string
  role: string
  prompt: string
  version: number
  avatar_shape?: string
  avatar_color?: string
  enabled?: boolean
  has_spoken?: boolean
  can_delete?: boolean
  engine?: string
  model?: string | null
  fast_model?: string | null
  vision_model?: string | null
  thinking_effort?: string | null
  service_tier?: string | null
  provider_id?: string | null
  permission_mode?: string | null
}

export interface RoundtableMessage extends Omit<AssistantChatMessage, 'status'> {
  status: string | null
  agent_id?: string | null
}

export interface RoundtableEntry {
  result_message_id?: string
  work_key?: string
  task?: string
  id: string
  kind: 'fact' | 'assumption' | 'suggestion' | 'decision' | 'conclusion' | 'plan'
  content: string
  agent_id?: string | null
  source_ids?: string[]
  round_id?: string
  status?: string
}

export interface RoundtableAssignment {
  agent_id: string
  task: string
  round_id?: string
  work_key?: string
  cancelled?: boolean
  resolved_by_reassignment?: boolean
  issue?: { round_id: string; reason: 'dependency' | 'timeout' | 'failed' | 'interrupted' | 'lookup_limit' | 'no_reply' }
}

export interface RoundtableSnapshot {
  session_id: string
  title?: string
  archived?: boolean
  paused: boolean
  resume_from_round_id?: string | null
  last_finished_round_id?: string | null
  active_round_id?: string | null
  active_round_ids?: string[]
  active_message?: RoundtableMessage | null
  active_messages?: RoundtableMessage[]
  live_assignments?: Array<{
    round_id: string
    work_key: string
    agent_id: string
    task: string
    status: 'ready' | 'waiting' | 'running' | 'delivered' | 'interrupted' | 'blocked'
    waiting_for: string[]
  }>
  active_stage?: 'host' | 'member' | 'summary' | 'intervention' | null
  active_agent_id?: string | null
  members: RoundtableMember[]
  latest_message_by_member?: Record<string, string>
  messages: RoundtableMessage[]
  history_page_size?: number
  has_older_messages?: boolean
  topic: {
    id: string
    title: string
    goal?: string
    round_goal?: string
    progress_summary?: string
    goal_complete?: boolean
    summary?: string
    board?: string
    departed_member_names?: Record<string, string>
    entries: RoundtableEntry[]
    assignments?: RoundtableAssignment[]
    plan?: Pick<RoundtableEntry, 'id' | 'content'> | null
    past_plans?: Array<Pick<RoundtableEntry, 'id' | 'content'>>
  } | null
  rounds: Array<{ id: string; status: string; target_agent_id?: string | null; message_id: string; error?: string | null }>
  drafts: Array<{ id: string; content: string; target_agent_id?: string | null; pending_round_id?: string; processing?: boolean; delivery_unconfirmed?: boolean }>
}

export function supportsRoundtable(projectId: string) {
  const project = useProjectStore.getState().projects.find(item => item.id === projectId)
  return Boolean(project && project.type !== 'remote')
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

type SendResult = { round_id: string; message_id: string } | { draft_id: string; pending_for_message_id: string }

export const roundtableApi = {
  get: (sessionId: string, projectId: string) => request<RoundtableSnapshot>(route(sessionId, projectId)),
  getMessage: (sessionId: string, projectId: string, messageId: string) =>
    request<RoundtableMessage>(`/chat-sessions/${encodeURIComponent(sessionId)}/messages/${encodeURIComponent(messageId)}?project_id=${encodeURIComponent(projectId)}`),
  handoffBoard: (sessionId: string, projectId: string, topicId: string, workflowId: string, board: string) =>
    change<{ task_id: string }>(sessionId, projectId, `/board/${encodeURIComponent(topicId)}/handoff`, { workflow_id: workflowId, board }),
  send: (
    sessionId: string, projectId: string,
    payload: { content: string; target_agent_id?: string; immediate: true; reset_session?: boolean } | { draft_id: string } | { draft_ids: string[]; target_agent_id: string },
    key: string,
  ) => {
    if (!('content' in payload)) return change<SendResult>(sessionId, projectId, '/messages', payload, 'POST', key)
    const params = new URLSearchParams({ project_id: projectId })
    if (payload.target_agent_id) params.set('target_agent_id', payload.target_agent_id)
    if (payload.reset_session) params.set('reset_session', 'true')
    return request<SendResult>(`${base(sessionId)}/messages/text?${params}`, {
      method: 'POST', body: payload.content,
      headers: { 'Content-Type': 'text/plain; charset=utf-8', 'Idempotency-Key': key },
    })
  },
  stop: (sessionId: string, projectId: string, messageId: string) =>
    change(sessionId, projectId, '/stop', { message_id: messageId }),
  resume: (sessionId: string, projectId: string, fromRoundId?: string | null) =>
    change(sessionId, projectId, '/resume', { from_round_id: fromRoundId }),
  updateMember: (
    sessionId: string, projectId: string, member: RoundtableMember,
    patch: Partial<Pick<RoundtableMember, 'avatar_shape' | 'avatar_color' | 'name' | 'enabled' | 'engine' | 'prompt' | 'model' | 'provider_id' | 'fast_model' | 'vision_model' | 'thinking_effort' | 'service_tier' | 'permission_mode'>>,
  ) => change(sessionId, projectId, `/members/${encodeURIComponent(member.id)}`, { ...patch, version: member.version }, 'PATCH'),
  createMember: (sessionId: string, projectId: string, input: {
    avatar_shape?: string; avatar_color?: string; name: string; prompt: string; engine: string; model?: string | null; provider_id?: string | null;
    fast_model?: string | null; vision_model?: string | null; thinking_effort?: string | null; service_tier?: string | null;
  }) => change<RoundtableSnapshot>(sessionId, projectId, '/members', input),
  importTeam: (sessionId: string, projectId: string, teamId: string) =>
    change<RoundtableSnapshot & { created_member_ids: string[] }>(sessionId, projectId, '/members/from-team', { team_id: teamId }),
  deleteMember: (sessionId: string, projectId: string, memberId: string) =>
    request<RoundtableSnapshot>(route(sessionId, projectId, `/members/${encodeURIComponent(memberId)}`), { method: 'DELETE' }),
  reset: (sessionId: string, projectId: string, member?: RoundtableMember) =>
    change(sessionId, projectId, '/reset', member ? { agent_id: member.id, version: member.version } : {}),
  editDraft: (sessionId: string, projectId: string, id: string, content: string) =>
    change(sessionId, projectId, `/drafts/${encodeURIComponent(id)}`, { content }, 'PATCH'),
  changeDrafts: (sessionId: string, projectId: string, action: 'clear' | 'reorder', target_agent_id: string, ids: string[]) =>
    change(sessionId, projectId, '/drafts/batch', { action, target_agent_id, ids }),
  removeDraft: (sessionId: string, projectId: string, id: string) =>
    request(route(sessionId, projectId, `/drafts/${encodeURIComponent(id)}`), { method: 'DELETE' }),
}
