import type { MarkdownTextSegment } from './markdownImages'

type MarkdownAttachment = Pick<File, 'name' | 'type'>

export interface MarkdownPastedTextSegment {
  type: 'pasted-text'
  markdown: string
  start: number
  end: number
}

export function splitPastedTextLinks(segment: MarkdownTextSegment): (MarkdownTextSegment | MarkdownPastedTextSegment)[] {
  const parts: (MarkdownTextSegment | MarkdownPastedTextSegment)[] = []
  let cursor = 0
  // Keep the upload's paragraph separators in the draft, outside the editable text runs.
  for (const match of segment.markdown.matchAll(/(\n\n)?(\[pasted-text-\d{8}-\d{6}\.txt\]\([^\s)]+\))(?:\n\n)?/g)) {
    const [surroundedLink, leadingSeparator, link] = match
    const textEnd = segment.start + match.index
    if (match.index > cursor) {
      parts.push({ type: 'text', markdown: segment.markdown.slice(cursor, match.index), start: segment.start + cursor, end: textEnd })
    }
    const start = textEnd + (leadingSeparator?.length ?? 0)
    parts.push({ type: 'pasted-text', markdown: link, start, end: start + link.length })
    cursor = match.index + surroundedLink.length
  }
  parts.push({ type: 'text', markdown: segment.markdown.slice(cursor), start: segment.start + cursor, end: segment.end })
  return parts
}

export function removeMarkdownAttachment(markdown: string, { start, end }: { start: number; end: number }): string {
  let before = markdown.slice(0, start)
  let after = markdown.slice(end)
  if (before.endsWith('\n\n') && after.startsWith('\n\n')) after = after.slice(2)
  else if (before.endsWith('\n') && after.startsWith('\n')) after = after.slice(1)
  else if (!after && before.endsWith('\n\n')) before = before.slice(0, -2)
  else if (!after && before.endsWith('\n')) before = before.slice(0, -1)
  else if (!before && after.startsWith('\n\n')) after = after.slice(2)
  else if (!before && after.startsWith('\n')) after = after.slice(1)
  return before + after
}

function escapeMarkdownLabel(label: string): string {
  return label.replace(/[\\[\]]/g, '\\$&')
}

export function formatMarkdownAttachment(
  file: MarkdownAttachment,
  url: string,
): string {
  const label = escapeMarkdownLabel(file.name || 'attachment')
  return file.type.startsWith('image/')
    ? `![${label}](${url})`
    : `[${label}](${url})`
}
