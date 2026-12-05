import assert from 'node:assert/strict'
import test from 'node:test'
import { followConversationBottom, stopConversationFollow } from '../src/utils/smoothConversationFollow'
import type { RuntimeMark } from '../src/utils/runtimeDiagnostics'

test('measures scroll geometry and writes independently without extra DOM reads', () => {
  const previousWindow = globalThis.window
  let now = 10
  let heightReads = 0
  const marks: Array<[RuntimeMark, number, number]> = []
  globalThis.window = { workstepPerformance: {
    stamp: () => now,
    mark: (type: RuntimeMark, at: number, duration: number) => marks.push([type, at, duration]),
  } } as unknown as Window & typeof globalThis
  const container = {
    get scrollHeight() { heightReads++; now += 12; return 500 },
    clientHeight: 200,
    set scrollTop(_value: number) { now += 8 },
    ownerDocument: { defaultView: null },
  } as unknown as HTMLElement
  try {
    followConversationBottom(container, { current: 0 }, { current: true }, true)
    assert.equal(heightReads, 1)
    assert.deepEqual(marks, [['chat-follow-measure', 10, 12], ['chat-follow', 22, 8]])
  } finally {
    globalThis.window = previousWindow
  }
})

test('bottom follow coalesces updates, moves continuously and stops when settled or interrupted', () => {
  const original = { request:globalThis.requestAnimationFrame, cancel:globalThis.cancelAnimationFrame }
  const frames=new Map<number,FrameRequestCallback>();let id=0
  globalThis.requestAnimationFrame=cb=>{frames.set(++id,cb);return id}
  globalThis.cancelAnimationFrame=id=>{frames.delete(id)}
  const listeners=new Map<string,(event:never)=>void>()
  const container={addEventListener:(name:string,fn:(event:never)=>void)=>listeners.set(name,fn),removeEventListener:(name:string)=>listeners.delete(name),scrollTop:0,scrollHeight:500,clientHeight:200,ownerDocument:{hidden:false,getSelection:()=>null,defaultView:{matchMedia:()=>({matches:false})}}} as unknown as HTMLElement
  const following={current:true},programmatic={current:0}
  const tick=(time:number)=>{const batch=[...frames.values()];frames.clear();batch.forEach(cb=>cb(time))}
  try {
    followConversationBottom(container,programmatic,following)
    assert.equal(container.scrollTop,300,'initial history snaps directly to the bottom')
    let heightReads = 0
    let height = 700
    Object.defineProperty(container, 'scrollHeight', { get: () => { heightReads++; return height }, set: value => { height = value } })
    followConversationBottom(container,programmatic,following)
    followConversationBottom(container,programmatic,following)
    assert.equal(frames.size,1,'resize and token events share a single frame')
    tick(16)
    assert.ok(container.scrollTop>300 && container.scrollTop<500)
    assert.equal(programmatic.current,container.scrollTop)
    tick(166)
    assert.ok(container.scrollTop > 480, 'a 150ms busy frame advances the animation by real elapsed time')
    for(let time=182;time<1500;time+=16)tick(time)
    assert.equal(container.scrollTop,500)
    assert.equal(heightReads, 1, 'one geometry measurement serves coalesced updates and every settling frame')
    assert.equal(frames.size,0,'settled conversations do not keep a frame loop')
    Object.assign(container,{scrollHeight:900})
    followConversationBottom(container,programmatic,following)
    following.current=false;const position=container.scrollTop;tick(1600)
    assert.equal(container.scrollTop,position,'browsing history stops follow immediately')
    assert.equal(frames.size,0)
    following.current=true
    followConversationBottom(container,programmatic,following)
    listeners.get('touchstart')!({touches:[{clientY:100}]} as never)
    listeners.get('touchmove')!({touches:[{clientY:150}]} as never)
    tick(1700)
    assert.equal(following.current,false,'touch scrolling toward history stops follow before another frame')
    assert.equal(container.scrollTop,position)

    let roundedTop=position
    Object.defineProperty(container,'scrollTop',{get:()=>roundedTop,set:value=>{roundedTop=Math.round(value)}})
    following.current=true
    followConversationBottom(container,programmatic,following)
    for(let time=1716;time<3200;time+=16)tick(time)
    assert.equal(container.scrollTop,700,'follow reaches the bottom when the browser rounds scrollTop')
    assert.equal(frames.size,0)
  } finally {
    stopConversationFollow(container)
    globalThis.requestAnimationFrame=original.request;globalThis.cancelAnimationFrame=original.cancel
  }
})
