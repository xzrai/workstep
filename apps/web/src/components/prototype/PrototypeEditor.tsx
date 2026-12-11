import { useEffect, useRef, useState, type CSSProperties, type KeyboardEvent, type PointerEvent } from 'react'
import { createPortal } from 'react-dom'
import { prototypeApi, type PrototypeState, type PrototypeDocument, type PrototypeSelection } from '../../api/prototype'
import { fsApi } from '../../api/client'
import { useI18n, localizeErrorDisplay } from '../../i18n'
import { HTML_PREVIEW_SANDBOX } from '../../utils/htmlPreviewCompat'
import { randomUuid } from '../../utils/uuid'
import Button from '../Button'
import Icon from '../Icon'
import { useOverlay } from '../../hooks/useOverlay'
import { useCompactLayout } from '../../hooks/useCompactLayout'
import ResizablePanel from '../ResizablePanel'
import ConfirmDialog from '../ConfirmDialog'
import PrototypeChat from './PrototypeChat'
import PrototypeInspector from './PrototypeInspector'
import PrototypeFiles from './PrototypeFiles'
import {PrototypeFrameRouting, type FrameTarget} from './prototypeFrameRouting'
import PrototypeHistory from './PrototypeHistory'
import './PrototypeEditor.css'
import { HtmlPreviewFrame } from '../HtmlPreviewFrame'
import { isWebRtcRemoteBrowser } from '../../webrtc/webrtcLocation'

