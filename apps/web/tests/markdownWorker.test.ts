import assert from 'node:assert/strict'
import test from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { parseMarkdownTree, serializeMarkdownTree } from '../src/markdown/parseMarkdownTree'
import { renderMarkdownTree } from '../src/markdown/renderMarkdownTree'
import { MarkdownParseQueue } from '../src/markdown/MarkdownParseQueue'

for (const content of [
  '# 标题\n\n- 第一项\n  - 嵌套\n\n- **第二项**\n\n> 引用',
  '| 表格 | 值 |\n|---|---|\n| a | `b` |\n\n```ts\nconst a = 1\n```',
  '[引用][a]\n\n[a]: https://example.com\n\n~~删除~~\n\n- [x] 完成',
  '<script>alert(1)</script>\n\n[危险](javascript:alert%281%29) ![x](javascript:x)',
]) test('worker tree keeps Markdown semantics and URL safety: '+content.slice(0,12), () => {
  for (const tree of [parseMarkdownTree(content), JSON.parse(serializeMarkdownTree(parseMarkdownTree(content)))]) {
    assert.equal(renderToStaticMarkup(renderMarkdownTree(tree, {})),
      renderToStaticMarkup(createElement(ReactMarkdown, {remarkPlugins:[remarkGfm]}, content)))
  }
})

test('queue coalesces pending revisions, delivers progress, isolates owners and cancels unmounted jobs', () => {
  const sent: any[] = [], results: string[] = []
  const worker = { postMessage: (job: any) => sent.push(job), terminate() {}, onmessage: null as any, onerror: null as any, onmessageerror: null as any }
  const queue = new MarkdownParseQueue(() => worker)
  const a = {}, b = {}
  const receive = (result: any) => results.push(result.content)
  queue.submit(a, 'first', undefined, receive)
  queue.submit(a, 'second', undefined, receive)
  queue.submit(a, 'latest', undefined, receive)
  queue.submit(b, 'other', undefined, receive)
  assert.equal(sent.length, 1)
  worker.onmessage({data:{id:sent[0].id,tree:JSON.stringify({type:'root',children:[]})}})
  assert.deepEqual(results,['first'], 'continuous input must not starve visible progress')
  assert.equal(sent[1].content,'latest')
  queue.cancel(b)
  worker.onmessage({data:{id:sent[1].id,tree:JSON.stringify({type:'root',children:[]})}})
  assert.deepEqual(results,['first','latest'])
  assert.equal(sent.length,2)
  queue.dispose()
})

test('worker failure reports a plain-text fallback without invoking a synchronous parser', () => {
  const worker = { postMessage() {}, terminate() {}, onmessage:null as any, onerror:null as any, onmessageerror:null as any }
  const queue = new MarkdownParseQueue(() => worker)
  let result: unknown = 'pending'
  queue.submit({}, 'text', undefined, value => { result = value.tree })
  worker.onerror()
  assert.equal(result,null)
  queue.dispose()
})

test('runtime diagnostics record waiting and Worker execution separately', () => {
  const prior = Object.getOwnPropertyDescriptor(globalThis, 'window')
  let now = 10
  const marks: unknown[][] = []
  const sent: Array<{ id: number; measure?: boolean }> = []
  const worker = {
    postMessage: (job: { id: number; measure?: boolean }) => sent.push(job),
    terminate() {}, onmessage: null as any, onerror: null, onmessageerror: null,
  }
  Object.defineProperty(globalThis, 'window', { configurable: true, value: { workstepPerformance: {
    stamp: () => now, mark: (...values: unknown[]) => marks.push(values),
  } } })
  const queue = new MarkdownParseQueue(() => worker)
  try {
    queue.submit({}, 'first', undefined, () => {})
    now = 20
    queue.submit({}, 'second', undefined, () => {})
    now = 40
    worker.onmessage({ data: { id: sent[0].id, parseMs: 9 } })
    now = 60
    worker.onmessage({ data: { id: sent[1].id, parseMs: 12 } })
    assert.deepEqual(sent.map(job => job.measure), [true, true])
    assert.deepEqual(marks, [
      ['markdown-queue', 10, 0], ['markdown-parse', 10, 9],
      ['markdown-queue', 20, 20], ['markdown-parse', 40, 12],
    ])
  } finally {
    queue.dispose()
    if (prior) Object.defineProperty(globalThis, 'window', prior)
    else Reflect.deleteProperty(globalThis, 'window')
  }
})


test('worker transport omits parser positions and preserves rendered semantics', () => {
  const content = '| 表格 | 链接 |\n| --- | --- |\n| **正文** | [文件](file:///tmp/a.ts) |\n\n```mermaid\ngraph TD; A-->B\n```'
  const tree = parseMarkdownTree(content)
  const encoded = serializeMarkdownTree(tree)
  assert.equal(typeof encoded, 'string')
  assert.ok(!encoded.includes('"position":'), 'unused source coordinates must not cross the worker boundary')
  assert.equal(renderToStaticMarkup(renderMarkdownTree(JSON.parse(encoded), {})),
    renderToStaticMarkup(renderMarkdownTree(tree, {})))
})

test('queue receives serialized worker output and safely rejects invalid trees', () => {
  const sent: any[] = [], results: any[] = []
  const worker = { postMessage: (job: any) => sent.push(job), terminate() {}, onmessage: null as any, onerror: null, onmessageerror: null }
  const queue = new MarkdownParseQueue(() => worker)
  try {
    queue.submit({}, '**正文**', undefined, result => results.push(result))
    worker.onmessage({ data: { id: sent[0].id, tree: serializeMarkdownTree(parseMarkdownTree('**正文**')) } })
    assert.equal(renderToStaticMarkup(renderMarkdownTree(results[0].tree, {})), '<p><strong>正文</strong></p>')
    queue.submit({}, 'fallback', undefined, result => results.push(result))
    worker.onmessage({ data: { id: sent[1].id, tree: '{broken' } })
    assert.equal(results[1].tree, null)
  } finally { queue.dispose() }
})


