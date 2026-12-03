import { connectWebRtcDirect, type WebRtcConnectionHandle } from '../peerClient'
import { classifyConnectionFailure, WebRtcConnectionError, type ConnectionSnapshot, type WebRtcConnectionStage } from '../connectionDiagnostics'
import { connectionFailureMessage, diagnosticItems, type DiagnosticLabels } from '../diagnosticPresentation'
import { loadSessionPairKey, saveSessionPairKey, validWebRtcPairKey } from '../pairingLink'
import { runTcpProbe, type TcpProbeDiagnostics } from '../tcpProbeClient'
import { runWebRtcMultiPortProbe, type MultiPortProgress } from '../webrtcMultiPortProbe'

const methods = [
  { id: 'lan', name: '局域网直连' },
  { id: 'ipv6', name: 'IPv6 直连' },
  { id: 'relay', name: '加密中继', unavailable: '当前连接仅允许直连' },
  { id: 'upnp', name: 'UPnP 端口映射', unavailable: '未创建路由器映射' },
  { id: 'udp', name: 'IPv4 UDP 打洞' },
  { id: 'webrtc-multi', name: 'WebRTC 多端口探测' },
  { id: 'udp-multi', name: 'UDP 多端口（原生）' },
  { id: 'tcp', name: 'IPv4 TCP 打洞' },
] as const

type Method = typeof methods[number]['id']
type Result = 'waiting' | 'running' | 'success' | 'failed' | 'unverified' | 'stopped' | 'skipped'
interface TestReport {
  method: Method
  result: Result
  message: string
  time?: string
  durationMs?: number
  rttMs?: number
  connection?: { localType: string; remoteType: string; addressFamily?: string; testedPath?: string }
  ice?: ConnectionSnapshot
  udpMulti?: TcpProbeDiagnostics
  tcp?: TcpProbeDiagnostics
  multiPort?: MultiPortProgress
  failure?: string
}

type Labels = { steps: Record<WebRtcConnectionStage, string>; diagnostics: DiagnosticLabels; connectionTest: Record<string, string> }

