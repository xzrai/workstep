import {installDomEnvironment} from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import {act} from 'react'
import {createRoot} from 'react-dom/client'
import {AtlasBackdrop} from '../src/components/digital-person/MemoryAtlas'
import {SKIN_EVENT} from '../src/skins/runtime'

test('atlas backdrop redraws with theme tokens when the active skin changes',async()=>{
 const {window}=installDomEnvironment()
 const host=document.body.appendChild(document.createElement('div'))
 const root=createRoot(host)
 const originalObserver=globalThis.ResizeObserver
 const originalStyle=globalThis.getComputedStyle
 const originalContext=window.HTMLCanvasElement.prototype.getContext
 const fills:string[]=[]
 const context={fillStyle:'',globalAlpha:1,scale(){},beginPath(){},arc(){},fill(){fills.push(this.fillStyle)}}
 let draw=()=>{}
 let tint='#777777'
 globalThis.ResizeObserver=class{constructor(callback:()=>void){draw=callback}observe(){}unobserve(){}disconnect(){}}
 globalThis.getComputedStyle=(()=>({getPropertyValue:(key:string)=>key==='--atlas-backdrop-star'?tint:'#888888'})) as typeof getComputedStyle
 window.HTMLCanvasElement.prototype.getContext=(()=>context) as typeof originalContext
 try{
  await act(async()=>root.render(<AtlasBackdrop/>))
  const canvas=host.querySelector('canvas')!
  Object.defineProperties(canvas,{clientWidth:{value:80},clientHeight:{value:80}})
  draw()
  assert.ok(fills.includes('#777777'),'initial paint uses the active skin token')
  fills.length=0;tint='#bbbbbb'
  window.dispatchEvent(new window.CustomEvent(SKIN_EVENT))
  assert.ok(fills.includes('#bbbbbb'),'skin changes repaint the existing canvas')
 }finally{
  await act(async()=>root.unmount())
  globalThis.ResizeObserver=originalObserver;globalThis.getComputedStyle=originalStyle
  window.HTMLCanvasElement.prototype.getContext=originalContext
  host.remove()
 }
})
