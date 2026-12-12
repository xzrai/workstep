import { useLayoutEffect, useRef, useState, type ClipboardEvent, type DragEvent } from 'react'
import { fsApi } from '../api/client'
import type { ChatInputImageAttach } from '../components/ChatInput'
import { useI18n } from '../i18n'
import { formatMarkdownAttachment } from '../utils/markdownAttachment'
import { splitMarkdownImages } from '../utils/markdownImages'

interface AttachmentOptions {
  imageAttach?: ChatInputImageAttach
  valueRef: { current: string }
  cursor: number
  draftOwner?: string | null
  onChange: (value: string) => void
  onCursorChange: (cursor: number) => void
  undoSnapshotRef: { current: { before: string; after: string } | null }
  focusCursor: (markdown: string, cursor: number) => void
}

/** Pasted plain text beyond this many characters becomes a file attachment. */
export const LARGE_PASTE_TEXT_LIMIT = 8000

function pastedTextFile(text: string): File {
  const now = new Date()
  const pad = (value: number) => String(value).padStart(2, '0')
  const stamp = `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}`
    + `-${pad(now.getHours())}${pad(now.getMinutes())}${pad(now.getSeconds())}`
  return new File([text], `pasted-text-${stamp}.txt`, { type: 'text/plain' })
}

function diagnosticsFile(text: string | undefined): File | undefined {
  if (!text || text.length < 16 * 1024 || text.length > 2 * 1024 * 1024 ||
      !/^\s*\{\s*"schemaVersion"\s*:\s*1\s*,/.test(text.slice(0, 128))) return
  try {
    const report = JSON.parse(text)
    if (typeof report.exportedAt !== 'string' || !report.environment ||
        !('recording' in report) || !Array.isArray(report.logs) || typeof report.truncated !== 'boolean') return
    return new File([text], 'WorkStep-runtime-diagnostics.json', { type: 'application/json' })
  } catch {
    return
  }
}

/** Owns the upload and insertion transaction shared by picker, paste and drop. */
export function useChatInputAttachments({
  imageAttach, valueRef, cursor, draftOwner, onChange, onCursorChange, undoSnapshotRef, focusCursor,
}: AttachmentOptions) {
  const { t } = useI18n()
  const [uploadingImage, setUploadingImage] = useState(false)
  const [dragActive, setDragActive] = useState(false)
  const draftRef = useRef({ cursor, draftOwner })
  useLayoutEffect(() => {
    draftRef.current = { cursor, draftOwner }
  }, [cursor, draftOwner])
  const pendingUploads = useRef(0)

  const handleAttachments = async (files: File[]) => {
    if (!imageAttach || files.length === 0) return
    imageAttach.onError?.('')
    pendingUploads.current += 1
    setUploadingImage(true)
    const startingValue = valueRef.current
    const attachments: { markdown: string; isImage: boolean }[] = []
    try {
      for (const file of files) {
        const isImage = file.type.startsWith('image/')
        try {
          const uploaded = imageAttach.upload
            ? await imageAttach.upload(file, imageAttach.prefix)
            : isImage
              ? await fsApi.uploadImage(file, imageAttach.projectId!, imageAttach.prefix)
              : await fsApi.uploadFile(file, imageAttach.projectId!, imageAttach.prefix)
          attachments.push({ markdown: formatMarkdownAttachment(file, uploaded.url), isImage })
        } catch (reason) {
          imageAttach.onError?.(reason instanceof Error
            ? reason.message
            : isImage ? t('chatInput.imageUploadFailed') : t('chatInput.fileUploadFailed'))
        }
      }
      if (!attachments.length || draftRef.current.draftOwner !== draftOwner) return
      const previousValue = valueRef.current
      let nextValue = previousValue
      const insertionCursor = previousValue === startingValue ? cursor : draftRef.current.cursor
      let nextCursor = Math.max(0, Math.min(insertionCursor, nextValue.length))
      for (const { markdown, isImage } of attachments) {
        const before = nextValue.slice(0, nextCursor)
        const after = nextValue.slice(nextCursor)
        const beforeEndsWithImage = splitMarkdownImages(before)
          .some((segment) => segment.type === 'image' && segment.end === before.length)
        const afterStartsWithImage = splitMarkdownImages(after)
          .some((segment) => segment.type === 'image' && segment.start === 0)
        const prefix = !isImage && before && !before.endsWith('\n') && !beforeEndsWithImage
          ? '\n\n'
          : ''
        const suffix = !isImage && after && !after.startsWith('\n') && !afterStartsWithImage
          ? '\n\n'
          : ''
        nextValue = before + prefix + markdown + suffix + after
        nextCursor = before.length + prefix.length + markdown.length + suffix.length
      }
      undoSnapshotRef.current = { before: previousValue, after: nextValue }
      valueRef.current = nextValue
      draftRef.current.cursor = nextCursor
      onChange(nextValue)
      onCursorChange(nextCursor)
      requestAnimationFrame(() => {
        if (draftRef.current.draftOwner === draftOwner && valueRef.current === nextValue) focusCursor(nextValue, nextCursor)
      })
    } finally {
      pendingUploads.current -= 1
      if (pendingUploads.current === 0) setUploadingImage(false)
    }
  }

  const handleAttachPaste = (event: ClipboardEvent<HTMLTextAreaElement>) => {
    const files = Array.from(event.clipboardData?.items || [])
      .filter((item) => item.kind === 'file')
      .map((item) => item.getAsFile())
      .filter((file): file is File => Boolean(file))
    if (!files.length) {
      const text = event.clipboardData?.getData?.('text/plain')
      const report = diagnosticsFile(text)
      const pasted = text && text.length > LARGE_PASTE_TEXT_LIMIT ? pastedTextFile(text) : undefined
      const attachment = report ?? pasted
      if (attachment) files.push(attachment)
    }
    if (files.length === 0) return
    event.preventDefault()
    void handleAttachments(files)
  }

  const handleDrop = (event: DragEvent<HTMLDivElement>) => {
    if (!imageAttach) return
    const files = Array.from(event.dataTransfer?.files || [])
    setDragActive(false)
    if (files.length === 0) return
    event.preventDefault()
    void handleAttachments(files)
  }

  return {
    uploadingImage, dragActive, setDragActive, handleAttachments, handleAttachPaste, handleDrop,
  }
}