/** Each method owns a fresh connection with independent diagnostics and cleanup. */
export function mountDirectTestPage(
  root: HTMLElement,
  deviceId: string,
  text: Labels,
  connect = connectWebRtcDirect,
  probe = runTcpProbe,
  onBack?: () => void,
): () => void {
  const t = text.connectionTest
  document.documentElement?.classList?.add('direct-test-active')
  root.innerHTML = `<main class="direct-test-page"><h1>${t.title}</h1><form class="webrtc-pair-form"><label for="test-key">${t.key}</label><input class="ws-input" id="test-key" type="password" autocomplete="off" minlength="24" maxlength="128" required><div class="webrtc-pair-footer"><a class="btn" href="?">${t.back}</a><button class="btn cancel" type="button" disabled>${t.stop}</button><button class="btn btn-primary" type="submit" disabled>全部测试</button></div></form><p class="direct-test-status" role="status" aria-live="polite">${t.waiting}</p><div class="direct-test-methods"></div></main>`
  const form = root.querySelector('form')!
  const key = root.querySelector<HTMLInputElement>('#test-key')!
  const submit = root.querySelector<HTMLButtonElement>('button[type=submit]')!
  const stop = root.querySelector<HTMLButtonElement>('.cancel')!
  const status = root.querySelector<HTMLElement>('[role=status]')!
  const list = root.querySelector('.direct-test-methods')!
  const reports = new Map<Method, TestReport>()
  const views = new Map<Method, {
    panel: HTMLDetailsElement; state: HTMLElement; message: HTMLElement; evidence: HTMLElement
    run: HTMLButtonElement; copy: HTMLButtonElement
  }>()
  let controller: AbortController | undefined
  key.value = loadSessionPairKey(deviceId)

  const resultText: Record<Result, string> = {
    waiting: '待测', running: '测试中', success: '成功', failed: '失败',
    unverified: '未验证', stopped: '已停止', skipped: '未运行',
  }
  const render = (report: TestReport) => {
    const view = views.get(report.method)!
    view.panel.dataset.result = report.result
    const totalSec = report.durationMs !== undefined ? `${(report.durationMs / 1000).toFixed(1)}s` : ''
    view.state.textContent = report.result === 'success' && report.rttMs !== undefined
      ? (totalSec ? `成功 · ${report.rttMs} ms / ${totalSec}` : `成功 · ${report.rttMs} ms`)
      : (totalSec && report.result !== 'waiting' && report.result !== 'running' && report.result !== 'skipped'
        ? `${resultText[report.result]} · ${totalSec}`
        : resultText[report.result])
    view.message.textContent = report.message
    view.copy.disabled = report.result === 'waiting' || report.result === 'running'
    const items = report.ice ? diagnosticItems(report.ice, text.diagnostics) : []
    if (report.ice?.families) {
      for (const side of ['local', 'remote'] as const) {
        const { ipv4, ipv6, mdns } = report.ice.families[side]
        items.push({ label: side === 'local' ? t.local : t.remote, value: `IPv4 ${ipv4} · IPv6 ${ipv6} · mDNS ${mdns}` })
      }
    }
    if (report.connection) items.push({ label: '候选对', value: `${report.connection.localType} / ${report.connection.remoteType}` })
    if (report.multiPort) items.push(
      { label: '并发连接', value: `${report.multiPort.started} · 失败 ${report.multiPort.failed}` },
      { label: '扩展探测发包', value: String(report.multiPort.sweepSent) },
      ...(report.multiPort.winner ? [{ label: '命中连接', value: String(report.multiPort.winner) }] : []),
    )
    if (report.udpMulti) {
      const d = report.udpMulti
      items.push(
        { label: '手机探测地址', value: d.localEndpoint || t.unavailable },
        { label: '桌面探测地址', value: d.remoteEndpoint || t.unavailable },
        { label: '手机 UDP 端口数', value: d.opened !== undefined ? String(d.opened) : t.unavailable },
        { label: '手机发包 / 收包', value: `${d.sent ?? '—'} / ${d.received ?? '—'}${d.validReceived !== undefined ? `（认证 ${d.validReceived}）` : ''}` },
        { label: '桌面发包 / 收包', value: `${d.desktopSent ?? '—'} / ${d.desktopReceived ?? '—'}${d.desktopValidReceived !== undefined ? `（认证 ${d.desktopValidReceived}）` : ''}` },
        ...(d.peer || d.desktopPeer ? [{ label: '命中路径', value: `${d.desktopPeer || '—'} ↔ ${d.peer || '—'}` }] : []),
        { label: '双向认证', value: `手机 ${d.authenticated ? '已通过' : '未完成'} · 桌面 ${d.desktopAuthenticated ? '已通过' : '未完成'}` },
        ...(d.errorType || d.desktopErrorType ? [{ label: t.tcpError, value: d.errorType || d.desktopErrorType || t.notReported }] : []),
      )
    }
    if (report.tcp) items.push(
      { label: t.tcpTarget, value: report.tcp.endpoint || t.unavailable },
      { label: t.tcpError, value: report.tcp.errorType || report.tcp.lastErrorType || t.notReported },
    )
    if (report.rttMs !== undefined && report.result === 'success') items.push({ label: '直连延迟', value: `${report.rttMs} ms` })
    if (report.durationMs !== undefined) items.push({ label: '总耗时', value: `${(report.durationMs / 1000).toFixed(1)} ${t.seconds}` })
    view.evidence.replaceChildren(...items.map(({ label, value }) => {
      const row = document.createElement('div'), dt = document.createElement('dt'), dd = document.createElement('dd')
      dt.textContent = label; dd.textContent = value; row.append(dt, dd); return row
    }))
  }
  const update = () => {
    const disabled = Boolean(controller) || !validWebRtcPairKey(key.value.trim())
    submit.disabled = disabled
    stop.disabled = !controller
    key.disabled = Boolean(controller)
    for (const [method, view] of views) view.run.disabled = disabled || reports.get(method)?.result === 'skipped'
  }

  async function runMethod(method: Method, pairKey: string, signal: AbortSignal) {
    const started = performance.now()
    const report: TestReport = { method, result: 'running', message: text.steps.configuration, time: new Date().toISOString() }
    reports.set(method, report)
    const view = views.get(method)!
    view.copy.textContent = '复制详情'
    render(report)
    let handle: WebRtcConnectionHandle | undefined
    try {
      let rtt: number
      if (method === 'udp-multi') {
        rtt = await probe({ udpMode: true, deviceId, pairKey, signal,
          onDiagnostics: value => { report.udpMulti = value; if (!signal.aborted) render(report) },
          onStage: value => { report.message = t[value] || text.steps[value as WebRtcConnectionStage] || value; if (!signal.aborted) render(report) } })
      } else if (method === 'tcp') {
        rtt = await probe({ deviceId, pairKey, signal,
          onDiagnostics: value => { report.tcp = value; if (!signal.aborted) render(report) },
          onStage: value => { report.message = t[value] || text.steps[value as WebRtcConnectionStage] || value; if (!signal.aborted) render(report) } })
      } else if (method === 'webrtc-multi') {
        const result = await runWebRtcMultiPortProbe({ deviceId, pairKey, signal,
          onStage: value => { report.message = text.steps[value]; if (!signal.aborted) render(report) },
          onDiagnostics: value => { report.ice = value; if (!signal.aborted) render(report) },
          onProgress: value => { report.multiPort = value; if (!signal.aborted) render(report) },
        }, connect)
        handle = result.handle
        rtt = result.rttMs
        const { localType, remoteType, testedPath } = handle.candidateInfo
        report.connection = { localType, remoteType, addressFamily: handle.addressFamily, testedPath }
      } else {
        handle = await connect({ deviceId, pairKey, signal, addressFamily: method === 'ipv6' ? 'ipv6' : 'ipv4',
          testPath: method === 'lan' ? 'lan' : method === 'udp' ? 'ipv4-punch' : undefined,
          onStage: value => { report.message = text.steps[value]; if (!signal.aborted) render(report) },
          onDiagnostics: value => { report.ice = value; if (!signal.aborted) render(report) } })
        const { localType, remoteType, testedPath } = handle.candidateInfo
        report.connection = { localType, remoteType, addressFamily: handle.addressFamily, testedPath }
        if ((method === 'lan' && testedPath !== 'lan') || (method === 'udp' && testedPath !== 'ipv4-punch')) {
          report.result = 'unverified'
          report.message = '实际选中的候选对未验证这条路径'
          return
        }
        rtt = await handle.transport.ping(3000)
      }
      report.rttMs = Math.round(rtt)
      report.result = 'success'
      report.message = '双向收发成功'
    } catch (cause) {
      if (cause instanceof WebRtcConnectionError) report.ice = cause.diagnostics
      const original = cause instanceof Error ? cause.message : '测试失败'
      const safeMessage = original.replaceAll(pairKey, '[已隐藏]').replace(/(?:https?|wss?):\/\/[^\s]+/gi, '[地址已隐藏]')
      const message = /address.family/i.test(original) || original === 'webrtc_multi_desktop_update_required' ? t.updateDesktop : t[original] || safeMessage
      const unverified = original === 'webrtc_multi_path_unverified'
      report.result = unverified ? 'unverified' : 'failed'
      report.failure = !unverified && report.ice ? classifyConnectionFailure(report.ice) : undefined
      report.message = unverified ? '实际选中的候选对未验证这条路径'
        : report.ice ? connectionFailureMessage(report.ice, message, text.diagnostics) : message
    } finally {
      handle?.close()
      if (signal.aborted) { report.result = 'stopped'; report.message = t.stopped }
      report.durationMs = Math.round(performance.now() - started)
      render(report)
    }
  }

  const run = async (selected: Method[]) => {
    if (controller || !validWebRtcPairKey(key.value.trim())) return
    const round = new AbortController()
    controller = round
    const pairKey = key.value.trim()
    update()
    status.textContent = '测试中'
    try {
      const isNativeProbe = (method: Method) => method === 'udp-multi' || method === 'tcp'
      const nativeSelected = selected.filter(isNativeProbe)
      const parallelSelected = selected.filter(method => !isNativeProbe(method))
      await Promise.all([
        ...parallelSelected.map(method => runMethod(method, pairKey, round.signal)),
        (async () => {
          for (const method of nativeSelected) {
            if (round.signal.aborted) break
            await runMethod(method, pairKey, round.signal)
          }
        })(),
      ])
    } finally {
      controller = undefined
      update()
      status.textContent = round.signal.aborted ? t.stopped : '测试完成'
    }
  }

  for (const method of methods) {
    const panel = document.createElement('details')
    panel.className = 'direct-test-method'
    panel.dataset.method = method.id
    panel.innerHTML = '<summary><span></span><span class="direct-test-method-state"></span></summary><div class="direct-test-method-body"><p></p><dl class="direct-test-details"></dl><div class="direct-test-actions"><button class="btn" type="button" data-run>单独测试</button><button class="btn" type="button" data-copy>复制详情</button></div></div>'
    panel.querySelector('summary span')!.textContent = method.name
    const testButton = panel.querySelector<HTMLButtonElement>('[data-run]')!
    const copy = panel.querySelector<HTMLButtonElement>('[data-copy]')!
    const unavailable = 'unavailable' in method ? method.unavailable
      : method.id === 'udp-multi' && !window.WorkStepTcpProbe ? t.udp_native_required
      : method.id === 'tcp' && !window.WorkStepTcpProbe ? t.tcp_native_required : undefined
    const report: TestReport = { method: method.id, result: unavailable ? 'skipped' : 'waiting', message: unavailable || '' }
    reports.set(method.id, report)
    views.set(method.id, { panel, state: panel.querySelector('.direct-test-method-state')!, message: panel.querySelector('p')!,
      evidence: panel.querySelector('dl')!, run: testButton, copy })
    testButton.hidden = Boolean(unavailable)
    testButton.onclick = () => { void run([method.id]) }
    copy.onclick = async () => {
      try {
        await navigator.clipboard.writeText(JSON.stringify({ test: 'direct-method-v1', ...reports.get(method.id) }, null, 2))
        copy.textContent = '已复制'
      } catch { copy.textContent = '复制失败，请重试' }
    }
    list.append(panel)
    render(report)
  }

  key.oninput = update
  const cancel = () => controller?.abort()
  stop.onclick = cancel
  window.addEventListener('pagehide', cancel)
  const backLink = root.querySelector<HTMLAnchorElement>('.webrtc-pair-footer a.btn')
  if (backLink && onBack) {
    backLink.onclick = event => {
      if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
      event.preventDefault()
      if (validWebRtcPairKey(key.value.trim())) saveSessionPairKey(deviceId, key.value.trim())
      cancel()
      onBack()
    }
  }
  form.onsubmit = event => {
    event.preventDefault()
    void run(methods.map(method => method.id).filter(method => reports.get(method)?.result !== 'skipped'))
  }
  update()
  return () => {
    cancel()
    window.removeEventListener('pagehide', cancel)
    document.documentElement?.classList?.remove('direct-test-active')
  }
}
