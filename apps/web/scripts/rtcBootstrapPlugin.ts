import { build, type Plugin, type ResolvedConfig } from 'vite'
import { createHash } from 'node:crypto'
import { readFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'
import { loadBootstrapRtcLocales } from './loadRtcLocales.mjs'

function shortHash(content: string | Uint8Array): string {
  return createHash('sha256').update(content).digest('hex').slice(0, 12)
}

/** A separate bundle prevents the gateway entry from importing the workbench. */
export function rtcBootstrapPlugin(): Plugin {
  let config:ResolvedConfig
  return {
    name:'workstep-rtc-bootstrap',
    configResolved(value){config=value},
    async generateBundle(){
      // Embed only connection labels for all builtin locales; the entry page must not import React/Zustand.
      const locales=await loadBootstrapRtcLocales()
      const result=await build({configFile:false,root:config.root,publicDir:false,logLevel:'warn',define:{__WORKSTEP_RTC_LOCALES__:JSON.stringify(locales)},
        build:{write:false,minify:true,cssTarget:['chrome80','safari13'],lib:{entry:fileURLToPath(new URL('../src/webrtc/bootstrap/main.ts',import.meta.url)),formats:['es'],fileName:()=> 'bootstrap.js',cssFileName:'style'},
          rolldownOptions:{output:{inlineDynamicImports:true,assetFileNames:'[name][extname]'}}}})
      const bundles=Array.isArray(result)?result:[result]
      let jsHash='',cssHash=''
      for(const bundle of bundles)if('output'in bundle)for(const file of bundle.output){
        const outName=file.fileName.endsWith('.css')?'style.css':file.fileName
        const content=file.type==='chunk'?file.code:file.source
        if(outName==='bootstrap.js')jsHash=shortHash(content)
        if(outName==='style.css')cssHash=shortHash(content)
        this.emitFile({type:'asset',fileName:'rtc-bootstrap/'+outName,source:content})
      }
      const cssQuery=cssHash?`?v=${cssHash}`:''
      const jsQuery=jsHash?`?v=${jsHash}`:''
      this.emitFile({type:'asset',fileName:'rtc-bootstrap/worker.js',source:await readFile(new URL('../src/webrtc/bootstrap/worker.js',import.meta.url),'utf8')})
      this.emitFile({type:'asset',fileName:'rtc-bootstrap/index.html',source:`<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><title>WorkStep</title><style>body{margin:0;background:#f5f5f7}</style><link id="rtc-bootstrap-style" rel="stylesheet" href="/p2p-bootstrap/style.css${cssQuery}"></head><body><div id="root"></div><script type="module" src="/p2p-bootstrap/bootstrap.js${jsQuery}"></script></body></html>`})
    },
  }
}
