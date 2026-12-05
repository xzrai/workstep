import { useEffect, useState } from 'react'
import { useI18n } from '../i18n'
import { WEBRTC_CONNECTION_STAGES, type WebRtcStageTiming } from './peerClient'
import './WebRtcConnectionTimings.css'

export function WebRtcStageElapsed({ startedAt, durationMs, className }: {
  startedAt?: number
  durationMs?: number
  className?: string
}) {
  const { locale } = useI18n()
  const [clock, setClock] = useState(() => performance.now())
  useEffect(() => {
    if (startedAt === undefined) return
    const timer = window.setInterval(() => setClock(performance.now()), 250)
    return () => window.clearInterval(timer)
  }, [startedAt])
  const milliseconds = startedAt === undefined ? durationMs : Math.max(0, clock - startedAt)
  if (milliseconds === undefined) return <span aria-hidden="true">—</span>
  const label = milliseconds < 1000
    ? new Intl.NumberFormat(locale, { style: 'unit', unit: 'millisecond', maximumFractionDigits: 0 }).format(milliseconds)
    : new Intl.NumberFormat(locale, { style: 'unit', unit: 'second', maximumFractionDigits: 1, minimumFractionDigits: 1 }).format(milliseconds / 1000)
  return <span className={className}>{label}</span>
}

export function WebRtcConnectionTimings({ timings, startedAt, failed = false }: {
  timings: WebRtcStageTiming[]
  startedAt: number
  failed?: boolean
}) {
  const { t } = useI18n()
  return (
    <ol className="webrtc-stage-list" aria-label={t('webrtcP2p.timings')}>
      {WEBRTC_CONNECTION_STAGES.map((stage) => {
        const timing = timings.find(item => item.stage === stage)
        const current = timings.at(-1)?.stage === stage
        return (
          <li key={stage} aria-current={current ? 'step' : undefined} data-failed={current && failed || undefined}
            data-pending={timing === undefined || undefined}>
            <span>{t(`webrtcP2p.steps.${stage}`)}</span>
            <WebRtcStageElapsed startedAt={current && !failed ? startedAt : undefined} durationMs={timing?.durationMs} />
          </li>
        )
      })}
    </ol>
  )
}
