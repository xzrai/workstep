import type { AssistantChatMessage } from '../../stores/assistantStore'

export function roundtableMessageTimestamp(message: AssistantChatMessage) {
  if (message.role === 'user') return message.created_at
  return message.status === 'running' || message.status === 'stopped'
    ? message.started_at || message.created_at
    : message.ended_at || message.created_at || message.started_at
}

export function orderRoundtableMessages(
  messages: readonly AssistantChatMessage[],
  members: readonly { id: string; name: string }[] = [],
): AssistantChatMessage[] {
  // IDs are reserved at start. Completed calls belong at their completion time;
  // independent active calls follow the delivered messages.
  let lastTime = -Infinity
  const timeline = messages.map(message => {
    const time = Date.parse(roundtableMessageTimestamp(message) || '')
    if (Number.isFinite(time)) lastTime = time
    return { message, time: message.status === 'running' && Number.isFinite(time) ? Infinity : lastTime }
  }).sort((a, b) => a.time - b.time)
  const positions = new Map(messages.map((message, index) => [message.id, index]))
  const dependencies = new Map<string, AssistantChatMessage[]>()
  const replies = new Map<string, AssistantChatMessage[]>()

  for (const [index, message] of messages.entries()) {
    const parents: AssistantChatMessage[] = []
    if (message.role === 'assistant' && message.author_id) {
      for (const ref of message.references ?? []) {
        const position = ref.message_id ? positions.get(ref.message_id) : undefined
        if (position === undefined || position === index) continue
        const source = messages[position]
        if (source.role === 'user' || (position < index && (
          source.assignments?.some(item => item.agent_id === message.author_id)
          || source.target_agent_id === message.author_id))) parents.push(source)
      }
    }
    const parentId = message.dispatch?.message_id ?? (message.role === 'assistant' && message.target_agent_id
      ? message.references?.find(reference => reference.agent_id === message.author_id)?.message_id : undefined)
    const parentPosition = parentId ? positions.get(parentId) : undefined
    const parent = parentPosition === undefined ? undefined : messages[parentPosition]
    if (parent && parentPosition !== undefined && parentPosition < index
      && !(parent.round_id && message.round_id && parent.round_id !== message.round_id)) parents.push(parent)
    dependencies.set(message.id, parents)
    for (const source of parents) {
      const siblings = replies.get(source.id) ?? []
      siblings.push(message)
      replies.set(source.id, siblings)
    }
  }

  const ordered: AssistantChatMessage[] = []
  const visited = new Set<string>()
  const append = (message: AssistantChatMessage) => {
    if (visited.has(message.id)) return
    visited.add(message.id)
    // Only enforce causality. Traversing each sender's entire reply subtree
    // pulls slow/running calls ahead of unrelated completed work.
    for (const source of dependencies.get(message.id) ?? []) append(source)
    const children = replies.get(message.id) ?? []
    const assignments = message.assignments?.filter(assignment => !children.some(child =>
      child.role === 'assistant' && !child.dispatch && child.author_id === message.author_id
      && child.content === assignment.task
      && members.some(member => member.id === child.target_agent_id && member.name === assignment.name)))
    ordered.push(assignments?.length === message.assignments?.length ? message : { ...message, assignments })
  }
  for (const { message } of timeline) append(message)
  return ordered
}
