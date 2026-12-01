import './helpers/domEnv.ts'
import assert from 'node:assert/strict'
import test from 'node:test'
import { StrictMode, Suspense, act, useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { applySkin } from '../src/skins/runtime'
import { defaultSkin } from '../src/skins/contract'
import useStreamReveal, {
  MAX_CATCH_UP_FRAMES,
  MAX_REVEAL_DURATION_MS,
  MIN_REVEAL_FRAME_MS,
  REVEAL_STEP_CHARS,
  revealStepFor,
} from '../src/hooks/useStreamReveal.ts'

let outputs: string[] = []

function Harness({
  content,
  streaming = false,
  frozen = false,
  enabled = true,
}: {
  content: string
  streaming?: boolean
  frozen?: boolean
  enabled?: boolean
}) {
  const out = useStreamReveal(content, streaming, frozen, enabled)
  useEffect(() => {
    outputs.push(out)
  }, [out])
  return null
}

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms))

const renderHarness = async (props: {
  content: string
  streaming?: boolean
  frozen?: boolean
  enabled?: boolean
}) => {
  const host = document.body.appendChild(document.createElement('div'))
  const root = createRoot(host)
  renderHarness.currentProps = props
  await act(async () => {
    root.render(<Harness {...props} />)
  })
  return {
    root,
    host,
    set: async (next: Partial<typeof props>) => {
      renderHarness.currentProps = { ...renderHarness.currentProps, ...next }
      await act(async () => {
        root.render(<Harness {...renderHarness.currentProps} />)
      })
    },
    unmount: async () => {
      await act(async () => root.unmount())
      host.remove()
    },
  }
}
renderHarness.currentProps = { content: '' }

// 等揭示收敛：输出须连续稳定超过一个 tick 间隔（90ms）才算收敛，
// 避免采样间隔（30ms）短于 tick 间隔时把"帧间隙"误判为收敛
const waitForSettle = async (timeoutMs = 4000) => {
  const start = Date.now()
  let prev = ''
  let stableSince: number | null = null
  while (Date.now() - start < timeoutMs) {
    await act(async () => {
      await sleep(30)
    })
    const cur = outputs[outputs.length - 1] ?? ''
    if (cur && cur === prev) {
      stableSince = stableSince ?? Date.now()
      if (Date.now() - stableSince >= 150) return cur
    } else {
      stableSince = null
    }
    prev = cur
  }
  return outputs[outputs.length - 1]
}

test('passes through immediately when not streaming', async () => {
  outputs = []
  const h = await renderHarness({ content: 'abc' })
  assert.equal(outputs[outputs.length - 1], 'abc')
  const count = outputs.length
  await sleep(250)
  assert.equal(outputs.length, count, 'no extra renders after pass-through')
  await h.unmount()
})

test('shows preloaded running history immediately instead of replaying its text', async () => {
  outputs = []
  const h = await renderHarness({ content: '刷新前已经显示的历史正文', streaming: true })
  assert.equal(outputs[outputs.length - 1], '刷新前已经显示的历史正文')
  const count = outputs.length
  await sleep(250)
  assert.equal(outputs.length, count, 'preloaded history must not schedule reveal frames')
  await h.unmount()
})

for (const streaming of [false, true]) test(`completed history loaded after an empty placeholder never queues reveal (placeholder streaming=${streaming})`, async () => {
  outputs = []
  const h = await renderHarness({ content: '', streaming })
  const text = '这条消息已经完成，异步加载正文时必须立即完整显示。'.repeat(20)
  try {
    outputs = []
    await h.set({ content: text, streaming: false })
    assert.ok(outputs.length > 0)
    assert.ok(outputs.every(out => out === text), 'completed history must never emit a partial prefix')
    const count = outputs.length
    await act(async () => { await sleep(200) })
    assert.equal(outputs.length, count, 'completed history must not schedule reveal ticks')
  } finally {
    await h.unmount()
  }
})

