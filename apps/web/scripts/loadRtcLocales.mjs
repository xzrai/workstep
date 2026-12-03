import ts from 'typescript'
import vm from 'node:vm'
import { readFile } from 'node:fs/promises'

const LOCALE_SOURCES = [
  ['en-US', 'enUS'],
  ['zh-TW', 'zhTW'],
  ['ja-JP', 'jaJP'],
  ['fr-FR', 'frFR'],
  ['de-DE', 'deDE'],
  ['ar', 'ar'],
]

async function evaluateLocale(locale, deps = {}) {
  const source = await readFile(new URL(`../src/i18n/locales/${locale}.ts`, import.meta.url), 'utf8')
  const code = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText
  const moduleObj = { exports: {} }
  const sandbox = {
    module: moduleObj,
    exports: moduleObj.exports,
    require(specifier) {
      if (specifier === './zh-CN' && deps.zhCN) return { zhCN: deps.zhCN }
      throw new Error(`Unexpected locale dependency "${specifier}" in ${locale}`)
    },
  }
  vm.runInNewContext(code, sandbox, { filename: `${locale}.ts` })
  return moduleObj.exports
}

async function loadAllWebrtcP2p() {
  const { zhCN } = await evaluateLocale('zh-CN')
  const entries = [['zh-CN', zhCN.webrtcP2p]]
  const rest = await Promise.all(LOCALE_SOURCES.map(async ([locale, exportName]) => {
    const mod = await evaluateLocale(locale, { zhCN })
    return [locale, mod[exportName].webrtcP2p]
  }))
  return Object.fromEntries([...entries, ...rest])
}

export async function loadBootstrapRtcLocales() {
  const all = await loadAllWebrtcP2p()
  const result = {}
  for (const [locale, rtc] of Object.entries(all)) {
    result[locale] = {
      bootstrap: rtc.bootstrap,
      steps: rtc.steps,
      diagnostics: rtc.diagnostics,
      connectionTest: rtc.connectionTest,
      copyDiagnostics: rtc.copyDiagnostics,
      diagnosticsCopied: rtc.diagnosticsCopied,
      diagnosticsCopyFailed: rtc.diagnosticsCopyFailed,
      pairKey: rtc.pairKey,
      showKey: rtc.showKey,
      hideKey: rtc.hideKey,
      connect: rtc.connect,
      connecting: rtc.connecting,
      directMode: rtc.directMode,
      directConnected: rtc.directConnected,
      directConnectedIpv6: rtc.directConnectedIpv6,
      directConnectedIpv4: rtc.directConnectedIpv4,
      directConnectedLan: rtc.directConnectedLan,
      directConnectedUdpMulti: rtc.directConnectedUdpMulti,
      modes: rtc.modes,
      udpDirectNativeRequired: rtc.udpDirectNativeRequired,
      udpDirectDesktopUpdateRequired: rtc.udpDirectDesktopUpdateRequired,
    }
  }
  return result
}

export async function loadNativeTestRtcLocales() {
  const all = await loadAllWebrtcP2p()
  const result = {}
  for (const [locale, rtc] of Object.entries(all)) {
    result[locale] = {
      steps: rtc.steps,
      connectionTest: rtc.connectionTest,
    }
  }
  return result
}
