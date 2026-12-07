import { useId, useState, type ComponentProps, type ReactNode } from 'react'
import { useI18n } from '../i18n'
import { modelDownloading } from '../api/speechModelInstall'
import Button from './Button'
import Icon from './Icon'
import VoiceModelDownloadActions from './VoiceModelDownloadActions'
import { formatVoiceModelSize } from './VoiceModelMirror'
import './VoiceModelRow.css'

type ModelAction = { run: () => void; disabled: boolean }

export default function VoiceModelRow({
  name, bytes, current, installed, source, description, download, select, remove, children,
}: {
  name: string
  bytes: number
  current: boolean
  installed: boolean
  source: string
  description?: string
  download: Omit<ComponentProps<typeof VoiceModelDownloadActions>, 'compact'>
  select?: ModelAction
  remove?: ModelAction
  children?: ReactNode
}) {
  const { t } = useI18n()
  const [expanded, setExpanded] = useState(false)
  const detailsId = useId()
  const size = formatVoiceModelSize(bytes)
  const { onDiscard, ...downloadProps } = download
  const canDiscard = !modelDownloading(download.install) && (download.install.partial_bytes ?? 0) > 0
  const status = t(installed ? current ? 'speech.currentModel' : 'speech.installedModel' : 'tts.notInstalled')
  return <li className="speech-model" data-current={current || undefined}>
    <div className="voice-model-summary">
      <strong className="voice-model-name" title={name}>{name}</strong>
      {current && <span className="voice-model-current" role="img" aria-label={t('tts.selected')} title={t('tts.selected')}>
        <Icon name="check" size={12} />
      </span>}
    </div>
    <span className="voice-model-size" title={t('voiceModel.size', { size })}>{size}</span>
    <div className="voice-model-actions">
      <VoiceModelDownloadActions {...downloadProps} compact />
      {select && <Button size="sm" title={t('speech.selectModel')} aria-label={t('speech.selectModel')}
        disabled={select.disabled} onClick={select.run}>{t('voiceModel.use')}</Button>}
      <Button size="sm" className="voice-model-more" aria-label={`${t('common.quickPromptMore')} · ${name}`}
        title={t('common.quickPromptMore')} aria-expanded={expanded} aria-controls={detailsId}
        onClick={() => setExpanded(!expanded)}><Icon name="ellipsis" size={16} /></Button>
    </div>
    <div className="voice-model-details" id={detailsId} hidden={!expanded}>
      <strong>{name}</strong>
      <p>{status}</p>
      {description && <p>{description}</p>}
      {installed && download.downloadLabel && <p>{download.downloadLabel}</p>}
      <div className="voice-model-detail-actions">
        <a href={source} target="_blank" rel="noreferrer">{t('tts.source')}</a>
        {onDiscard && canDiscard && <Button size="sm" disabled={download.disabled}
          onClick={() => { setExpanded(false); onDiscard() }}>{t('voiceModel.discard')}</Button>}
        {remove && <Button size="sm" disabled={remove.disabled}
          onClick={() => { setExpanded(false); remove.run() }}>{t('common.delete')}</Button>}
      </div>
    </div>
    <div className="voice-model-feedback">{children}</div>
  </li>
}
