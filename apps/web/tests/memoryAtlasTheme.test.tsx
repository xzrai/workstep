import {installDomEnvironment} from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import {act} from 'react'
import {createRoot} from 'react-dom/client'
import {AtlasBackdrop} from '../src/components/digital-person/MemoryAtlas'

test('atlas backdrop keeps its night palette in both skin schemes',async()=>{
 const {window}=installDomEnvironment()
 const host=document.body.appendChild(document.createElement('div'))
 const root=createRoot(host)
 const originalObserver=globalThis.ResizeObserver
 const originalContext=window.HTMLCanvasElement.prototype.getContext
 const fills:string[]=[]
 const context={fillStyle:'',globalAlpha:1,scale(){},beginPath(){},arc(){},fill(){fills.push(this.fillStyle)}}
 let draw=()=>{}
 globalThis.ResizeObserver=class{constructor(callback:()=>void){draw=callback}observe(){}unobserve(){}disconnect(){}}
 window.HTMLCanvasElement.prototype.getContext=(()=>context) as typeof originalContext
 try{
  await act(async()=>root.render(<AtlasBackdrop/>))
  const canvas=host.querySelector('canvas')!
  Object.defineProperties(canvas,{clientWidth:{value:80},clientHeight:{value:80}})
  for(const scheme of ['light','dark']){
   document.documentElement.dataset.skinScheme=scheme
   fills.length=0
   draw()
   assert.deepEqual([...new Set(fills)].sort(),['#c7c5ea','#edced4'])
  }
 }finally{
  await act(async()=>root.unmount())
  globalThis.ResizeObserver=originalObserver
  window.HTMLCanvasElement.prototype.getContext=originalContext
  host.remove()
 }
})