test('worker renderer transforms only URL properties supported by each element', () => {
  const calls: string[] = []
  const tree = parseMarkdownTree('| 值 |\n| :---: |\n| [链接](https://example.com) ![图片](https://example.com/a.png) |')
  const markup = renderToStaticMarkup(renderMarkdownTree(tree, {}, (url, key) => {
    calls.push(key + ':' + url)
    return url
  }))
  assert.deepEqual(calls, ['href:https://example.com', 'src:https://example.com/a.png'])
  assert.ok(markup.includes('text-align:center'))
})

test('worker tree conversion waits for React to schedule individual blocks', () => {
  let conversions = 0
  const rendered = renderMarkdownTree(parseMarkdownTree('[first](https://example.com)\n\n[second](https://example.com)'), {}, url => {
    conversions++
    return url
  })
  assert.equal(conversions, 0, 'creating the render result must not synchronously convert the whole document')
  assert.ok(renderToStaticMarkup(rendered).includes('second'))
  assert.equal(conversions, 2)
})

test('long table rows can be scheduled independently without changing table components or alignment', () => {
  const content = '| 标题 | 链接 |\n| :--- | ---: |\n' + '| **值** | [链接](https://example.com) |\n'.repeat(500)
  const components = { table: ({ children }: any) => createElement('section', {}, createElement('table', {}, children)) }
  assert.equal(renderToStaticMarkup(renderMarkdownTree(parseMarkdownTree(content), components)),
    renderToStaticMarkup(createElement(ReactMarkdown, { remarkPlugins: [remarkGfm], components }, content)))
})

test('incremental worker patches preserve one-shot semantics and skip settled paragraphs and table rows', async () => {
  const { applyMarkdownPatch } = await import('../src/markdown/markdownTree')
  const { StreamingMarkdownParser } = await import('../src/markdown/streamingMarkdown')
  for (const [initial, chunks, patchKind] of [
    ['## 实施计划\n\n' + '普通段落。\n\n'.repeat(80) + '末尾', ['追加', '\n\n## [ref]\n\n末尾', '\n\n[ref]: /file'], 'blocks'],
    ['普通 **段落**。\n\n'.repeat(80) + '末尾', ['新文字\n\n', '[ref]\n\n', '[ref]: /file'], 'blocks'],
    ['| 标题 | 值 |\n| --- | ---: |\n' + '| A | B |\n'.repeat(80), ['| C', ' | D |\n', '\n正文'], 'rows'],
  ] as const) {
    const parser = new StreamingMarkdownParser()
    let source = initial
    let tree = applyMarkdownPatch(null, parser.parse(source, false))
    for (const [index, delta] of chunks.entries()) {
      source += delta
      const patch = parser.parse(delta, true)
      if (!index) {
        assert.equal(patch.kind, patchKind)
        assert.ok(patch.start >= 79)
      }
      tree = applyMarkdownPatch(tree, patch)
      assert.deepEqual(tree, JSON.parse(serializeMarkdownTree(parseMarkdownTree(source))))
    }
  }
})

test('appending can change block boundaries and hide a previously visible reference definition', async () => {
  const { applyMarkdownPatch } = await import('../src/markdown/markdownTree')
  const { StreamingMarkdownParser } = await import('../src/markdown/streamingMarkdown')
  for (const source of [
    '正文\n\n[ref]: /file\n\n[link][ref]',
    '普通\n\n1. first\n\n2. second\n\n  continued',
    '|' + ' A | B |\n|---|---|\n| [ref] | b |\n\n[ref]: /file',
  ]) {
    const parser = new StreamingMarkdownParser()
    let tree = null
    for (let end = 1; end <= source.length; end++) {
      tree = applyMarkdownPatch(tree, parser.parse(source[end-1], end !== 1))
      assert.deepEqual(tree, JSON.parse(serializeMarkdownTree(parseMarkdownTree(source.slice(0,end)))), source.slice(0,end))
    }
  }
})

test('worker queue sends only the new suffix and resets its document across owners and replacements', async () => {
  const { StreamingMarkdownParser } = await import('../src/markdown/streamingMarkdown')
  const parser = new StreamingMarkdownParser()
  const sent: Array<{ id: number; content: string; append?: boolean }> = []
  const worker = { postMessage: (job: typeof sent[number]) => sent.push(job), terminate() {}, onmessage: null as any, onerror: null, onmessageerror: null }
  const queue = new MarkdownParseQueue(() => worker)
  const a = {}, b = {}
  try {
    for (const [owner, content, wireContent] of [[a, 'prefix', 'prefix'], [a, 'prefix!', '!'], [b, 'prefix!b', 'prefix!b'], [b, 'replace', 'replace']] as const) {
      let result = ''
      queue.submit(owner, content, undefined, parsed => { result = renderToStaticMarkup(renderMarkdownTree(parsed.tree!, {})) })
      const job = sent.at(-1)!
      assert.equal(job.content, wireContent)
      worker.onmessage({ data: { id: job.id, patch: JSON.stringify(parser.parse(job.content, Boolean(job.append))) } })
      assert.equal(result, '<p>' + content + '</p>')
    }
  } finally { queue.dispose() }
})
