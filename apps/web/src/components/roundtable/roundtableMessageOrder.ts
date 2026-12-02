import type { AssistantChatMessage } from '../../stores/assistantStore'

export function orderRoundtableMessages(messages: readonly AssistantChatMessage[]): AssistantChatMessage[] {
  const positions = new Map(messages.map((message, index) => [message.id, index]))
  const replies = new Map<string, AssistantChatMessage[]>()
  const roots: AssistantChatMessage[] = []

  for (const [index, message] of messages.entries()) {
    const parentId = message.dispatch?.message_id ?? (message.role === 'assistant' && message.target_agent_id
      ? message.references?.find(reference => reference.agent_id === message.author_id)?.message_id : undefined)
    const parentPosition = parentId ? positions.get(parentId) : undefined
    const parent = parentPosition === undefined ? undefined : messages[parentPosition]
    if (message.status === 'running' || !parent || parentPosition === undefined || parentPosition >= index
      || (parent.round_id && message.round_id && parent.round_id !== message.round_id)) {
      roots.push(message)
      continue
    }
    const siblings = replies.get(parent.id) ?? []
    siblings.push(message)
    replies.set(parent.id, siblings)
  }

  const ordered: AssistantChatMessage[] = []
  const append = (message: AssistantChatMessage) => {
    ordered.push(message)
    for (const reply of replies.get(message.id) ?? []) append(reply)
  }
  for (const root of roots) append(root)
  return ordered
}
