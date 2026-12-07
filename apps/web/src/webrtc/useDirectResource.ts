import { useEffect, useState } from 'react'
import { isWebRtcRemoteBrowser, webrtcWorkspacePath } from './webrtcLocation'
import { gatewayFetch } from '../utils/gatewayWorkspacePath'
import { browserActorHeaders } from '../utils/browserActor'
import { retryWebRtcTransfer } from './retryTransfer'
import { normalizeDaemonPath, shouldProxyWebRtcHttp } from './transportAdapter'

const MAX_CACHE_ENTRIES = 48
const MAX_CACHE_BYTES = 32 * 1024 * 1024

interface CachedBlobEntry {
  url: string
  bytes: number
}

interface InFlightBlobEntry {
  promise: Promise<Blob>
  consumers: number
  controller: AbortController
}

const immutableUrlCache = new Map<string, CachedBlobEntry>()
const inFlightBlobs = new Map<string, InFlightBlobEntry>()
let cachedBytes = 0

function normalizeResourceKey(source: string): string {
  try {
    return new URL(source, window.location.href).href
  } catch {
    return source
  }
}

function isImmutableUploadUrl(source: string): boolean {
  try {
    const pathname = normalizeDaemonPath(new URL(source, window.location.href).pathname)
    return pathname.startsWith('/api/fs/serve/') || pathname.includes('/.workstep/uploads/')
  } catch {
    return false
  }
}

function readCachedUrl(key: string): string | undefined {
  const hit = immutableUrlCache.get(key)
  if (!hit) return undefined
  immutableUrlCache.delete(key)
  immutableUrlCache.set(key, hit)
  return hit.url
}

function storeCachedBlob(key: string, blob: Blob): string {
  const existing = immutableUrlCache.get(key)
  if (existing) {
    immutableUrlCache.delete(key)
    immutableUrlCache.set(key, existing)
    return existing.url
  }
  const url = URL.createObjectURL(blob)
  if (blob.size > MAX_CACHE_BYTES) return url
  while (immutableUrlCache.size >= MAX_CACHE_ENTRIES || cachedBytes + blob.size > MAX_CACHE_BYTES) {
    const oldestKey = immutableUrlCache.keys().next().value
    if (!oldestKey) break
    const oldest = immutableUrlCache.get(oldestKey)!
    immutableUrlCache.delete(oldestKey)
    cachedBytes = Math.max(0, cachedBytes - oldest.bytes)
    URL.revokeObjectURL(oldest.url)
  }
  immutableUrlCache.set(key, { url, bytes: blob.size })
  cachedBytes += blob.size
  return url
}

export function clearDirectResourceCache(): void {
  for (const entry of immutableUrlCache.values()) {
    URL.revokeObjectURL(entry.url)
  }
  immutableUrlCache.clear()
  cachedBytes = 0
  for (const entry of inFlightBlobs.values()) {
    entry.controller.abort()
  }
  inFlightBlobs.clear()
}

function acquireDirectBlob(key: string, source: string): { promise: Promise<Blob>; release: () => void } {
  let entry = inFlightBlobs.get(key)
  if (!entry) {
    const controller = new AbortController()
    const promise = retryWebRtcTransfer(async () => {
      const response = await gatewayFetch(source, { signal: controller.signal, headers: browserActorHeaders() })
      if (!response.ok) {
        void response.body?.cancel().catch(() => undefined)
        throw new Error(`HTTP ${response.status}`)
      }
      return response.blob()
    }, controller.signal).finally(() => {
      if (inFlightBlobs.get(key)?.promise === promise) inFlightBlobs.delete(key)
    })
    entry = { promise, consumers: 0, controller }
    inFlightBlobs.set(key, entry)
  }
  entry.consumers++
  let released = false
  return {
    promise: entry.promise,
    release: () => {
      if (released) return
      released = true
      entry!.consumers--
      if (entry!.consumers <= 0 && inFlightBlobs.get(key) === entry) {
        inFlightBlobs.delete(key)
        entry!.controller.abort()
      }
    },
  }
}

export function directMediaResourceUrl(source: string): string | undefined {
  const prefix=webrtcWorkspacePath()
  if(!prefix||!source||!navigator.serviceWorker?.controller||window.WorkStepDirectResources||!shouldProxyWebRtcHttp(source))return
  const url=new URL(source,window.location.href)
  return `${prefix}/__host${url.pathname}${url.search}`
}

