import type { AssistantChatMessage } from '../../stores/assistantStore'

export function orderRoundtableMessages(
  messages: readonly AssistantChatMessage[],
  members: readonly { id: string; name: string }[] = [],
): AssistantChatMessage[] {
  const positions = new Map(messages.map((message, index) => [message.id, index]))
  const replies = new Map<string, AssistantChatMessage[]>()
  const roots: AssistantChatMessage[] = []

  for (const [index, message] of messages.entries()) {
    let mentionPosition = -1
    if (message.role === 'assistant' && message.author_id) {
      for (const ref of message.references ?? []) {
        const position = ref.message_id ? positions.get(ref.message_id) : undefined
        if (position === undefined || position >= index || position <= mentionPosition) continue
        const source = messages[position]
        if (source.assignments?.some(item => item.agent_id === message.author_id)
          || source.target_agent_id === message.author_id
          || (source.role === 'user' && message.author_id === 'host' && source.round_id === message.round_id)) mentionPosition = position
      }
    }
    const parentId = messages[mentionPosition]?.id ?? message.dispatch?.message_id ?? (message.role === 'assistant' && message.target_agent_id
      ? message.references?.find(reference => reference.agent_id === message.author_id)?.message_id : undefined)
    const parentPosition = parentId ? positions.get(parentId) : undefined
    const parent = parentPosition === undefined ? undefined : messages[parentPosition]
    if (!parent || parentPosition === undefined || parentPosition >= index
      || (mentionPosition < 0 && parent.round_id && message.round_id && parent.round_id !== message.round_id)) {
      roots.push(message)
      continue
    }
    const siblings = replies.get(parent.id) ?? []
    siblings.push(message)
    replies.set(parent.id, siblings)
  }

  const ordered: AssistantChatMessage[] = []
  const append = (message: AssistantChatMessage) => {
    const children = replies.get(message.id) ?? []
    const assignments = message.assignments?.filter(assignment => !children.some(child =>
      child.role === 'assistant' && !child.dispatch && child.author_id === message.author_id
      && child.content === assignment.task
      && members.some(member => member.id === child.target_agent_id && member.name === assignment.name)))
    ordered.push(assignments?.length === message.assignments?.length ? message : { ...message, assignments })
    for (const reply of children) append(reply)
  }
  for (const root of roots) append(root)
  return ordered
}
