import { forwardRef, useEffect, useState, type IframeHTMLAttributes } from 'react'
import { isWebRtcRemoteBrowser } from '../webrtc/webrtcLocation'
import { DirectHtmlResources } from '../webrtc/directHtmlResources'
import Spinner from './Spinner'
import { useI18n } from '../i18n'
import './HtmlPreviewFrame.css'

/** Keeps native HTTP frames locally; direct frames receive an isolated offline document. */
export const HtmlPreviewFrame=forwardRef<HTMLIFrameElement,IframeHTMLAttributes<HTMLIFrameElement> & {entryDocument?: string}>(function HtmlPreviewFrame({src,srcDoc,entryDocument,...props},ref){
  const {t}=useI18n()
  const direct=isWebRtcRemoteBrowser()&&Boolean(src)
  const [result,setResult]=useState<{src:string;html:string}>()
  useEffect(()=>{
    if(!direct||!src)return
    const root=new URL('.',new URL(src,window.location.href)).href
    // The root is the ticket directory, independent of nested entry paths.
    const match=root.match(/^(.*\/api\/fs\/html-resource\/[^/]+\/[^/]+\/)/)
    if(!match)return
    const resources=new DirectHtmlResources(match[1]);let active=true
    void resources.entryDocument(new URL(src,window.location.href).href, entryDocument).then(html=>{if(active)setResult({src,html})}).catch(error=>{
      if(active){const document=new window.DOMParser().parseFromString('<p></p>','text/html');document.querySelector('p')!.textContent=String(error);setResult({src,html:document.documentElement.outerHTML})}
    })
    return()=>{active=false;resources.dispose()}
  },[direct,src,entryDocument])
  const loading=direct&&(!result||result.src!==src)
  return <>
    {loading&&<div className="html-preview-loading" role="status"><Spinner/>{t('common.loading')}</div>}
    <iframe {...props} ref={ref} aria-busy={loading||undefined} src={direct?undefined:src} srcDoc={direct?(result&&result.src===src?result.html:'<!doctype html>'):srcDoc}/>
  </>
})