type ResourceOptions = {stream?: boolean; bufferLimit?: number}

export function useDirectResource(source: string, options?: ResourceOptions): string | undefined {
  return useDirectResourceState(source, options).url
}

export function useDirectResourceState(source: string, {stream, bufferLimit}: ResourceOptions = {}) {
  const direct=isWebRtcRemoteBrowser()&&Boolean(source)&&shouldProxyWebRtcHttp(source)
  const streaming=stream?directMediaResourceUrl(source):undefined
  const shareable=direct&&!streaming&&bufferLimit===undefined
  const key=shareable?normalizeResourceKey(source):''
  const immutable=shareable&&isImmutableUploadUrl(source)
  const cachedUrl=immutable?readCachedUrl(key):undefined
  const [attempt,setAttempt]=useState(0)
  const [loaded,setLoaded]=useState<{source:string;attempt:number;url?:string;failed?:boolean;percent?:number}>()
  useEffect(()=>{
    if(!direct||!source||streaming||cachedUrl)return
    if(shareable){
      let disposed=false, ownedUrl:string|undefined
      const handle=acquireDirectBlob(key,source)
      void handle.promise.then(blob=>{
        if(disposed)return
        if(immutable){
          setLoaded({source,attempt,url:storeCachedBlob(key,blob)})
        }else{
          ownedUrl=URL.createObjectURL(blob)
          setLoaded({source,attempt,url:ownedUrl})
        }
      }).catch(()=>{
        if(!disposed)setLoaded({source,attempt,failed:true})
      })
      return()=>{
        disposed=true
        handle.release()
        if(ownedUrl)URL.revokeObjectURL(ownedUrl)
      }
    }
    const controller=new AbortController()
    let url:string|undefined, disposed=false
    let timeout:ReturnType<typeof setTimeout>|undefined
    const armTimeout=()=>{
      clearTimeout(timeout)
      timeout=setTimeout(()=>controller.abort(),30000)
    }
    void retryWebRtcTransfer(async()=>{
      if(bufferLimit!==undefined)armTimeout()
      const response=await gatewayFetch(source,{signal:controller.signal,headers:browserActorHeaders()})
      if(!response.ok){
        void response.body?.cancel().catch(()=>undefined)
        throw new Error(`HTTP ${response.status}`)
      }
      if(bufferLimit===undefined)return response.blob()
      const size=Number(response.headers.get('content-length'))
      if(response.status!==200||!response.body||size>bufferLimit){
        void response.body?.cancel().catch(()=>undefined)
        throw new Error('Invalid media response')
      }
      let received=0, percent=0
      const body=response.body.pipeThrough(new TransformStream<Uint8Array,Uint8Array>({
        transform(chunk,output){
          armTimeout()
          received+=chunk.byteLength
          if(received>bufferLimit)throw new Error('Media preview size exceeded')
          const progress=size>0?Math.min(99,Math.floor(received*100/size)):0
          if(!disposed&&progress!==percent){
            percent=progress
            setLoaded({source,attempt,percent})
          }
          output.enqueue(chunk)
        },
      }))
      const blob=await new Response(body,{headers:response.headers}).blob()
      if(!blob.size||(size>0&&blob.size!==size))throw new Error('Incomplete media response')
      return blob
    },controller.signal).then(blob=>{
      if(disposed)return
      if(controller.signal.aborted)throw new Error('Media transfer timed out')
      url=URL.createObjectURL(blob);setLoaded({source,attempt,url})
    }).catch(()=>{
      if(!disposed)setLoaded({source,attempt,failed:true})
    }).finally(()=>clearTimeout(timeout))
    return()=>{disposed=true;clearTimeout(timeout);controller.abort();if(url)URL.revokeObjectURL(url)}
  },[source,direct,streaming,attempt,bufferLimit,shareable,key,immutable,cachedUrl])
  const result=loaded?.source===source&&loaded.attempt===attempt?loaded:undefined
  return {
    url:streaming||cachedUrl||(direct?result?.url:source),
    failed:direct&&!streaming&&!cachedUrl&&result?.failed,
    percent:result?.percent,
    retry:()=>setAttempt(current=>current+1),
  }
}