export default function PrototypeEditor({projectId,path:entry,onClose}:{projectId:string;path:string;onClose:()=>void}) {
  const {t}=useI18n()
  const panelRef=useRef<HTMLDivElement>(null)
  const undoRef=useRef(()=>{})
  const routing=useRef(new PrototypeFrameRouting())
  const [previewEditing,setPreviewEditing]=useState(false)
  const [interactive,setInteractive]=useState(false)
  const [tool,setTool]=useState<'select'|'region'>('select')
  const pendingInteraction=useRef<{selector:string;event:string;route:number[]}|null>(null)
  const [previewDocument,setPreviewDocument]=useState<PrototypeDocument|null>(null)
  const compact=useCompactLayout()
  const [work,setWork]=useState<PrototypeState|null>(null),[path,setPath]=useState(''),[document,setDocument]=useState<PrototypeDocument|null>(null)
  const applyWork=(value:PrototypeState)=>setWork(previous=>({...value,path:value.path??previous?.path}))
  const [selection,setSelection]=useState<PrototypeSelection|null>(null),[hover,setHover]=useState<PrototypeSelection|null>(null)
  const [error,setError]=useState(''),[busy,setBusy]=useState(false),[mode,setMode]=useState(true)
  const [layout,setLayout]=useState({tree:false,showChat:true,showProps:true,left:320,right:260,maximized:false,history:false,mobileTab:'preview',dragging:false,viewport:'desktop',zoom:100,movingElement:false})
  const {tree,showChat,showProps,left,right,maximized,history,mobileTab,viewport,zoom}=layout
  const changeLayout=<K extends keyof typeof layout>(key:K,value:typeof layout[K])=>setLayout(previous=>({...previous,[key]:value}))
  const [comment,setComment]=useState(''),[commentTarget,setCommentTarget]=useState<PrototypeSelection|null>(null)
  const [outgoing,setOutgoing]=useState<{text:string;key:string;selection:PrototypeSelection}|null>(null),[confirm,setConfirm]=useState<'close'|'delete'|'discard'|null>(null)
  const documentRequest=useRef(0), mutationEpoch=useRef(0)
  const documentReads=useRef(new Map<string,Promise<PrototypeDocument>>())
  const frame=useRef<HTMLIFrameElement>(null),current=useRef({path,document,previewDocument,previewEditing,mode,work,busy,comment,interactive,tool,confirm})
  current.current={path,document,previewDocument,previewEditing,mode,work,busy,comment,interactive,tool,confirm}
  const api=prototypeApi(projectId,work?.id)
  const locked=busy||Boolean(work&&work.status!=='idle')
  const postFrame=(data:Record<string,unknown>,route=routing.current.activeRoute)=>frame.current?.contentWindow?.postMessage({source:'workstep-prototype-host',...data,route},'*')
  const sendMode=()=>{
    postFrame({type:'frame-state',snapshots:routing.current.saved},[])
    const modeMessage={type:'mode',tool:current.current.tool,regionLabel:t('prototype.region'),enabled:current.current.mode&&current.current.previewEditing,moveLabel:t('prototype.moveHandle'),eventLabels:{click:t('prototype.eventClick'),dblclick:t('prototype.eventDoubleClick'),mouseenter:t('prototype.eventEnter'),mouseleave:t('prototype.eventLeave'),focus:t('prototype.eventFocus'),comment:t('prototype.commentElement'),delete:t('prototype.delete')},danger:getComputedStyle(window.document.documentElement).getPropertyValue('--danger').trim(),accent:getComputedStyle(window.document.documentElement).getPropertyValue('--accent').trim()}
    postFrame({...modeMessage,tool:routing.current.activeRoute.length?'select':modeMessage.tool},[])
    if(modeMessage.tool==='region'&&routing.current.activeRoute.length)postFrame(modeMessage)
    const pending=pendingInteraction.current
    if(pending&&current.current.previewDocument?.interactive&&(!pending.route.length||routing.current.targets.get(pending.route.join('.'))?.document.interactive)){pendingInteraction.current=null;postFrame({type:'trigger-event',selector:pending.selector,event:pending.event},pending.route)}
  }
  const switchMode=(enabled:boolean,nextTool:'select'|'region'='select')=>{setTool(nextTool);setSelection(null);if(!enabled)setInteractive(true);setMode(enabled);setHover(null);setCommentTarget(null)}

  useEffect(()=>{let active=true;prototypeApi(projectId).open(entry).then(value=>{if(active){applyWork(value);setPath(value.path||'')}}).catch(e=>active&&setError(String(e)));return()=>{active=false}},[projectId,entry])
  const readDocument=(workspaceId:string,file:string,editing:boolean,interacting=current.current.interactive)=>{
    const key=`${projectId}:${workspaceId}:${file}:${editing}:${interacting}:${mutationEpoch.current}`
    const pending=documentReads.current.get(key)
    if(pending)return pending
    const request=prototypeApi(projectId,workspaceId).document(file,editing,interacting).finally(()=>documentReads.current.delete(key))
    documentReads.current.set(key,request)
    return request
  }
  const reload=async(changedPaths?:string[])=>{
    const state=current.current;if(!state.work||!state.path)return
    const rootPath=state.previewDocument?.html_preview.entry||state.path
    const changes=changedPaths?.length?changedPaths:[state.path]
    if(routing.current.activeRoute.length&&!changes.includes(rootPath)&&!isWebRtcRemoteBrowser()){
      setSelection(null);setHover(null);setCommentTarget(null)
      for(const target of routing.current.targets.values())if(changes.includes(target.path))postFrame({type:'refresh-frame',path:target.path},target.route)
      return
    }
    const requestId=++documentRequest.current
    const result=await readDocument(state.work.id,rootPath,true)
    if(requestId===documentRequest.current&&current.current.path===state.path&&current.current.interactive===state.interactive){setDocument(state.path===rootPath?result:null);setPreviewDocument(result);setPreviewEditing(true);setSelection(null);setHover(null);setCommentTarget(null)}
  }
  useEffect(()=>{
    if(routing.current.passivePath===path){routing.current.passivePath='';return}
    let active=true;const requestId=++documentRequest.current;setDocument(null);setSelection(null);setHover(null);setCommentTarget(null)
    const previewPath=routing.current.activeRoute.length?current.current.previewDocument?.html_preview.entry||path:path
    if(work&&previewPath)readDocument(work.id,previewPath,true).then(value=>{
      if(active&&requestId===documentRequest.current){setPreviewDocument(value);setPreviewEditing(true);if(previewPath===path)setDocument(value)}
    }).catch(e=>active&&setError(String(e)))
    return()=>{active=false}
  },[projectId,work?.id,path,interactive])
  useEffect(()=>{sendMode()},[mode,tool])
  useEffect(()=>{
    if(!work)return
    let stopped=false,timer:ReturnType<typeof setTimeout>
    const poll=async()=>{const epoch=mutationEpoch.current;try{if(current.current.busy)return;const value=await api.state();if(stopped||current.current.busy||epoch!==mutationEpoch.current)return
      const previous=current.current.work
      applyWork(value)
      if(previous&&(previous.status!==value.status||previous.history.at(-1)?.id!==value.history.at(-1)?.id))await reload()
    }catch(e){if(!stopped)setError(String(e))}finally{if(!stopped)timer=setTimeout(poll,1800)}}
    timer=setTimeout(poll,1800);return()=>{stopped=true;clearTimeout(timer)}
  },[projectId,work?.id])
  const resetPreview=(node:string)=>postFrame({type:'preview-reset',node_id:node,version:current.current.document?.version})
  const previewEdit=(node:string,operation:string,values:Record<string,string>,version:string)=>{
    const state=current.current
    if(state.document?.inspection_only||state.previewDocument?.inspection_only||state.busy||!state.mode||!state.previewEditing||state.document?.version!==version||!state.document.nodes[node]?.editable)return
    if(operation==='text'&&!state.document.nodes[node].text_editable)return
    postFrame({type:'preview-draft',node_id:node,operation,values,version})
  }
  const edit=async(node:string,operation:string,values:Record<string,string>,version:string)=>{
    const state=current.current;if(state.document?.inspection_only||state.previewDocument?.inspection_only||!state.work||!state.mode||!state.previewEditing||state.busy||state.work.status!=='idle')return
    mutationEpoch.current++;current.current.busy=true;setBusy(true);setError('')
    try{const value=await prototypeApi(projectId,state.work.id).edit(state.path,node,operation,values,version);applyWork(value);await reload()}
    catch(e){resetPreview(node);setError(String(e))}finally{current.current.busy=false;setBusy(false)}
  }
  useEffect(()=>{
    const listener=(event:MessageEvent)=>{
      if(event.source!==frame.current?.contentWindow)return
      let data=event.data
      const state=current.current,root=state.previewDocument
      if(!root||state.confirm==='delete')return
      const activate=(target:FrameTarget)=>{
        if(!routing.current.isActive(target.route))postFrame({type:'clear-selection'})
        routing.current.passivePath=current.current.path!==target.path?target.path:''
        routing.current.select(target)
        current.current={...current.current,path:target.path,document:target.document}
        setPath(target.path);setDocument(target.document)
      }
      let target:FrameTarget={path:root.html_preview.entry,document:root,route:[],frames:[]}
      if(data?.source==='workstep-prototype-frames'){
        if(root.inspection_only)return
        if(data.token!==root.html_preview.token)return
        if(data.kind==='hello'){sendMode();return}
        if(data.kind==='loaded'){
          const previous=Array.isArray(data.route)?routing.current.targets.get(data.route.join('.')):undefined
          if(previous&&previous.path!==data.path&&(state.busy||state.work?.status!=='idle'||state.comment.trim())){
            setError(t('prototype.navigationBlocked'));postFrame({type:'refresh-frame',path:previous.path},previous.route);return
          }
          const result=routing.current.accept(data,root,new Set(state.work?.documents.map(doc=>doc.path)),state.mode)
          if(result==='restore'){sendMode();return}
          const loaded=routing.current.targets.get((data.route||[]).join('.'))
          if(result==='loaded'&&loaded&&(!state.mode||routing.current.isActive(loaded.route))&&!state.busy&&!state.comment.trim())activate(loaded)
          sendMode();return
        }
        if(data.kind!=='event'||!state.mode)return
        const resolved=routing.current.resolve(data,root)
        if(!resolved)return
        target=resolved;data=data.message
      }
      if(data?.source==='workstep-prototype-navigation'){
        if(data.token!==root.html_preview.token||typeof data.path!=='string'||!state.work?.documents.some(doc=>doc.path===data.path)||data.path===root.html_preview.entry)return
        if(state.busy||state.work.status!=='idle'||state.comment.trim()){
          setError(t('prototype.navigationBlocked'));if(frame.current)frame.current.setAttribute('src',frame.current.src);return
        }
        pendingInteraction.current=null;routing.current.reset();documentRequest.current++;current.current={...state,path:data.path,document:null}
        setDocument(null);setSelection(null);setHover(null);setCommentTarget(null);setOutgoing(null);setPath(data.path);changeLayout('tree',false)
        return
      }
      if(data?.source!=='workstep-prototype'||data.token!==root.html_preview.token)return
      if(data?.type==='ready'){sendMode();return}
      if(!state.mode||!state.previewEditing||!data||data.version!==target.document.version)return
      const changing=target.path!==state.path||!routing.current.isActive(target.route)
      if(changing&&(data.type==='hover'||state.busy||state.comment.trim()))return
      if(changing&&['select','delete-request'].includes(data.type))activate(target)
      if(data.type==='edit'&&changing)return
      if(data.type==='interaction-request'&&!root.interactive&&!root.inspection_only&&typeof data.selector==='string'&&data.selector.length<=2000&&['click','dblclick','mouseenter','mouseleave','focus'].includes(data.event)){
        pendingInteraction.current={selector:data.selector,event:data.event,route:target.route}
        setHover(null);setCommentTarget(null);setInteractive(true);return
      }
      if((root.interactive||target.document.interactive)&&['edit','undo-request'].includes(data.type))return
      const activeDocument=target.document
      const inspectionOnly=root.inspection_only||activeDocument.inspection_only
      if(inspectionOnly&&['edit','delete-request','undo-request'].includes(data.type))return
      if(inspectionOnly&&data.selection)data={...data,selection:{...data.selection,node_id:null}}
      if(data.type==='drag-state'){changeLayout('movingElement',Boolean(data.active));return}
      if(data.type==='undo-request'){undoRef.current();return}
      if((data.type==='select'||data.type==='hover'||data.type==='selection-position'||data.type==='delete-request')&&data.selection&&typeof data.selection.tag==='string'&&typeof data.selection.text==='string'){
        const region=data.selection.kind==='region'
        const elements=region&&Array.isArray(data.selection.elements)?data.selection.elements.slice(0,20).filter((item:unknown)=>item&&typeof item==='object').map((item:{node_id?:string;selector?:string;text?:string})=>{
          const id=!inspectionOnly&&item.node_id&&activeDocument.nodes[item.node_id]?item.node_id:null
          return {node_id:id,selector:String(item.selector||'').slice(0,500),text:String(item.text||'').slice(0,120),source_location:id?{line:activeDocument.nodes[id].line}:undefined}
        }):undefined
        const chosen={...data.selection,...(region?{node_id:null,elements}:{}),version:data.version,frame_path:target.frames,source_location:!region&&data.selection.node_id?activeDocument.nodes[data.selection.node_id]:undefined} as PrototypeSelection
        if(data.type==='hover'){setHover(chosen);return}
        if(data.type==='selection-position'){if(changing)return;setSelection(chosen);setCommentTarget(previous=>previous?.node_id===chosen.node_id?chosen:previous);return}
        setSelection(chosen)
        if(!state.comment.trim()){setCommentTarget(data.contextMenu?null:chosen);setHover(null)}
        if(data.type==='delete-request'&&chosen.node_id&&activeDocument.nodes[chosen.node_id]?.editable){current.current.confirm='delete';setConfirm('delete')}
      }
      if(data.type==='clear'&&!changing){setSelection(null);setCommentTarget(null);setHover(null)}
      if(data.type==='edit'&&typeof data.node_id==='string'&&['text','style'].includes(data.operation)&&data.values&&activeDocument.nodes[data.node_id]?.editable){
        void edit(data.node_id,data.operation,data.values,data.version)
      }
    }
    window.addEventListener('message',listener);return()=>window.removeEventListener('message',listener)
  },[projectId])
  const action=async(name:string)=>{
    const state=current.current
    if(!state.work||state.busy||state.work.status==='running')return
    mutationEpoch.current++;current.current.busy=true;setBusy(true);setError('')
    try{const result=await prototypeApi(projectId,state.work.id).action(name);applyWork(result);await reload(name==='undo'?Object.keys(result.history.at(-1)?.changes||{}):undefined)}catch(e){setError(String(e))}finally{current.current.busy=false;setBusy(false)}
  }
  const canUndo=!locked&&Boolean(work?.history.some(item=>!item.undone&&!item.undo_id))
  undoRef.current=()=>{if(canUndo&&!history&&!confirm&&!layout.movingElement)void action('undo')}
  const undoKey=(event:KeyboardEvent)=>{
    const target=event.target as HTMLElement
    if(event.defaultPrevented||event.nativeEvent.isComposing||event.repeat||event.shiftKey||event.altKey||!(event.ctrlKey||event.metaKey)||event.key.toLowerCase()!=='z'||target.closest('input,textarea,select,[contenteditable]:not([contenteditable="false"])'))return
    event.preventDefault();event.stopPropagation();undoRef.current()
  }
  useEffect(()=>{
    if(!layout.dragging)return
    const stop=()=>changeLayout('dragging',false)
    window.addEventListener('pointerup',stop);window.addEventListener('pointercancel',stop)
    return()=>{window.removeEventListener('pointerup',stop);window.removeEventListener('pointercancel',stop)}
  },[layout.dragging])
  const resize=(side:'left'|'right',event:PointerEvent<HTMLDivElement>)=>{
    event.preventDefault();event.stopPropagation()
    const start=event.clientX,initial=side==='left'?left:right,target=event.currentTarget
    target.setPointerCapture(event.pointerId)
    const move=(e:globalThis.PointerEvent)=>{const next=Math.max(side==='left'?260:220,Math.min(520,initial+(e.clientX-start)*(side==='left'?1:-1)));side==='left'?changeLayout('left',next):changeLayout('right',next)}
    const stop=()=>{target.removeEventListener('pointermove',move);target.removeEventListener('pointerup',stop);target.removeEventListener('pointercancel',stop)}
    target.addEventListener('pointermove',move);target.addEventListener('pointerup',stop);target.addEventListener('pointercancel',stop)
  }
  const target=commentTarget||hover
  const previewScale=zoom/100
  const frameBounds=frame.current?.getBoundingClientRect()
  const frameWrap=frame.current?.closest('.prototype-frame-wrap')
  const wrapBounds=frameWrap?.getBoundingClientRect()
  const commentLeft=(frameBounds?.left||0)-(wrapBounds?.left||0)+(frameWrap?.scrollLeft||0)+(target?.rect.x||0)*previewScale
  const commentTop=(frameBounds?.top||0)-(wrapBounds?.top||0)+(frameWrap?.scrollTop||0)+((target?.rect.y||0)+(target?.rect.height||0))*previewScale
  const close=()=>comment.trim()?setConfirm('close'):onClose()
  useOverlay(true,close,panelRef,compact)
  return createPortal(<div className="prototype-backdrop">
    <ResizablePanel ref={panelRef} role="dialog" aria-modal="true" aria-label={t('prototype.title')} tabIndex={-1} className={`prototype-editor${maximized?' prototype-editor--maximized':''}${layout.dragging?' prototype-editor--dragging':''}`} onPointerDownCapture={event=>{if((event.target as HTMLElement).closest('.prototype-divider,.resizable-panel-handle'))changeLayout('dragging',true)}} onKeyDown={undoKey} minWidth={760} minHeight={480} onClick={event=>event.stopPropagation()}>
      <header className="prototype-header">
        <Icon name="file" size={20}/><strong>{t('prototype.title')}</strong>
        <Button className="prototype-file" title={path||entry} aria-expanded={tree} onClick={()=>changeLayout('tree',!tree)}><span>{path.split('/').at(-1)||entry}</span><Icon name="chevron-down" size={12}/></Button>
        <span className={busy||work?.status==='running'?'prototype-status prototype-status--busy':'prototype-status'}>{busy?t('prototype.saving'):work?.status==='idle'?t('prototype.saved'):work?t(`prototype.${work.status}` as 'prototype.running'):''}</span>
        <div className="prototype-window-actions">
          <Button className="prototype-header-action" aria-pressed={history} onClick={()=>changeLayout('history',!history)}><Icon name="clock"/>{t('prototype.history')}</Button>
          <span className="prototype-toolbar-rule"/>
          <Button variant="icon" className="prototype-icon-button" title={t('prototype.chat')} aria-label={t('prototype.chat')} aria-pressed={showChat} onClick={()=>changeLayout('showChat',!showChat)}><Icon name="panel-left-open"/></Button>
          <Button variant="icon" className="prototype-icon-button" title={t('prototype.properties')} aria-label={t('prototype.properties')} aria-pressed={showProps} onClick={()=>changeLayout('showProps',!showProps)}><Icon name="sliders-horizontal"/></Button>
          <Button variant="icon" className="prototype-icon-button" title={t('prototype.maximize')} aria-label={t('prototype.maximize')} onClick={()=>changeLayout('maximized',!maximized)}><Icon name={maximized?'minimize-2':'maximize-2'}/></Button>
          <Button variant="icon" className="prototype-icon-button prototype-close" title={t('common.close')} aria-label={t('common.close')} onClick={close}><Icon name="x" size={19}/></Button>
        </div>
      </header>
      {previewDocument?.inspection_only&&<div className="prototype-recovery" role="status">{t('prototype.runtimeInspection')}</div>}
      {error&&<div role="alert" className="prototype-error">{localizeErrorDisplay(error)}</div>}
      {work?.pending&&work.status!=='running'&&<div className="prototype-recovery"><span>{work.error||t('prototype.recovery')}</span><Button disabled={busy} onClick={()=>void action('publish')}>{t('prototype.publish')}</Button><Button disabled={busy} onClick={()=>setConfirm('discard')}>{t('prototype.discard')}</Button></div>}
      {history&&work&&<PrototypeHistory projectId={projectId} work={work} onClose={()=>changeLayout('history',false)} onClean={()=>void action('clean_history')}/>}
      <nav className="prototype-mobile-tabs">{['chat','preview','properties'].map(tab=><Button key={tab} onClick={()=>changeLayout('mobileTab',tab)}>{t(`prototype.${tab}` as 'prototype.chat')}</Button>)}</nav>
      <div className="prototype-columns" data-mobile-tab={mobileTab} style={{'--prototype-chat-width':`${left}px`,'--prototype-properties-width':`${right}px`} as CSSProperties}>
        {showChat&&<section className="prototype-chat">{work&&path&&<PrototypeChat key={`${work.id}:${path}`} projectId={projectId} workspaceId={work.id} path={path} selection={selection} comment={outgoing} onTurnFinished={()=>void reload().catch(e=>setError(String(e)))} onCommentFailed={()=>setOutgoing(null)} onCommentSent={()=>{setOutgoing(null);setComment('');setCommentTarget(null)}} disabled={locked}/>}</section>}
        {showChat&&<div role="separator" aria-label={t('prototype.resizeChat')} aria-orientation="vertical" className="prototype-divider" onPointerDown={e=>resize('left',e)}/>}
        <section className="prototype-preview">
          <div className="prototype-toolbar">
            <Button className="prototype-header-action" aria-label={t('prototype.files')} title={t('prototype.files')} aria-expanded={tree} disabled={!work} onClick={()=>changeLayout('tree',!tree)}><Icon name={tree?'folder-open':'folder'}/>{t('prototype.files')}</Button>
            <div role="group" aria-label={t('prototype.modeHint')} className="prototype-segmented prototype-mode-switch">
              <Button disabled={Boolean(comment.trim())} aria-pressed={!mode} onClick={()=>switchMode(false)}><Icon name="panel-top" size={15}/>{t('prototype.browse')}</Button>
              <Button disabled={Boolean(comment.trim())} aria-pressed={mode&&tool==='select'} onClick={()=>switchMode(true)}><Icon name="mouse-pointer" size={15}/>{t('prototype.select')}</Button>
              <Button disabled={Boolean(comment.trim())} aria-pressed={mode&&tool==='region'} onClick={()=>switchMode(true,'region')}><Icon name="scan" size={15}/>{t('prototype.region')}</Button>
            </div>
            <span className="prototype-toolbar-rule"/>
            <Button className="prototype-header-action" aria-label={t('prototype.undo')} title={`${t('prototype.undo')} (Ctrl+Z / ⌘Z)`} aria-keyshortcuts="Control+z Meta+z" disabled={!canUndo} onClick={()=>undoRef.current()}><Icon name="undo-2"/>{t('prototype.undo')}</Button>
            <div role="group" aria-label={t('prototype.viewport')} className="prototype-segmented prototype-viewport-switch">
              <Button title={t('prototype.desktop')} aria-label={t('prototype.desktop')} aria-pressed={viewport==='desktop'} onClick={()=>changeLayout('viewport','desktop')}><Icon name="monitor" size={18}/></Button>
              <Button title={t('prototype.mobile')} aria-label={t('prototype.mobile')} aria-pressed={viewport==='mobile'} onClick={()=>changeLayout('viewport','mobile')}><Icon name="smartphone" size={18}/></Button>
            </div>
            <div className="prototype-toolbar-end">
              <select aria-label={t('prototype.zoom')} className="prototype-zoom" value={zoom} onChange={event=>changeLayout('zoom',Number(event.target.value))}>{[50,75,100,125,150].map(value=><option key={value} value={value}>{value}%</option>)}</select>
              <Button variant="icon" className="prototype-icon-button prototype-refresh" title={t('prototype.refresh')} aria-label={t('prototype.refresh')} onClick={()=>void reload()}><Icon name="refresh" size={17}/></Button>
            </div>
          </div>
          {tree&&work&&<div className="prototype-files-anchor"><PrototypeFiles projectId={projectId} work={work} originalEntry={entry} path={path} disabled={Boolean(comment.trim())} onSelect={file=>{if(file===path)return;pendingInteraction.current=null;routing.current.reset();setPath(file);setOutgoing(null)}} onClose={()=>changeLayout('tree',false)}/></div>}
          <div className="prototype-frame-wrap" style={{'--prototype-preview-scale':previewScale} as CSSProperties}><div className={`prototype-canvas${viewport==='mobile'?' prototype-canvas--mobile':''}`}>{previewDocument&&<HtmlPreviewFrame ref={frame} title={previewDocument.html_preview.entry} src={fsApi.htmlPreviewUrl(previewDocument.html_preview,projectId)} sandbox={HTML_PREVIEW_SANDBOX} referrerPolicy="no-referrer" onLoad={sendMode}/>}</div>
            {mode&&target&&!layout.movingElement&&<div className="prototype-comment" style={{top:Math.max(8,Math.min(commentTop+8,(wrapBounds?.height||600)-150)),left:Math.max(8,Math.min(commentLeft,(wrapBounds?.width||600)-280))}} onPointerEnter={()=>{if(!commentTarget)setCommentTarget(target)}}>
              <span>{target.kind==='region'?t('prototype.region'):target.tag} {target.text.slice(0,24)}</span><textarea aria-label={t('prototype.comment')} placeholder={t('prototype.comment')} value={comment} onFocus={()=>setCommentTarget(target)} onChange={e=>{setCommentTarget(target);setSelection(target);setComment(e.target.value)}}/>
              <Button disabled={!comment.trim()||locked||Boolean(outgoing)} onClick={()=>{setSelection(target);setOutgoing({text:comment,key:randomUuid(),selection:target});changeLayout('showChat',true)}}>{t('prototype.sendComment')}</Button><Button variant="ghost" onClick={()=>{setComment('');setCommentTarget(null);setHover(null)}}>{t('common.close')}</Button>
            </div>}
          </div>
        </section>
        {showProps&&<div role="separator" aria-label={t('prototype.resizeProperties')} aria-orientation="vertical" className="prototype-divider" onPointerDown={e=>resize('right',e)}/>}
        {showProps&&<PrototypeInspector selection={selection} document={document} disabled={locked} onEdit={edit} onPreview={previewEdit} onResetPreview={resetPreview}
          onParent={()=>postFrame({type:'parent'})}/>}
      </div>
    </ResizablePanel>
    <ConfirmDialog open={confirm!==null} title={t(confirm==='delete'?'prototype.delete':confirm==='discard'?'prototype.discard':'prototype.closeDraft')} danger={confirm==='delete'} onCancel={()=>setConfirm(null)} onConfirm={()=>{const choice=confirm;setConfirm(null);if(choice==='close')onClose();else if(choice==='discard')void action('discard');else if(selection?.node_id)void edit(selection.node_id,'delete',{},selection.version)}}/>
  </div>,window.document.body)
}