test('expanding a completed history preview displays the full body immediately', async () => {
  outputs = []
  const prefix = '已完成消息的预览。'
  const h = await renderHarness({ content: prefix })
  const text = prefix + '打开详情后读取到的完整正文。'.repeat(20)
  try {
    outputs = []
    await h.set({ content: text })
    assert.ok(outputs.length > 0)
    assert.ok(outputs.every(out => out === text), 'a longer history snapshot is not a live delta')
  } finally {
    await h.unmount()
  }
})

test('passes through when reveal disabled', async () => {
  outputs = []
  const h = await renderHarness({ content: 'abcdef', streaming: true, enabled: false })
  assert.equal(outputs[outputs.length - 1], 'abcdef')
  await sleep(250)
  assert.equal(outputs.length, 1, 'disabled = no tick renders')
  await h.unmount()
})

test('converges to full content while streaming', async () => {
  outputs = []
  const h = await renderHarness({ content: '', streaming: true })
  assert.equal(outputs[0], '', 'first mount in stream starts empty')
  await h.set({ content: 'abcdefgh' })
  const settled = await waitForSettle()
  assert.equal(settled, 'abcdefgh')
  // 收敛后不再揭示（性能红线：不能一直重画）
  const count = outputs.length
  await sleep(300)
  assert.equal(outputs.length, count, 'no ticks after convergence')
  await h.unmount()
})

test('content replacement (non-extension) resets to full content immediately', async () => {
  outputs = []
  const h = await renderHarness({ content: 'abcdef', streaming: true })
  await waitForSettle()
  outputs = []
  await h.set({ content: 'completely different' })
  assert.equal(outputs[outputs.length - 1], 'completely different')
  await h.unmount()
})

test('streaming end keeps draining instead of jumping to full', async () => {
  outputs = []
  const text = 'a'.repeat(60)
  const h = await renderHarness({ content: '', streaming: true })
  await h.set({ content: text })
  // 常规节奏：每帧 REVEAL_STEP_CHARS 字，90ms 一帧；120ms 后应仍在揭示中途
  await act(async () => { await sleep(120) })
  const partial = outputs[outputs.length - 1]
  assert.ok(partial.length > 0 && partial.length < 60, `expected partial, got ${partial.length}`)
  await h.set({ streaming: false })
  // 结束后不能瞬间跳满，仍按同一节奏继续排空
  assert.ok(outputs[outputs.length - 1].length < 60, 'must not jump to full on stream end')
  const settled = await waitForSettle()
  assert.equal(settled, text)
  await h.unmount()
})

test('a long burst still reveals gradually instead of appearing at once', async () => {
  outputs = []
  const longText = 'a'.repeat(5000)
  const h = await renderHarness({ content: '', streaming: true })
  await h.set({ content: longText })
  await act(async () => { await sleep(300) })
  const partial = outputs[outputs.length - 1]
  // 大段积压须明显加速，但不能在首批更新中直接跳到全文。
  assert.ok(
    partial.length > 0 && partial.length > 1500 && partial.length < 5000,
    `expected adaptive catch-up, got ${partial.length} chars after 300ms`,
  )
  await h.unmount()
})

test('selection freeze holds output; release flushes immediately', async () => {
  outputs = []
  const h = await renderHarness({ content: 'abc', streaming: true })
  await waitForSettle()
  const countAfterSettle = outputs.length
  // 冻结：输入是快照（content 不变），输出保持稳定
  await h.set({ frozen: true })
  assert.equal(outputs[outputs.length - 1], 'abc')
  await sleep(250)
  assert.equal(outputs.length, countAfterSettle, 'no ticks while frozen')
  // 释放冻结：父级把内容换成全量 → 立即追平
  await h.set({ content: 'abcdef', frozen: false })
  assert.equal(outputs[outputs.length - 1], 'abcdef')
  await h.unmount()
})

