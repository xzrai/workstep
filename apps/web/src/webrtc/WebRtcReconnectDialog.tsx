import { useLayoutEffect, useRef } from 'react'
import Button from '../components/Button'
import Icon from '../components/Icon'
import Spinner from '../components/Spinner'
import { useOverlay } from '../hooks/useOverlay'
import { useI18n } from '../i18n'
import type { WebRtcStageTiming } from './connectionDiagnostics'
import { WebRtcStageElapsed } from './WebRtcConnectionTimings'
import './WebRtcReconnectDialog.css'

export function WebRtcReconnectDialog({ stage, startedAt, failure, onRetry }: {
  stage?: WebRtcStageTiming
  startedAt?: number
  failure?: string
  onRetry: () => void
}) {
  const { t } = useI18n()
  const dialogRef = useRef<HTMLDialogElement>(null)
  const failed = failure !== undefined
  useOverlay(true, () => {}, dialogRef, false, false)
  useLayoutEffect(() => {
    const dialog = dialogRef.current
    dialog?.showModal()
    return () => { dialog?.close() }
  }, [])

  return (
    <dialog ref={dialogRef} className="webrtc-reconnect-dialog" aria-labelledby="webrtc-reconnect-title"
      aria-describedby={failed ? 'webrtc-reconnect-error' : 'webrtc-reconnect-stage-label'}
      onCancel={event => event.preventDefault()}>
      <div className="webrtc-reconnect-heading">
        <h2 id="webrtc-reconnect-title">{t(failed ? 'webrtcP2p.reconnectFailed' : 'webrtcP2p.reconnecting')}</h2>
        {failed && <p id="webrtc-reconnect-error">{failure}</p>}
      </div>
      {(stage || !failed) && (
        <div className="webrtc-reconnect-stage" data-failed={failed || undefined}>
          {failed ? <Icon name="circle-alert" size={14} /> : <Spinner size={14} />}
          <span id="webrtc-reconnect-stage-label" className="webrtc-reconnect-stage-label" role="status">
            {t(stage ? `webrtcP2p.steps.${stage.stage}` : 'webrtcP2p.reconnectWaiting')}
          </span>
          {stage && (
            <WebRtcStageElapsed key={startedAt} startedAt={failed ? undefined : startedAt}
              durationMs={stage.durationMs} className="webrtc-reconnect-elapsed" />
          )}
        </div>
      )}
      {failed && <Button className="webrtc-reconnect-retry" variant="primary" onClick={onRetry}>{t('webrtcP2p.retry')}</Button>}
    </dialog>
  )
}
