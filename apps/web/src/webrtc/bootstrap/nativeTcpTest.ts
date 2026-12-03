import { runTcpProbe, type TcpProbeDiagnostics } from '../tcpProbeClient'
import { loadSessionPairKey, validWebRtcPairKey } from '../pairingLink'

/** Bundled in mobile apps so deploying a test never requires a gateway update. */
export function mountNativeTcpTest(root: HTMLElement, deviceId: string,
  text: { steps: Record<string, string>; connectionTest: Record<string, string> }, run = runTcpProbe) {
  const t = text.connectionTest
  document.documentElement?.classList?.add('direct-test-active')
  root.innerHTML = `<main class="direct-test-page"><h1>直连测试</h1><form class="webrtc-pair-form"><label for="tcp-key">${t.key}</label><input id="tcp-key" class="ws-input" type="password" autocomplete="off" required><div class="webrtc-pair-footer"><button class="btn btn-primary udp" type="submit" data-mode="udp" disabled>UDP 多端口测试</button><button class="btn" type="submit" data-mode="compare" formnovalidate>UDP 映射对照</button><button class="btn" type="submit" data-mode="tcp" disabled>TCP 测试</button><button class="btn mapping" type="submit" data-mode="mapping" disabled>检测端口映射</button><button class="btn stop" type="button" disabled>${t.stop}</button><button class="btn copy" type="button" disabled>复制结果</button><a class="btn" href="?">${t.back}</a></div></form><p role="status" class="direct-test-status">${t.waiting}</p><dl class="direct-test-details"></dl></main>`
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
  const udpText: Record<string,string> = {udp_desktop_update_required:'请更新 Mac 后台以测试多个 UDP 候选端口',udpMapping:'获取 UDP 地址',udpPunch:'UDP 多端口探测',probing:'多端口探测',verifying:'双向认证',ready:'已就绪',complete:'已完成',udp_mapping_failed:'手机 UDP 地址探测失败',udp_desktop_mapping_failed:'电脑 UDP 地址探测失败',udp_desktop_mapping_changed:'电脑 UDP 映射随目标变化，此方式无法继续',udp_desktop_timeout:'等待电脑测试结果超时',udp_punch_failed:'UDP 多端口直连未完成'}
  const state = (value: string | undefined) => value === 'listening_peer' ? '手机等待电脑连接' : value ? (udpText[value] || t['native_' + value] || t[value] || text.steps[value] || value) : '—'
  const render = () => {
    const mappingState = (value: string | undefined) => value === 'same' ? '两处映射一致' : value === 'changed' ? '两处映射不同' : '未完成比较'
    if (!evidence.mode) { details.replaceChildren(); return }
    const rows = evidence.mode === 'compare' ? [
      ['手机 UDP 本地端口', String(evidence.udpLocalPort ?? '—')],
      ...['原目标', '只换目标端口', '只换目标 IP', '原目标复测'].map((label, index) =>
        [label, evidence.observations?.[index] ?? '—']),
    ] : evidence.mode === 'udp' ? [
      ['手机候选端口数',String(evidence.candidateCount ?? '—')], ['电脑采用端口数',String(evidence.desktopCandidateCount ?? '—')],
      ['手机探测地址',evidence.localEndpoint || '—'], ['电脑探测地址',evidence.remoteEndpoint || '—'],
      ['当前操作',state(evidence.nativeStage || evidence.stage)], ['手机 UDP 端口数',String(evidence.opened ?? '—')],
      ['手机发送 / 收到',`${evidence.sent ?? '—'} / ${evidence.received ?? '—'}`], ['手机收到认证包',String(evidence.validReceived ?? '—')],
      ['电脑发送 / 收到',`${evidence.desktopSent ?? '—'} / ${evidence.desktopReceived ?? '—'}`], ['电脑收到认证包',String(evidence.desktopValidReceived ?? '—')],
      ['电脑发现手机地址',evidence.desktopPeer || '—'], ['手机确认电脑地址',evidence.peer || '—'],
      ['手机双向认证',evidence.authenticated ? '已通过' : '未完成'], ['电脑双向认证',evidence.desktopAuthenticated ? '已通过' : '未完成'],
      ['电脑阶段',state(evidence.desktopStage)], ['手机错误',evidence.errorType || '—'],
    ] : [
      ['探测服务 A', 'stun.nextcloud.com:443'], ['探测服务 B', 'Cloudflare:3478'],
      ['TCP 映射比较', mappingState(evidence.tcpMappingStatus)], ['TCP 两次本地端口', `${evidence.tcpLocalPort || '—'} / ${evidence.tcpComparisonLocalPort || '—'}`],
      ['TCP 映射 A', evidence.localEndpoint || evidence.tcpMappingError || '—'], ['TCP 映射 B', evidence.tcpComparisonEndpoint || evidence.tcpComparisonError || '—'],
      ['UDP 映射比较', mappingState(evidence.udpMappingStatus)], ['UDP 本地端口',String(evidence.udpLocalPort || '—')],
      ['UDP 映射 A',evidence.udpFirstEndpoint || evidence.udpFirstError || '—'], ['UDP 映射 B',evidence.udpSecondEndpoint || evidence.udpSecondError || '—'], ['手机公网 IPv4', evidence.localEndpoint || '—'],
      ['电脑公网 IPv4', evidence.remoteEndpoint || '—'], ['当前操作', state(evidence.nativeStage || evidence.stage)],
      ['连接目标', evidence.endpoint || '—'], ['手机连接尝试', String(evidence.attempts ?? '—')],
      ['手机 TCP 已连接', String(evidence.connected ?? '—')],
      ...(evidence.mode === 'connection' && evidence.listenWindows !== undefined ? [
        ['手机监听次数', String(evidence.listenWindows)], ['手机接受电脑连接', String(evidence.inboundAccepted ?? 0)],
      ] : []),
      ...(evidence.listenErrorType ? [['手机监听错误', evidence.listenErrorType]] : []),
      ['身份及双向收发', evidence.authenticated ? '已通过' : '未完成'],
      ['手机错误', evidence.lastErrorType || evidence.errorType || '—'], ['手机各类错误次数', evidence.errorCounts ? Object.entries(evidence.errorCounts).map(([key,value])=>`${key}: ${value}`).join(' · ') || '—' : '—'],
      ['电脑连接尝试', String(evidence.desktopAttempts ?? '—')], ['电脑接受连接', String(evidence.desktopAccepted ?? '—')],
      ['电脑阶段', state(evidence.desktopStage)], ['电脑错误', evidence.desktopErrorType || '—'],
    ]
    details.replaceChildren(...rows.map(([label, value]) => {
      const row = document.createElement('div'), dt = document.createElement('dt'), dd = document.createElement('dd')
      dt.textContent = label; dd.textContent = value; row.append(dt, dd); return row
    }))
  }
  const cancel = () => controller?.abort()
  stop.onclick = cancel
  window.addEventListener('pagehide', cancel)
  copy.onclick = () => { void navigator.clipboard.writeText(report).then(() => { copy.textContent = '已复制' }, () => { copy.textContent = '复制失败，请截图' }) }
  form.onsubmit = event => {
    event.preventDefault()
    const mode = (event as SubmitEvent).submitter?.getAttribute('data-mode')
    const compareUdp = mode === 'compare'
    if (busy || (!compareUdp && !validWebRtcPairKey(key.value.trim()))) return
    controller = new AbortController(); const signal = controller.signal
    busy = true; report = ''; copy.disabled = true; copy.textContent = '复制结果'; evidence = { stage: 'configuration' }; update(); render()
    const mappingOnly = mode === 'mapping', udpMode = mode !== 'tcp' && !mappingOnly && !compareUdp
    const started = performance.now(); stage = text.steps.configuration
    status.classList.remove('webrtc-pair-error')
    const progress = () => {
      const spinner = document.createElement('span'); spinner.className = 'spinner'; spinner.setAttribute('aria-hidden', 'true')
      status.replaceChildren(spinner, ` ${stage} · ${((performance.now() - started) / 1000).toFixed(1)} 秒`)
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
          status.textContent = stable ? 'UDP 映射对照完成' : complete ? '原目标映射已变化' : 'UDP 映射对照不完整'
          return
        }
        outcome = mappingOnly ? 'mapping_checked' : 'success'; status.textContent = mappingOnly ? '端口映射检测完成' : `${udpMode ? 'UDP 多端口' : 'TCP IPv4'} 直连成功 · ${Math.round(rtt)} ms`
      } catch (cause) {
        outcome = signal.aborted ? 'cancelled' : 'failed'
        error = cause instanceof Error ? cause.message : 'tcp_probe_failed'
        status.textContent = signal.aborted ? t.stopped : (udpText[error] || t[error] || error)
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