test('still reveals while streaming after StrictMode cleanup + re-setup', async () => {
  outputs = []
  const strictText = 'a'.repeat(60)
  const host = document.body.appendChild(document.createElement('div'))
  const root = createRoot(host)
  // StrictMode 在开发环境会"挂载→清理→再挂载"执行 effect（同一实例、同一 ref）。
  // 清理若不置空 timerRef，重挂载后守卫恒为 false，正文会一直空白到 streaming 结束。
  await act(async () => {
    root.render(<StrictMode><Harness content="" streaming /></StrictMode>)
  })
  await act(async () => {
    root.render(<StrictMode><Harness content={strictText} streaming /></StrictMode>)
  })
  const settled = await waitForSettle()
  assert.equal(settled, strictText, 'StrictMode 下仍应逐帧揭示到全量')
  // 中途必须出现过"部分揭示"的中间态，而不是最后的瞬间全量
  const sawPartial = outputs.some((out) => out.length > 0 && out.length < strictText.length)
  assert.ok(sawPartial, `expected a partial reveal frame, got ${JSON.stringify(outputs)}`)
  await act(async () => root.unmount())
  host.remove()
})

test('keeps revealing as new tokens arrive incrementally', async () => {
  outputs = []
  const host = document.body.appendChild(document.createElement('div'))
  const root = createRoot(host)
  const props = { content: '', streaming: true }
  const render = async (next: typeof props) => {
    await act(async () => {
      root.render(<StrictMode><Harness {...next} /></StrictMode>)
    })
  }
  await render({ ...props })
  for (const piece of ['ni', 'hao', '-', 'zhe', 'shi', '-', 'zheng', 'wen']) {
    props.content += piece
    await render({ ...props })
    await sleep(60)
  }
  await waitForSettle()
  assert.equal(outputs[outputs.length - 1], props.content)
  // 流式期间必须出现多个逐步增长的中间态，而不是最后一次性全量
  const partials = outputs.filter((out) => out.length > 0 && out.length < props.content.length)
  assert.ok(partials.length >= 2, `expected progressive reveal frames, got ${JSON.stringify(outputs)}`)
  await act(async () => root.unmount())
  host.remove()
})

test('catch-up pacing keeps a long backlog within the 450ms budget', () => {
  assert.equal(MAX_REVEAL_DURATION_MS, 450)
  const total = 5000
  let shown = 0
  let step = REVEAL_STEP_CHARS
  let ticks = 0
  while (shown < total) {
    const remaining = total - shown
    step = revealStepFor(remaining, step)
    shown += Math.min(remaining, step)
    ticks += 1
    assert.ok(ticks <= MAX_CATCH_UP_FRAMES + 1, 'must not ratchet past the budget')
  }
  const elapsed = ticks * MIN_REVEAL_FRAME_MS
  assert.ok(
    elapsed <= MAX_REVEAL_DURATION_MS + MIN_REVEAL_FRAME_MS,
    `5000 chars took ${elapsed}ms, expected <= ${MAX_REVEAL_DURATION_MS}ms (+1 frame)`,
  )
})

test('small backlogs keep the steady reveal pace', () => {
  const step = revealStepFor(10, REVEAL_STEP_CHARS)
  assert.equal(step, REVEAL_STEP_CHARS, 'small backlog must not speed up')
})

test('skin pacing changes the steady speed and catch-up budget without raising frame frequency', () => {
  const options = { charsPerSecond: 40, maxDurationMs: 1000 }
  assert.equal(revealStepFor(10, 0, options), 4)
  const step = revealStepFor(5000, 0, options)
  assert.ok(Math.ceil(5000 / step) * MIN_REVEAL_FRAME_MS <= 1000 + MIN_REVEAL_FRAME_MS)
})

test('skin can disable reveal on the existing message without replacing its content', async () => {
  outputs = []
  const h = await renderHarness({ content: '', streaming: true })
  try {
    await h.set({ content: 'a'.repeat(100) })
    await act(async () => applySkin({ ...defaultSkin(), effects: { reveal: false } }))
    assert.equal(outputs.at(-1), 'a'.repeat(100))
  } finally {
    await h.unmount()
    applySkin(defaultSkin())
  }
})

