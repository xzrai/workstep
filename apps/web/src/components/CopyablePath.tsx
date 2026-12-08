import { useState } from 'react'
import { useCompactLayout } from '../hooks/useCompactLayout'
import { useI18n } from '../i18n'
import { copyText } from '../utils/clipboard'
import MarqueeText from './MarqueeText'
import './CopyablePath.css'

export default function CopyablePath({ path, autoScroll = false }: { path: string; autoScroll?: boolean }) {
  const { t } = useI18n()
  const compact = useCompactLayout()
  const [result, setResult] = useState<{ path: string; ok: boolean } | null>(null)
  const notice = result?.path === path
    ? t(result.ok ? 'common.copied' : 'meta.copyFailed')
    : ''

  return (
    <button
      type="button"
      className="copyable-path"
      title={path}
      aria-label={`${t('fileMenu.copyPath')}: ${path}`}
      onClick={async () => setResult({ path, ok: await copyText(path) })}
    >
      {compact || autoScroll ? (
        <MarqueeText key={path} className="copyable-path-text" text={path} dir="ltr" forceActive />
      ) : (
        <span className="copyable-path-text" dir="ltr">{path}</span>
      )}
      <span className="copyable-path-status" role="status">{notice}</span>
    </button>
  )
}
