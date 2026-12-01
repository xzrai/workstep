/* Preview-only bridge. No credentials, filesystem tools, or network adapter. */
(() => {
  const version = __WS_VERSION__;
  const token = document.currentScript?.nonce || null;
  const inspectionOnly = typeof __WS_INSPECTION_ONLY__ !== 'undefined' && __WS_INSPECTION_ONLY__;
  const interactive = typeof __WS_INTERACTIVE__ !== 'undefined' && __WS_INTERACTIVE__;
  const identities = new WeakMap();
  const nodes = new Map(), drafts = new Map();
  document.querySelectorAll('[data-ws-node]').forEach(element => {
    if(inspectionOnly)return;
    identities.set(element, element.getAttribute('data-ws-node'));
    nodes.set(element.getAttribute('data-ws-node'), element);
  });
  let regionMode = false, regionDrawing = null, regionSelection = null;
  let mode = false, selected = null, hovered = null, editing = null, dragging = null;
  let suppressClick = false, triggering = false, menuTarget = null;
  let eventLabels = {click:'Click',dblclick:'Double click',mouseenter:'Mouse enter',mouseleave:'Mouse leave',focus:'Focus',comment:'Comment',delete:'Delete element'};
  let overlayDialog = null;
  const host = document.createElement('div');
  host.setAttribute('data-ws-editor-overlay', '');
  const shadow = host.attachShadow({mode: 'closed'});
  shadow.innerHTML = `<style>
    :host{all:initial!important;position:fixed!important;inset:0!important;pointer-events:none!important;z-index:2147483647!important}
    :host::backdrop{background:transparent!important;pointer-events:none!important}
    .region-capture{outline:none;position:fixed;inset:0;pointer-events:auto;cursor:crosshair;touch-action:none}
    .region-box{position:fixed;display:none;border:1px dashed var(--ws-accent, Highlight);background:color-mix(in srgb,var(--ws-accent, Highlight) 8%,transparent);pointer-events:none;box-sizing:border-box}
    .region-box span{position:absolute;bottom:100%;left:0;background:Canvas;color:CanvasText;white-space:nowrap;padding:3px 6px;font:12px system-ui}
    .events{position:fixed;display:none;min-width:160px;padding:4px;background:Canvas;color:CanvasText;border:1px solid #d2d2d7;border-radius:8px;box-shadow:0 8px 24px #0002;pointer-events:auto;font:13px system-ui}
    .events button{all:unset;box-sizing:border-box;display:block;width:100%;padding:8px 12px;border-radius:4px;cursor:pointer}
    .events button:not(:disabled):hover,.events button:focus-visible{background:Highlight;color:HighlightText;outline:none}
    .events button[data-action=delete]{color:var(--ws-danger,#dc2626);border-top:1px solid #d2d2d7;margin-top:4px;border-radius:0}
    .events button:disabled{opacity:.45;cursor:default}
    .box{position:fixed;border:1px solid var(--ws-accent, Highlight);box-sizing:border-box;display:none;pointer-events:none}
    .hover{border-style:dashed;background:transparent}
    .label{position:absolute;bottom:100%;right:28px;background:Canvas;color:CanvasText;font:12px sans-serif;padding:3px 6px;white-space:nowrap;pointer-events:none}
    .move-handle{all:unset;box-sizing:border-box;position:absolute;right:0;top:-28px;width:24px;height:24px;display:grid;place-items:center;background:Canvas;color:CanvasText;border:1px solid #b8b8be;border-radius:4px;pointer-events:auto;cursor:grab;touch-action:none}
    .move-handle[hidden]{display:none}
    .move-handle:active{cursor:grabbing}.move-handle:focus-visible{outline:2px solid CanvasText;outline-offset:2px}
    .snap-line{position:fixed;display:none;background:var(--ws-accent, Highlight);pointer-events:none}
    .snap-x{width:1px}.snap-y{height:1px}
    .handle{position:absolute;width:8px;height:8px;background:Canvas;border:1px solid var(--ws-accent, Highlight);pointer-events:auto}
    [data-corner="nw"]{left:-5px;top:-5px;cursor:nwse-resize}
    [data-corner="ne"]{right:-5px;top:-5px;cursor:nesw-resize}
    [data-corner="sw"]{left:-5px;bottom:-5px;cursor:nesw-resize}
    [data-corner="w"]{left:-5px;top:50%;transform:translateY(-50%);cursor:ew-resize}
    [data-corner="n"]{top:-5px;left:50%;transform:translateX(-50%);cursor:ns-resize}
    [data-corner="se"]{right:-5px;bottom:-5px;cursor:nwse-resize}
    [data-corner="e"]{right:-5px;top:50%;transform:translateY(-50%);cursor:ew-resize}
    [data-corner="s"]{bottom:-5px;left:50%;transform:translateX(-50%);cursor:ns-resize}
  </style><div class="snap-line snap-x"></div><div class="snap-line snap-y"></div><div class="box hover"></div><div class="box selected"><button type="button" class="move-handle" aria-label="Move" title="Move"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="m5 9-3 3 3 3m4-10 3-3 3 3m0 14-3 3-3-3m10-10 3 3-3 3M2 12h20M12 2v20"/></svg></button><span class="label"></span>${["n","ne","e","se","s","sw","w","nw"].map(corner=>`<i class="handle" data-corner="${corner}"></i>`).join("")}</div>`;
  const menu = document.createElement('div');
  menu.className='events';menu.setAttribute('role','menu');shadow.append(menu);
  const regionCapture=document.createElement('div'),regionBox=document.createElement('div');
  regionCapture.className='region-capture';regionCapture.hidden=true;regionCapture.tabIndex=-1;
  regionBox.className='region-box';regionBox.append(document.createElement('span'));
  shadow.append(regionCapture,regionBox);
  document.documentElement.append(host);
  let regionLabel='Region';
  const regionDescription=()=>regionSelection?{...regionSelection,rect:{x:regionSelection.region.x-scrollX,y:regionSelection.region.y-scrollY,width:regionSelection.region.width,height:regionSelection.region.height}}:null;
  const drawRegion=()=>{
    const bounds=regionDrawing?.bounds||regionSelection?.region;
    if(!mode||!regionMode||!bounds){regionBox.style.display='none';return}
    Object.assign(regionBox.style,{display:'block',left:(bounds.x-scrollX)+'px',top:(bounds.y-scrollY)+'px',width:bounds.width+'px',height:bounds.height+'px'});
    regionBox.querySelector('span').textContent=regionLabel;
  };
  const hoverBox = shadow.querySelector('.hover'), selectionBox = shadow.querySelector('.selected');
  const send = (type, data = {}) => parent.postMessage({source:'workstep-prototype', type, version, token, ...data}, '*');
  const selectorFor = element => {
    const parts=[];
    for(let node=element;node&&node!==document.documentElement;node=node.parentElement){
      if(node.id){const id='#'+CSS.escape(node.id);if(document.querySelectorAll(id).length===1){parts.unshift(id);break}}
      const siblings=node.parentElement?Array.from(node.parentElement.children).filter(item=>item!==host&&item.tagName===node.tagName):[node];
      parts.unshift(node.tagName.toLowerCase()+Array.from(node.classList).slice(0,4).map(name=>'.'+CSS.escape(name)).join('')+(siblings.length>1?':nth-of-type('+(siblings.indexOf(node)+1)+')':''));
    }
    return parts.join(' > ');
  };
  const describe = element => {
    const rect = element.getBoundingClientRect(), style = getComputedStyle(element);
    const properties = ['color','background-color','font-size','font-weight','border-radius','width','height','padding','margin','translate'];
    return {selector:selectorFor(element),node_id: identities.get(element) || null, tag:element.tagName.toLowerCase(),
      text:element.textContent.slice(0, 1000), id:element.id, classes: String(element.className).slice(0,500),
      rect:{x:rect.x,y:rect.y,width:rect.width,height:rect.height},
      styles:Object.fromEntries(properties.map(key=>[key,style.getPropertyValue(key)])),
      ancestors: Array.from((function*(){let p=element.parentElement;while(p&&p!==document.documentElement){yield {node_id:identities.get(p)||null,tag:p.tagName.toLowerCase()};p=p.parentElement}})()).slice(0,8)};
  };
  const draw = (box, element) => {
    if (!mode || !element?.isConnected) {box.style.display='none';return}
    const rect=element.getBoundingClientRect();
    Object.assign(box.style,{display:'block',left:rect.left+'px',top:rect.top+'px',width:rect.width+'px',height:rect.height+'px'});
  };
  const refresh = () => {
    drawRegion();
    draw(hoverBox, hovered === selected ? null : hovered);draw(selectionBox,selected);
    if(selected){const r=selected.getBoundingClientRect();const handle=shadow.querySelector('.move-handle');handle.style.top=Math.max(-28,-r.top)+'px';handle.style.right=Math.max(0,r.right-innerWidth)+'px';shadow.querySelector('.label').textContent=`${selected.tagName.toLowerCase()} ${Math.round(r.width)} × ${Math.round(r.height)}`}
  };
  const resetDraft = nodeId => {
    const draft=drafts.get(nodeId), element=nodes.get(nodeId);
    if(!draft||!element)return;
    if(draft.style===null)element.removeAttribute('style');else element.setAttribute('style',draft.style);
    if(draft.textChanged)element.textContent=draft.text;
    drafts.delete(nodeId);refresh();
  };
  const previewDraft = data => {
    const element=nodes.get(data.node_id);
    if(!mode||editing||dragging||data.version!==version||!element?.isConnected||['HTML','BODY','HEAD','SCRIPT','STYLE'].includes(element.tagName))return;
    const values=data.values;
    if(!values||typeof values!=='object')return;
    if(data.operation==='style'){
      const allowed=['color','background-color','font-size','font-weight','border-radius','width','height','padding','margin','translate'];
      const entries=Object.entries(values);
      if(!entries.length||!entries.every(([key,value])=>allowed.includes(key)&&typeof value==='string'&&value.length<=100&&!/[;{}<>\\]|url\s*\(|expression\s*\(|!important/i.test(value)&&CSS.supports(key,value)))return;
    }else if(data.operation==='text'){
      if(typeof values.text!=='string'||[...element.childNodes].some(child=>child.nodeType!==Node.TEXT_NODE)||['AREA','BASE','BR','COL','EMBED','HR','IMG','INPUT','LINK','META','PARAM','SOURCE','TRACK','WBR'].includes(element.tagName))return;
    }else return;
    if(!drafts.has(data.node_id))drafts.set(data.node_id,{style:element.getAttribute('style'),text:element.textContent,textChanged:false});
    if(data.operation==='text'){element.textContent=values.text;drafts.get(data.node_id).textChanged=true}
    else Object.entries(values).forEach(([key,value])=>element.style.setProperty(key,value));
    refresh();
  };
  const choose = (element, comment=false) => {
    if (!element || element===host) return;
    selected=element;refresh();send('select',{selection:describe(element),comment});
    const css=getComputedStyle(element);
    const resizable=!interactive&&identities.has(element)&&!['HTML','BODY','HEAD','SCRIPT','STYLE'].includes(element.tagName)&&css.display!=='inline'&&css.transform==='none';
    shadow.querySelectorAll('.handle').forEach(handle=>handle.hidden=!resizable);
    shadow.querySelector('.move-handle').hidden=interactive||!identities.has(element)||['HTML','BODY','HEAD','SCRIPT','STYLE'].includes(element.tagName)||css.display==='inline';
  };
  const snapAxis = (start,size,delta,edges,enabled) => {
    let distance=3,guide=null,adjustment=0;
    if(enabled)for(const edge of edges)for(const offset of [0,size]){
      const difference=edge-(start+delta+offset);
      if(Math.abs(difference)<distance){distance=Math.abs(difference);guide=edge;adjustment=difference}
    }
    return {delta:delta+adjustment,guide};
  };
  const startMove = event => {
    const element=selected;
    if(interactive||!mode||editing||dragging||event.button!==0||!element||!identities.has(element)||['HTML','BODY','HEAD','SCRIPT','STYLE'].includes(element.tagName))return;
    const css=getComputedStyle(element);
    if(css.display==='inline'||!CSS.supports('translate','1px 1px'))return;
    // Pointer deltas are viewport pixels; do not corrupt layouts with scaled/rotated axes.
    for(let ancestor=element.parentElement;ancestor;ancestor=ancestor.parentElement){
      const style=getComputedStyle(ancestor);
      if(style.transform!=='none'||(style.rotate&&style.rotate!=='none')||(style.scale&&style.scale!=='none')||(style.zoom&&!['normal','1','100%'].includes(style.zoom)))return;
    }
    resetDraft(identities.get(element));
    const rect=element.getBoundingClientRect(),parent=element.parentElement;
    if(!parent)return;
    const bounds=parent.getBoundingClientRect(),parentCss=getComputedStyle(parent);
    const edgesX=[bounds.left+parseFloat(parentCss.borderLeftWidth)+parseFloat(parentCss.paddingLeft),bounds.right-parseFloat(parentCss.borderRightWidth)-parseFloat(parentCss.paddingRight)];
    const edgesY=[bounds.top+parseFloat(parentCss.borderTopWidth)+parseFloat(parentCss.paddingTop),bounds.bottom-parseFloat(parentCss.borderBottomWidth)-parseFloat(parentCss.paddingBottom)];
    for(const sibling of parent.children){
      if(sibling===element||sibling===host||!identities.has(sibling))continue;
      const box=sibling.getBoundingClientRect();
      if(box.width&&box.height){edgesX.push(box.left,box.right);edgesY.push(box.top,box.bottom)}
    }
    const translate=css.translate==='none'?['0px','0px']:css.translate.split(/\s+/);
    if(translate.length>2)return;
    const pixels=(value,size)=>value?.endsWith('%')?parseFloat(value)*size/100:parseFloat(value||'0');
    const baseX=pixels(translate[0],element.offsetWidth||rect.width),baseY=pixels(translate[1],element.offsetHeight||rect.height);
    if(!Number.isFinite(baseX)||!Number.isFinite(baseY))return;
    const original=element.getAttribute('style'),startX=event.clientX,startY=event.clientY;
    const lineX=shadow.querySelector('.snap-x'),lineY=shadow.querySelector('.snap-y');
    let moved=false,done=false,values={};
    const restore=()=>{if(original===null)element.removeAttribute('style');else element.setAttribute('style',original)};
    const end=event=>{
      if(done)return;done=true;
      element.removeEventListener('pointermove',move);element.removeEventListener('pointerup',end);element.removeEventListener('pointercancel',cancel);element.removeEventListener('lostpointercapture',cancel);
      dragging=null;lineX.style.display='none';lineY.style.display='none';restore();
      if(element.hasPointerCapture(event.pointerId))element.releasePointerCapture(event.pointerId);
      if(moved){
        if(event.type==='pointerup'){suppressClick=true;setTimeout(()=>{suppressClick=false},0)}
        send('drag-state',{active:false});
        if(event.type==='pointerup'){
          previewDraft({node_id:identities.get(element),version,operation:'style',values});
          send('select',{selection:describe(element)});
          send('edit',{node_id:identities.get(element),operation:'style',values});
        }
      }
      refresh();
    };
    const cancel=()=>end({type:'pointercancel',pointerId:event.pointerId});
    const move=pointer=>{
      const dx=pointer.clientX-startX,dy=pointer.clientY-startY;
      if(!moved&&Math.hypot(dx,dy)<4)return;
      if(!moved){moved=true;send('drag-state',{active:true})}
      pointer.preventDefault();window.getSelection()?.removeAllRanges();
      const x=snapAxis(rect.left,rect.width,dx,edgesX,!pointer.altKey),y=snapAxis(rect.top,rect.height,dy,edgesY,!pointer.altKey);
      values={translate:`${Math.round((baseX+x.delta)*100)/100}px ${Math.round((baseY+y.delta)*100)/100}px`};
      element.style.transition='none';element.style.translate=values.translate;
      Object.assign(lineX.style,{display:x.guide===null?'none':'block',left:x.guide+'px',top:bounds.top+'px',height:bounds.height+'px'});
      Object.assign(lineY.style,{display:y.guide===null?'none':'block',top:y.guide+'px',left:bounds.left+'px',width:bounds.width+'px'});
      refresh();
    };
    dragging={cancel:()=>{
      if(moved){
        suppressClick=true;
        document.addEventListener('pointerup',()=>setTimeout(()=>{suppressClick=false},0),{once:true,capture:true});
      }
      cancel();
    }};
    element.setPointerCapture(event.pointerId);
    element.addEventListener('pointermove',move);element.addEventListener('pointerup',end);element.addEventListener('pointercancel',cancel);element.addEventListener('lostpointercapture',cancel);
  };
  regionCapture.addEventListener('pointerdown',event=>{
    if(!mode||!regionMode||event.button!==0)return;
    event.preventDefault();event.stopPropagation();regionCapture.focus({preventScroll:true});closeMenu();selected=null;hovered=null;regionSelection=null;refresh();send('clear');send('drag-state',{active:true});
    const start={x:event.clientX+scrollX,y:event.clientY+scrollY};
    const state={bounds:{...start,width:0,height:0},cancel:()=>finish(false)};
    regionDrawing=state;regionCapture.setPointerCapture(event.pointerId);
    const move=pointer=>{
      const x=pointer.clientX+scrollX,y=pointer.clientY+scrollY;
      state.bounds={x:Math.min(start.x,x),y:Math.min(start.y,y),width:Math.abs(x-start.x),height:Math.abs(y-start.y)};drawRegion();
    };
    const finish=commit=>{
      if(regionDrawing!==state)return;
      regionDrawing=null;regionCapture.removeEventListener('pointermove',move);regionCapture.removeEventListener('pointerup',up);regionCapture.removeEventListener('pointercancel',cancel);regionCapture.removeEventListener('lostpointercapture',cancel);
      if(regionCapture.hasPointerCapture(event.pointerId))regionCapture.releasePointerCapture(event.pointerId);
      const bounds=state.bounds;
      if(commit&&bounds.width>=4&&bounds.height>=4){
        const candidates=[];
        const scope=overlayDialog||document.body;
        for(const element of [scope,...scope.querySelectorAll('*')]){
          if(element===host||element===overlayDialog||['HTML','BODY','SCRIPT','STYLE','META','LINK','IFRAME'].includes(element.tagName))continue;
          const box=element.getBoundingClientRect(),css=getComputedStyle(element);
          if(!box.width||!box.height||css.visibility!=='visible'||css.display==='none')continue;
          const x=box.x+scrollX,y=box.y+scrollY;
          const intersection=Math.max(0,Math.min(x+box.width,bounds.x+bounds.width)-Math.max(x,bounds.x))*Math.max(0,Math.min(y+box.height,bounds.y+bounds.height)-Math.max(y,bounds.y));
          if(intersection>=box.width*box.height*.5)candidates.push(element);
        }
        const included=new Set(candidates);
        const outer=candidates.filter(element=>{for(let parent=element.parentElement;parent;parent=parent.parentElement)if(included.has(parent))return false;return true});
        const elements=outer.slice(0,20).map(element=>({node_id:identities.get(element)||null,selector:selectorFor(element),text:element.textContent.slice(0,120)}));
        regionSelection={kind:'region',tag:'region',node_id:null,region:bounds,elements,truncated:outer.length>20,text:elements.map(item=>item.text).join(' / ').slice(0,1000),styles:{},ancestors:[]};
        send('select',{selection:regionDescription()});
      }
      send('drag-state',{active:false});refresh();
    };
    const up=pointer=>{move(pointer);finish(true)},cancel=()=>finish(false);
    regionCapture.addEventListener('pointermove',move);regionCapture.addEventListener('pointerup',up);regionCapture.addEventListener('pointercancel',cancel);regionCapture.addEventListener('lostpointercapture',cancel);
  });
  shadow.querySelector('.move-handle').addEventListener('pointerdown',startMove);
  document.addEventListener('pointermove', event => {
    if(!mode||regionMode||editing||dragging||menuTarget||event.target===host)return;
    hovered=event.target instanceof Element?event.target:null;refresh();
    if(hovered)send('hover',{selection:describe(hovered)});
  },true);
  const closeMenu = () => {menu.style.display='none';menuTarget=null};
  const triggerEvent = (element, name) => {
    if(!element?.isConnected||!['click','dblclick','mouseenter','mouseleave','focus'].includes(name))return;
    closeMenu();hovered=null;refresh();
    if(!interactive&&!inspectionOnly){send('interaction-request',{selector:selectorFor(element),event:name});return}
    triggering=true;
    try{
      if(name==='click')element.click();
      else if(name==='dblclick'){element.click();element.click();element.dispatchEvent(new MouseEvent('dblclick',{bubbles:true,cancelable:true,view:window,detail:2}))}
      else if(name==='focus')element.focus();
      else{
        const entering=name==='mouseenter';
        element.dispatchEvent(new PointerEvent(entering?'pointerover':'pointerout',{bubbles:true}));
        element.dispatchEvent(new PointerEvent(entering?'pointerenter':'pointerleave'));
        element.dispatchEvent(new MouseEvent(entering?'mouseover':'mouseout',{bubbles:true,view:window}));
        element.dispatchEvent(new MouseEvent(name,{view:window}));
      }
    }finally{triggering=false;refresh()}
  };
  for(const name of ['pointerdown','mousedown','pointerup','mouseup'])document.addEventListener(name,event=>{
    if(!mode||editing||dragging||triggering||event.altKey||event.target===host)return;
    if(name==='pointerdown')closeMenu();
    event.preventDefault();event.stopImmediatePropagation();
  },true);
  document.addEventListener('click', event => {
    if(!mode||editing||triggering||event.target===host)return;
    if(event.altKey){
      closeMenu();
      if(interactive||inspectionOnly)return;
      event.preventDefault();event.stopImmediatePropagation();triggerEvent(event.target,'click');return;
    }
    closeMenu();event.preventDefault();event.stopImmediatePropagation();if(suppressClick){suppressClick=false;return}choose(event.target);
  },true);
  document.addEventListener('contextmenu', event => {
    if(!mode||event.target===host)return;
    event.preventDefault();event.stopImmediatePropagation();
    selected=event.target;hovered=null;refresh();send('select',{selection:describe(selected),contextMenu:true});
    menuTarget=selected;menu.replaceChildren();
    for(const name of ['click','dblclick','mouseenter','mouseleave','focus','comment','delete']){
      const button=document.createElement('button');button.type='button';button.setAttribute('role','menuitem');button.textContent=eventLabels[name];button.dataset.action=name;
      if(name==='delete')button.disabled=!identities.has(menuTarget)||['HTML','BODY','HEAD','SCRIPT','STYLE'].includes(menuTarget.tagName);
      button.addEventListener('click',()=>{const element=menuTarget;closeMenu();if(name==='comment')choose(element,true);else if(name==='delete')send('delete-request',{selection:describe(element)});else triggerEvent(element,name)});
      menu.append(button);
    }
    Object.assign(menu.style,{display:'block',left:'0px',top:'0px'});
    const bounds=menu.getBoundingClientRect();
    menu.style.left=Math.max(0,Math.min(event.clientX,innerWidth-bounds.width))+'px';
    menu.style.top=Math.max(0,Math.min(event.clientY,innerHeight-bounds.height))+'px';
    menu.querySelector('button').focus({preventScroll:true});
  },true);
  menu.addEventListener('keydown',event=>{
    const buttons=[...menu.querySelectorAll('button:not(:disabled)')],index=buttons.indexOf(shadow.activeElement);
    if(event.key==='ArrowDown'||event.key==='ArrowUp'){event.preventDefault();buttons[(index+(event.key==='ArrowDown'?1:-1)+buttons.length)%buttons.length].focus()}
  });
  const finishText = cancel => {
    if(!editing)return;
    const {element,text,attribute}=editing;editing=null;
    const next=element.textContent;
    if(attribute===null)element.removeAttribute('contenteditable');else element.setAttribute('contenteditable',attribute);
    element.textContent=text;
    if(!cancel&&next!==text)send('edit',{node_id:identities.get(element),operation:'text',values:{text:next}});
    refresh();
  };
  document.addEventListener('dblclick',event=>{
    if(triggering||event.altKey||interactive||!mode||!identities.has(event.target)||event.target.children.length||['INPUT','TEXTAREA','SCRIPT','STYLE'].includes(event.target.tagName))return;
    event.preventDefault();event.stopImmediatePropagation();
    const element=event.target;choose(element);
    editing={element,text:element.textContent,attribute:element.getAttribute('contenteditable')};
    element.setAttribute('contenteditable','plaintext-only');element.focus();
    element.addEventListener('blur',()=>finishText(false),{once:true});
  },true);
  document.addEventListener('keydown',event=>{
    if(!mode)return;
    if(event.key==='Escape'&&menuTarget){event.preventDefault();event.stopImmediatePropagation();closeMenu();return}
    if(event.key==='Escape'&&(regionDrawing||regionSelection)){event.preventDefault();event.stopImmediatePropagation();regionDrawing?.cancel();regionSelection=null;refresh();send('clear');return}
    if(interactive||inspectionOnly)return;
    if(event.key==='Escape'&&dragging?.cancel){event.preventDefault();dragging.cancel();return}
    if(event.key==='Escape'){event.preventDefault();if(editing)finishText(true);else{selected=null;refresh();send('clear')}}
    if(editing||/^(INPUT|TEXTAREA|SELECT)$/.test(event.target.tagName)||event.target.isContentEditable)return;
    if(!event.isComposing&&!event.repeat&&!event.shiftKey&&!event.altKey&&(event.ctrlKey||event.metaKey)&&event.key.toLowerCase()==='z'){event.preventDefault();if(!dragging)send('undo-request');return}
    if((event.key==='Delete'||event.key==='Backspace')&&selected){event.preventDefault();send('delete-request',{selection:describe(selected)})}
  },true);
  shadow.querySelectorAll('.handle').forEach(handle=>handle.addEventListener('pointerdown',event=>{
    if(interactive||!selected)return;event.preventDefault();event.stopPropagation();
    const element=selected, css=getComputedStyle(element), rect=element.getBoundingClientRect();
    const horizontal=css.boxSizing==='border-box'?0:parseFloat(css.paddingLeft)+parseFloat(css.paddingRight)+parseFloat(css.borderLeftWidth)+parseFloat(css.borderRightWidth);
    const vertical=css.boxSizing==='border-box'?0:parseFloat(css.paddingTop)+parseFloat(css.paddingBottom)+parseFloat(css.borderTopWidth)+parseFloat(css.borderBottomWidth);
    dragging={x:event.clientX,y:event.clientY,width:rect.width-horizontal,height:rect.height-vertical,style:element.getAttribute('style'),values:{}};
    handle.setPointerCapture(event.pointerId);
    const move=e=>{
      if(!dragging)return;
      const values={};
      if(/[ew]/.test(handle.dataset.corner))values.width=Math.max(1,Math.round(dragging.width+(e.clientX-dragging.x)*(handle.dataset.corner.includes('w')?-1:1)))+'px';
      if(/[ns]/.test(handle.dataset.corner))values.height=Math.max(1,Math.round(dragging.height+(e.clientY-dragging.y)*(handle.dataset.corner.includes('n')?-1:1)))+'px';
      Object.entries(values).forEach(([key,value])=>element.style.setProperty(key,value));dragging.values=values;refresh();
    };
    const end=e=>{
      if(!dragging)return;
      const saved=dragging;dragging=null;
      if(saved.style===null)element.removeAttribute('style');else element.setAttribute('style',saved.style);
      handle.removeEventListener('pointermove',move);handle.removeEventListener('pointerup',end);handle.removeEventListener('pointercancel',end);
      if(e.type==='pointerup'&&Object.keys(saved.values).length)send('edit',{node_id:identities.get(element),operation:'style',values:saved.values});refresh();
    };
    handle.addEventListener('pointermove',move);handle.addEventListener('pointerup',end);handle.addEventListener('pointercancel',end);
  }));
  window.addEventListener('message',event=>{
    if(event.source!==parent||event.data?.source!=='workstep-prototype-host'||event.data.route?.length)return;
    const data=event.data;
    if(data.type==='mode'){closeMenu();if(typeof data.regionLabel==='string')regionLabel=data.regionLabel;if(regionMode!==(data.tool==='region')){regionDrawing?.cancel();regionSelection=null;selected=null;hovered=null}regionMode=data.tool==='region';if(data.eventLabels&&typeof data.eventLabels==='object')for(const key of Object.keys(eventLabels))if(typeof data.eventLabels[key]==='string')eventLabels[key]=data.eventLabels[key];if(typeof data.moveLabel==='string'){const handle=shadow.querySelector('.move-handle');handle.title=data.moveLabel;handle.setAttribute('aria-label',data.moveLabel)}if(!data.enabled)dragging?.cancel?.();mode=Boolean(data.enabled);regionCapture.hidden=!mode||!regionMode;if(!mode){regionDrawing?.cancel();regionSelection=null}if(!mode)[...drafts.keys()].forEach(resetDraft);if(typeof data.danger==='string')host.style.setProperty('--ws-danger',data.danger);if(typeof data.accent==='string')host.style.setProperty('--ws-accent',data.accent);syncOverlay();refresh()}
    if(data.type==='trigger-event'&&mode&&typeof data.selector==='string'){try{triggerEvent(document.querySelector(data.selector),data.event)}catch{}}
    if(data.type==='preview-draft')previewDraft(data);
    if(data.type==='preview-reset'&&data.version===version)resetDraft(data.node_id);
    if(data.type==='report-selection'){if(selected)send('selection-position',{selection:describe(selected)});else if(regionSelection)send('selection-position',{selection:regionDescription()})}
    if(data.type==='clear-selection'){regionDrawing?.cancel();regionSelection=null;dragging?.cancel?.();selected=null;hovered=null;refresh()}
    if(data.type==='parent'&&selected?.parentElement)choose(selected.parentElement);
  });
  // A native modal makes outside nodes inert. Keep the bridge inside that modal,
  // then lift it to a nonmodal popover so transforms/clipping cannot trap its UI.
  const syncOverlay = (raise=false) => {
    let dialogs=[];
    try{dialogs=[...document.querySelectorAll('dialog:modal')]}catch{}
    const focused=dialogs.filter(dialog=>dialog.contains(document.activeElement)).at(-1);
    const dialog=focused||dialogs.at(-1)||null;
    const container=dialog||document.documentElement;
    if(host.parentElement!==container){
      regionDrawing?.cancel();dragging?.cancel?.();regionSelection=null;selected=null;hovered=null;closeMenu();
      container.append(host);if(mode)send('clear');
    }
    overlayDialog=dialog;
    if(typeof host.showPopover==='function'){
      if(!host.hasAttribute('popover'))host.setAttribute('popover','manual');
      const open=host.matches(':popover-open');
      if(open&&(!mode||raise))host.hidePopover();
      if(mode&&!host.matches(':popover-open'))host.showPopover();
    }
    refresh();
  };
  new MutationObserver(()=>syncOverlay()).observe(document.documentElement,{subtree:true,childList:true,attributes:true,attributeFilter:['open']});
  document.addEventListener('toggle',event=>{if(event.target!==host)syncOverlay(true)},true);
  document.addEventListener('close',()=>syncOverlay(),true);
  syncOverlay();
  const reportPosition=()=>{refresh();if(selected)send('selection-position',{selection:describe(selected)});else if(regionSelection)send('selection-position',{selection:regionDescription()})};
  window.addEventListener('scroll',reportPosition,true);window.addEventListener('resize',reportPosition);
  new ResizeObserver(refresh).observe(document.documentElement);
  send('ready');
})();
