import { useI18n } from '../i18n'
import { modelDownloading, type VoiceModelInstall } from '../api/speechModelInstall'
import Button from './Button'
import { formatVoiceModelSize } from './VoiceModelMirror'

export function VoiceModelSavedDownload({ install }: { install: VoiceModelInstall }) {
  const { t } = useI18n()
  const bytes = install.partial_bytes ?? 0
  return !modelDownloading(install) && bytes > 0 ? <p>{t('voiceModel.retained', { size: formatVoiceModelSize(bytes) })}</p> : null
}

export default function VoiceModelDownloadActions({ install, downloadLabel, disabled, startDisabled, onDownload, onPause, onDiscard, compact = false }: {
  install: VoiceModelInstall
  downloadLabel?: string
  disabled: boolean
  startDisabled: boolean
  onDownload: () => void
  onPause: () => void
  onDiscard?: () => void
  compact?: boolean
}) {
  const { t } = useI18n()
  const retained = (install.partial_bytes ?? 0) > 0
  if (modelDownloading(install)) return <Button size={compact ? 'sm' : undefined} title={t('voiceModel.pause')} aria-label={t('voiceModel.pause')} disabled={disabled} onClick={onPause}>
    {t(compact ? 'voiceModel.pauseShort' : 'voiceModel.pause')}
  </Button>
  const label = retained ? t('voiceModel.resume') : downloadLabel
  return <>
    {downloadLabel && <Button size={compact ? 'sm' : undefined} title={label} aria-label={label} disabled={disabled || startDisabled} onClick={onDownload}>
      {compact ? t(retained ? 'voiceModel.resumeShort' : install.stage === 'error' ? 'speech.retry' : 'voiceModel.download') : label}
    </Button>}
    {retained && onDiscard && <Button disabled={disabled} onClick={onDiscard}>{t('voiceModel.discard')}</Button>}
  </>
}
