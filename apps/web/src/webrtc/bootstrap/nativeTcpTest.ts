import { runTcpProbe, type TcpProbeDiagnostics } from '../tcpProbeClient'
import { loadSessionPairKey, validWebRtcPairKey } from '../pairingLink'
import { formatTemplate } from './i18n'

/** Bundled in mobile apps so deploying a test never requires a gateway update. */
export function mountNativeTcpTest(root: HTMLElement, deviceId: string,
  text: { steps: Record<string, string>; connectionTest: Record<string, string> }, run = runTcpProbe) {
  const t = text.connectionTest
  document.documentElement?.classList?.add('direct-test-active')
  root.innerHTML = `<main class="direct-test-page"><h1>${t.title}</h1><form class="webrtc-pair-form"><label for="tcp-key">${t.key}</label><input id="tcp-key" class="ws-input" type="password" autocomplete="off" required><div class="webrtc-pair-footer"><button class="btn btn-primary udp" type="submit" data-mode="udp" disabled>${t.nativeUdpTest}</button><button class="btn" type="submit" data-mode="compare" formnovalidate>${t.nativeUdpCompare}</button><button class="btn" type="submit" data-mode="tcp" disabled>${t.nativeTcpTest}</button><button class="btn mapping" type="submit" data-mode="mapping" disabled>${t.nativeMappingTest}</button><button class="btn stop" type="button" disabled>${t.stop}</button><button class="btn copy" type="button" disabled>${t.copyResult}</button><a class="btn" href="?">${t.back}</a></div></form><p role="status" class="direct-test-status">${t.waiting}</p><dl class="direct-test-details"></dl></main>`
  const key = root.querySelector<HTMLInputElement>('#tcp-key')!
  const form = root.querySelector('form')!
  const start = root.querySelector<HTMLButtonElement>('[data-mode=tcp]')!
  const udp = root.querySelector<HTMLButtonElement>('.udp')!
  const comparison = root.querySelector<HTMLButtonElement>('[data-mode=compare]')!
  const mapping = root.querySelector<HTMLButtonElement>('.mapping')!
  const stop = root.querySelector<HTMLButtonElement>('.stop')!
  const copy = root.querySelector<HTMLButtonElement>('.copy')!
  const status = root.querySelector<HTMLElement>('[role=status]')!
  const details = root.querySelector('dl')!
  let controller: AbortController | undefined, timer: ReturnType<typeof setInterval> | undefined
  let evidence: TcpProbeDiagnostics = { stage: 'configuration' }, stage = t.waiting, busy = false, report = ''
  key.value = loadSessionPairKey(deviceId)
  const update = () => { start.disabled = busy || !validWebRtcPairKey(key.value.trim()); mapping.disabled = start.disabled; udp.disabled = start.disabled; stop.disabled = !busy; key.disabled = busy; comparison.disabled = busy }
  key.oninput = update
  const state = (value: string | undefined) => value ? (t[value] || t['native_' + value] || text.steps[value] || value) : '—'
  const render = () => {
    const mappingState = (value: string | undefined) => value === 'same' ? t.mappingSame : value === 'changed' ? t.mappingChanged : t.mappingIncomplete
    if (!evidence.mode) { details.replaceChildren(); return }
    const rows = evidence.mode === 'compare' ? [
      [t.phoneUdpLocalPort, String(evidence.udpLocalPort ?? '—')],
      ...[t.compareBaseline, t.compareDiffPort, t.compareDiffIp, t.compareRetest].map((label, index) =>
        [label, evidence.observations?.[index] ?? '—']),
    ] : evidence.mode === 'udp' ? [
      [t.phoneCandidatePorts, String(evidence.candidateCount ?? '—')], [t.desktopCandidatePorts, String(evidence.desktopCandidateCount ?? '—')],
      [t.phoneProbeAddr, evidence.localEndpoint || '—'], [t.desktopProbeAddr, evidence.remoteEndpoint || '—'],
      [t.tcpStage, state(evidence.nativeStage || evidence.stage)], [t.phoneUdpPorts, String(evidence.opened ?? '—')],
      [t.phoneSentReceived, `${evidence.sent ?? '—'} / ${evidence.received ?? '—'}`], [t.phoneValidPackets, String(evidence.validReceived ?? '—')],
      [t.desktopSentReceived, `${evidence.desktopSent ?? '—'} / ${evidence.desktopReceived ?? '—'}`], [t.desktopValidPackets, String(evidence.desktopValidReceived ?? '—')],
      [t.desktopObservedPhone, evidence.desktopPeer || '—'], [t.phoneConfirmedDesktop, evidence.peer || '—'],
      [t.phoneAuth, evidence.authenticated ? t.authPassed : t.authPending], [t.desktopAuth, evidence.desktopAuthenticated ? t.authPassed : t.authPending],
      [t.desktopStage, state(evidence.desktopStage)], [t.phoneError, evidence.errorType || '—'],
    ] : [
      [t.probeServiceA, 'stun.nextcloud.com:443'], [t.probeServiceB, 'Cloudflare:3478'],
      [t.tcpMappingCompare, mappingState(evidence.tcpMappingStatus)], [t.tcpLocalPorts, `${evidence.tcpLocalPort || '—'} / ${evidence.tcpComparisonLocalPort || '—'}`],
      [t.tcpMappingA, evidence.localEndpoint || evidence.tcpMappingError || '—'], [t.tcpMappingB, evidence.tcpComparisonEndpoint || evidence.tcpComparisonError || '—'],
      [t.udpMappingCompare, mappingState(evidence.udpMappingStatus)], [t.udpLocalPort, String(evidence.udpLocalPort ?? '—')],
      [t.udpMappingA, evidence.udpFirstEndpoint || evidence.udpFirstError || '—'], [t.udpMappingB, evidence.udpSecondEndpoint || evidence.udpSecondError || '—'], [t.phonePublicIpv4, evidence.localEndpoint || '—'],
      [t.desktopPublicIpv4, evidence.remoteEndpoint || '—'], [t.tcpStage, state(evidence.nativeStage || evidence.stage)],
      [t.connectTarget, evidence.endpoint || '—'], [t.phoneConnectAttempts, String(evidence.attempts ?? '—')],
      [t.phoneTcpConnected, String(evidence.connected ?? '—')],
      ...(evidence.mode === 'connection' && evidence.listenWindows !== undefined ? [
        [t.phoneListenCount, String(evidence.listenWindows)], [t.phoneInboundAccepted, String(evidence.inboundAccepted ?? 0)],
      ] : []),
      ...(evidence.listenErrorType ? [[t.phoneListenError, evidence.listenErrorType]] : []),
      [t.identityAndExchange, evidence.authenticated ? t.authPassed : t.authPending],
      [t.phoneError, evidence.lastErrorType || evidence.errorType || '—'], [t.phoneErrorCounts, evidence.errorCounts ? Object.entries(evidence.errorCounts).map(([key, value]) => `${key}: ${value}`).join(' · ') || '—' : '—'],
      [t.desktopConnectAttempts, String(evidence.desktopAttempts ?? '—')], [t.desktopAccepted, String(evidence.desktopAccepted ?? '—')],
      [t.desktopStage, state(evidence.desktopStage)], [t.desktopError, evidence.desktopErrorType || '—'],
    ]
    details.replaceChildren(...rows.map(([label, value]) => {
      const row = document.createElement('div'), dt = document.createElement('dt'), dd = document.createElement('dd')
      dt.textContent = label; dd.textContent = value; row.append(dt, dd); return row
    }))
  }
  const cancel = () => controller?.abort()
  stop.onclick = cancel
  window.addEventListener('pagehide', cancel)
  copy.onclick = () => { void navigator.clipboard.writeText(report).then(() => { copy.textContent = t.copied }, () => { copy.textContent = t.copyFailedScreenshot }) }
  form.onsubmit = event => {
    event.preventDefault()
    const mode = (event as SubmitEvent).submitter?.getAttribute('data-mode')
    const compareUdp = mode === 'compare'
    if (busy || (!compareUdp && !validWebRtcPairKey(key.value.trim()))) return
    controller = new AbortController(); const signal = controller.signal
    busy = true; report = ''; copy.disabled = true; copy.textContent = t.copyResult; evidence = { stage: 'configuration' }; update(); render()
    const mappingOnly = mode === 'mapping', udpMode = mode !== 'tcp' && !mappingOnly && !compareUdp
    const started = performance.now(); stage = text.steps.configuration
    status.classList.remove('webrtc-pair-error')
    const progress = () => {
      const spinner = document.createElement('span'); spinner.className = 'spinner'; spinner.setAttribute('aria-hidden', 'true')
      status.replaceChildren(spinner, ` ${stage} · ${((performance.now() - started) / 1000).toFixed(1)} ${t.seconds}`)
    }
    progress(); timer = setInterval(progress, 100)
    void (async () => {
      let outcome = 'failed', error = '', rtt: number | undefined
      try {
        rtt = await run({ mappingOnly, udpMode, compareUdp, deviceId, pairKey: key.value.trim(), signal,
          onStage: value => { stage = state(value) }, onDiagnostics: value => { evidence = value; render() } })
        if (signal.aborted) throw new Error('cancelled')
        if (compareUdp) {
          const values = evidence.observations ?? []
          const complete = values.length === 4 && values.every(value => /^\d+\.\d+\.\d+\.\d+:\d+$/.test(value))
          const stable = complete && values[0] === values[3]
          rtt = undefined
          outcome = stable ? 'mapping_checked' : 'inconclusive'
          status.textContent = stable ? t.udpCompareDone : complete ? t.udpCompareChanged : t.udpCompareIncomplete
          return
        }
        outcome = mappingOnly ? 'mapping_checked' : 'success'
        status.textContent = mappingOnly ? t.mappingCheckDone : formatTemplate(t.nativeDirectSuccess, { method: udpMode ? t.nativeMethodUdp : t.nativeMethodTcp, rtt: Math.round(rtt) })
      } catch (cause) {
        outcome = signal.aborted ? 'cancelled' : 'failed'
        error = cause instanceof Error ? cause.message : 'tcp_probe_failed'
        status.textContent = signal.aborted ? t.stopped : (t[error] || error)
        status.classList.toggle('webrtc-pair-error', !signal.aborted)
      } finally {
        clearInterval(timer); busy = false; update(); render(); copy.disabled = false
        report = JSON.stringify({ test: compareUdp ? 'udp-mapping-control-v1' : udpMode ? 'udp-multi-v1' : 'tcp-ipv4-v2', time: new Date().toISOString(), outcome, error,
          rtt_ms: rtt, duration_ms: Math.round(performance.now() - started), ...evidence }, null, 2)
      }
    })()
  }
  render(); update()
}
