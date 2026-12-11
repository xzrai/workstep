import type { AssistantChatEvent, AssistantChatMessage } from '../../stores/assistantStore'
import { isCommentaryEvent } from '../../utils/agui'
import { speechText, takeSpeechSentences } from '../../utils/speechOutput'

/** Preserve complete visible commentary separately from the playback cursor. */
function commentaryItems(events: AssistantChatMessage['events'], final = false) {
  const items: { key: string | AssistantChatEvent; text: string; complete: boolean }[] = []
  let item: typeof items[number] | undefined
  const flush = (complete: boolean) => {
    if (item) items.push({ ...item, complete })
    item = undefined
  }
  for (const event of events ?? []) {
    if (event.previewOnly) continue
    if (isCommentaryEvent(event) && (!event.role || event.role === 'assistant')) {
      const key = event.source_item_id || item?.key || event
      if (item && item.key !== key) flush(true)
      item ??= { key, text: '', complete: false }
      const update = event.content ?? event.delta ?? ''
      item.text = event.type === 'TEXT_MESSAGE_CONTENT' ? update : item.text + update
    } else if (event.type === 'TOOL_CALL_START' || event.type === 'TEXT_MESSAGE_END' || event.type === 'RUN_FINISHED') {
      flush(true)
    } else if (event.type === 'TEXT_MESSAGE_CHUNK' && event.role !== 'user' && event.delta?.trim()) {
      flush(true)
      break
    }
  }
  flush(final)
  return items
}

export function newCommentarySentences(
  events: AssistantChatMessage['events'],
  handled = new Map<string | AssistantChatEvent, number>(),
  final = false,
  limit = 120,
) {
  const sentences: string[] = []
  for (const item of commentaryItems(events, final)) {
    const text = speechText(item.text, item.complete)
    const consumed = handled.get(item.key) ?? 0
    const next = takeSpeechSentences(text.slice(consumed), item.complete, false, limit)
    handled.set(item.key, text.length - next.rest.length)
    sentences.push(...next.sentences)
  }
  return sentences
}

export function recordedCommentary(message: AssistantChatMessage) {
  if (message.role !== 'assistant') return []
  const preview = message.event_summary?.commentary_preview
  if (preview && message.status !== 'running' && !message.event_detail?.loaded) {
    return preview.map(({ text }) => text.trim()).filter(Boolean)
  }
  const live = commentaryItems(message.events, message.status !== 'running').map(item => item.text.trim()).filter(Boolean)
  return live.length ? live : (preview ?? []).map(({ text }) => text.trim()).filter(Boolean)
}