test('revealStepFor never decreases while a backlog drains', () => {
  let step = REVEAL_STEP_CHARS
  let previous = step
  for (let remaining = 5000; remaining > 0; remaining -= step) {
    step = revealStepFor(remaining, step)
    assert.ok(step >= previous, 'step must be monotonic non-decreasing')
    previous = step
  }
})


test('catch-up never splits a complete emoji grapheme', async () => {
  outputs = []
  const h = await renderHarness({ content: '', streaming: true })
  const emoji = '👩🏽‍💻'
  const text = emoji.repeat(40)
  try {
    await h.set({ content: text })
    await waitForSettle()
    assert.equal(outputs.at(-1), text)
    for (const out of outputs) assert.equal(out, emoji.repeat(out.length / emoji.length))
  } finally { await h.unmount() }
})


test('a live backlog drains linearly within the catch-up budget', () => {
  for (const total of [200, 1000, 2048, 5000]) {
    let remaining = total
    let step = 0
    const advances: number[] = []
    while (remaining > 0 && advances.length <= MAX_CATCH_UP_FRAMES) {
      step = revealStepFor(remaining, step)
      advances.push(Math.min(remaining, step))
      remaining -= advances.at(-1)!
    }
    assert.equal(remaining, 0, `${total} characters must drain within the budget`)
    assert.ok(advances.slice(0, -1).every(value => value === advances[0]), 'a shrinking queue must not decelerate')
  }
})

test('a medium live burst keeps equal advances without increasing render frequency', async () => {
  outputs = []
  const h = await renderHarness({ content: '', streaming: true })
  try {
    await h.set({ content: '文'.repeat(200) })
    for (let i = 0; i < 6; i++) await act(async () => { await sleep(90) })
    assert.equal(outputs.at(-1)?.length, 200)
    const lengths = outputs.map(value => value.length)
    const advances = lengths.slice(1).map((value, i) => value - lengths[i])
    assert.ok(advances.length <= MAX_CATCH_UP_FRAMES, 'do not schedule more Markdown updates to catch up')
    assert.ok(advances.slice(0, -1).every(value => Math.abs(value - advances[0]) <= 5), `expected linear release, got ${advances}`)
  } finally { await h.unmount() }
})

test('a delayed timer catches up by elapsed time in one update', async (t) => {
  let now = 0
  t.mock.method(performance, 'now', () => now)
  t.mock.timers.enable({ apis: ['setTimeout'] })
  outputs = []
  const h = await renderHarness({ content: '', streaming: true })
  try {
    await h.set({ content: '文'.repeat(200) })
    assert.equal(outputs.at(-1)?.length, 40)
    const before = outputs.length
    // The event loop was unavailable for three intervals. One callback must
    // advance its elapsed share without scheduling a burst of missed renders.
    now = 270
    await act(async () => { t.mock.timers.tick(90) })
    assert.equal(outputs.at(-1)?.length, 160)
    assert.equal(outputs.length, before + 1)
    await act(async () => { t.mock.timers.tick(89) })
    assert.equal(outputs.length, before + 1, 'leave the next parse interval free')
  } finally { await h.unmount() }
})

test('a tiny first chunk gets a bounded buffer instead of flashing before the next packet', async () => {
  outputs=[]
  const h=await renderHarness({content:'',streaming:true})
  try {
    await h.set({content:'你好'})
    assert.equal(outputs.at(-1),'','buffer the tiny opening')
    await act(async()=>{await sleep(230)})
    assert.equal(outputs.at(-1),'你好','a short reply must not wait indefinitely')
  } finally {await h.unmount()}
})

