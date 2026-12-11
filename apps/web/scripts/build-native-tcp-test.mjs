import { build } from 'vite'
import { readFile, writeFile, mkdir } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'
import { loadNativeTestRtcLocales } from './loadRtcLocales.mjs'

const root = fileURLToPath(new URL('../', import.meta.url))
const locales = await loadNativeTestRtcLocales()
const result = await build({configFile:false,root,publicDir:false,logLevel:'warn',define:{__WORKSTEP_RTC_LOCALES__:JSON.stringify(locales)},
  build:{write:false,minify:true,lib:{entry:fileURLToPath(new URL('../src/webrtc/bootstrap/nativeTcpTestEntry.ts',import.meta.url)),formats:['iife'],name:'WorkStepTcpTest'},
    rolldownOptions:{output:{inlineDynamicImports:true}}}})
let javascript = '', css = ''
for(const bundle of Array.isArray(result)?result:[result]) for(const file of bundle.output) {
  if(file.type === 'chunk') javascript += file.code
  else if(file.fileName.endsWith('.css')) css += String(file.source)
}
const html = '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><title>WorkStep</title><style>' + css + '</style></head><body><div id="root"></div><script>' + javascript.replaceAll('</script','<\\/script') + '</script></body></html>\n'
const targets = [
  new URL('../../android/app/src/main/assets/native-tcp-test.html', import.meta.url),
  new URL('../../ios/WorkStep/Resources/native-direct-test.html', import.meta.url),
]
for (const target of targets) {
  if (process.argv.includes('--check')) {
    if (await readFile(target, 'utf8') !== html) throw new Error('Bundled direct test page is stale; run yarn node scripts/build-native-tcp-test.mjs')
  } else {
    await mkdir(new URL('.', target), { recursive: true }); await writeFile(target, html)
  }
}
console.log('Bundled native direct test page: ' + Buffer.byteLength(html) + ' bytes per platform')
