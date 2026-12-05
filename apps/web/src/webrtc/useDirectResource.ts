import { useEffect, useState } from 'react'
import { isWebRtcRemoteBrowser, webrtcWorkspacePath } from './webrtcLocation'
import { gatewayFetch } from '../utils/gatewayWorkspacePath'
import { browserActorHeaders } from '../utils/browserActor'
import { retryWebRtcTransfer } from './retryTransfer'
import { shouldProxyWebRtcHttp } from './transportAdapter'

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
  const [attempt,setAttempt]=useState(0)
  const [loaded,setLoaded]=useState<{source:string;attempt:number;url?:string;failed?:boolean;percent?:number}>()
  useEffect(()=>{
    if(!direct||!source||streaming)return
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
  },[source,direct,streaming,attempt,bufferLimit])
  const result=loaded?.source===source&&loaded.attempt===attempt?loaded:undefined
  return {
    url:streaming||(direct?result?.url:source),
    failed:direct&&!streaming&&result?.failed,
    percent:result?.percent,
    retry:()=>setAttempt(current=>current+1),
  }
}