test('engine completion drains a thousand-character backlog within the catch-up budget', async () => {
  outputs=[]
  const h=await renderHarness({content:'',streaming:true})
  const text='文'.repeat(1000)
  try {
    await h.set({content:text})
    await h.set({streaming:false})
    assert.ok(outputs.at(-1)!.length<text.length,'completion should preserve a brief smooth drain')
    await act(async()=>{await sleep(650)})
    assert.equal(outputs.at(-1),text,'completion must not leave an eleven-second visual backlog')
  } finally {await h.unmount()}
})

test('selected slow rate stays near 90 characters per second after frame rounding', () => {
  assert.ok(Math.abs(REVEAL_STEP_CHARS / MIN_REVEAL_FRAME_MS * 1000 - 90) < 2)
})


test('a drained queue resets its speed for a slow follow-up', () => {
  assert.equal(revealStepFor(0, 200), REVEAL_STEP_CHARS)
  assert.ok(revealStepFor(12, 0, {}, true, 30) <= 3)
})

test('live pacing follows slow packet delivery but completion bypasses that limit', () => {
  const live = revealStepFor(12, 0, {}, true, 30)
  assert.ok(live <= 3, 'leave enough buffered text between slow packets')
  assert.ok(revealStepFor(100, live, {}, false, 30) >= 20)
})


test('urgent input commits while a live body update is still rendering', async () => {
  const prefix = '已经显示的正文'
  let blocked = true
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  function Body({ content }: { content: string }) {
    const shown = useStreamReveal(content, true, false, true)
    if (blocked && shown !== prefix) throw gate
    return <p data-body>{shown}</p>
  }
  function Conversation({ content }: { content: string }) {
    const [draft, setDraft] = useState('')
    return <>
      <input aria-label="draft" value={draft} onChange={event => setDraft(event.target.value)} />
      <button onClick={() => setDraft('正在输入')}>input</button>
      <Suspense fallback={<p data-fallback>loading</p>}><Body content={content} /></Suspense>
    </>
  }
  const host = document.body.appendChild(document.createElement('div'))
  const root = createRoot(host)
  try {
    await act(async () => root.render(<Conversation content={prefix} />))
    await act(async () => root.render(<Conversation content={prefix + '新增正文'.repeat(50)} />))
    await act(async () => host.querySelector('button')!.click())
    assert.equal(host.querySelector('input')!.value, '正在输入', 'urgent input must commit without waiting for the body')
    assert.equal(Boolean(host.querySelector('[data-fallback]')), false, 'keep the committed body visible while its update yields')
    assert.equal(host.querySelector('[data-body]')?.textContent, prefix)
    blocked = false
    await act(async () => { release(); await gate })
    assert.ok(host.querySelector('[data-body]')!.textContent!.length > prefix.length, 'the queued body must resume after yielding')
  } finally {
    blocked = false
    release()
    await act(async () => root.unmount())
    host.remove()
  }
})


test('selection freeze cancels an already pending background body update', async () => {
  const prefix = '可以选择的已显示正文'
  let blocked = true
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  function Body({ content, frozen }: { content: string; frozen: boolean }) {
    const shown = useStreamReveal(content, true, frozen, true)
    if (blocked && shown !== prefix) throw gate
    return <p>{shown}</p>
  }
  const host = document.body.appendChild(document.createElement('div'))
  const root = createRoot(host)
  const content = prefix + '新增正文'.repeat(50)
  const render = (text: string, frozen = false) => act(async () => root.render(
    <Suspense fallback={<p data-fallback>loading</p>}><Body content={text} frozen={frozen} /></Suspense>,
  ))
  try {
    await render(prefix)
    await render(content)
    await render(content, true)
    blocked = false
    await act(async () => { release(); await gate })
    assert.equal(host.textContent, prefix, 'a transition queued before selection must not change frozen text')
    await render(content, false)
    assert.equal(host.textContent, content, 'selection release must still flush the latest body')
  } finally {
    blocked = false
    release()
    await act(async () => root.unmount())
    host.remove()
  }
})
