import { useState } from 'react'
import { useCompactLayout } from '../hooks/useCompactLayout'
import { useI18n } from '../i18n'
import { copyText } from '../utils/clipboard'
import { relativeMessageFilePath } from '../utils/messageFileChanges'
import MarqueeText from './MarqueeText'
import './CopyablePath.css'

/**
 * `projectRoot` only affects what is *read*: the visible text becomes
 * repository-relative so a screenshot or shared screen does not carry the
 * developer's home directory. The tooltip, accessible name and clipboard
 * payload keep the full path, which is what a caller actually needs to act on.
 */
export default function CopyablePath({ path, projectRoot, autoScroll = false }: { path: string; projectRoot?: string; autoScroll?: boolean }) {
  const { t } = useI18n()
  const compact = useCompactLayout()
  const [result, setResult] = useState<{ path: string; ok: boolean } | null>(null)
  const notice = result?.path === path
    ? t(result.ok ? 'common.copied' : 'meta.copyFailed')
    : ''
  const display = relativeMessageFilePath(path, projectRoot)

  return (
    <button
      type="button"
      className="copyable-path"
      title={path}
      aria-label={`${t('fileMenu.copyPath')}: ${path}`}
      onClick={async () => setResult({ path, ok: await copyText(path) })}
    >
      {compact || autoScroll ? (
        <MarqueeText key={path} className="copyable-path-text" text={display} dir="ltr" forceActive />
      ) : (
        <span className="copyable-path-text" dir="ltr">{display}</span>
      )}
      <span className="copyable-path-status" role="status">{notice}</span>
    </button>
  )
}
