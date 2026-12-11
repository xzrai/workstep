import { Fragment, type ReactNode } from 'react'
import './LinkifiedText.css'

const URL_RE = /https?:\/\/[^\s<>'"]+/g
const TRAILING_PUNCTUATION = new Set(['.', ',', ';', '!', '?', ':'])

function trimCandidateUrl(raw: string): { url: string; trailing: string } {
  let end = raw.length
  while (end > 0) {
    const ch = raw[end - 1]
    if (TRAILING_PUNCTUATION.has(ch)) {
      end -= 1
      continue
    }
    if (ch === ')' || ch === ']' || ch === '}') {
      const open = ch === ')' ? '(' : ch === ']' ? '[' : '{'
      const slice = raw.slice(0, end)
      const opens = slice.split(open).length - 1
      const closes = slice.split(ch).length - 1
      if (closes > opens) {
        end -= 1
        continue
      }
    }
    break
  }
  return { url: raw.slice(0, end), trailing: raw.slice(end) }
}

function safeHttpUrl(candidate: string): string | null {
  try {
    const parsed = new URL(candidate)
    if (parsed.protocol !== 'https:' && parsed.protocol !== 'http:') return null
    return candidate
  } catch {
    return null
  }
}

export default function LinkifiedText({ text }: { text: string }) {
  const matches = Array.from(text.matchAll(URL_RE))
  if (matches.length === 0) return text

  const parts: ReactNode[] = []
  let lastIndex = 0
  let key = 0
  for (const match of matches) {
    const start = match.index ?? 0
    if (start > lastIndex) {
      parts.push(text.slice(lastIndex, start))
    }
    const { url, trailing } = trimCandidateUrl(match[0])
    const safeUrl = safeHttpUrl(url)
    if (safeUrl) {
      parts.push(
        <a
          key={key++}
          className="linkified-text-link"
          href={safeUrl}
          target="_blank"
          rel="noopener noreferrer"
          onClick={(event) => event.stopPropagation()}
          onKeyDown={(event) => event.stopPropagation()}
        >
          {safeUrl}
        </a>,
      )
      if (trailing) parts.push(trailing)
    } else {
      parts.push(match[0])
    }
    lastIndex = start + match[0].length
  }
  if (lastIndex < text.length) {
    parts.push(text.slice(lastIndex))
  }
  return <Fragment>{parts}</Fragment>
}
