import { StreamingMarkdownParser } from './streamingMarkdown'

let parser = new StreamingMarkdownParser()
self.onmessage = ({ data }: MessageEvent<{ id: number; content: string; append?: boolean; incompleteCitation?: string; measure?: boolean }>) => {
  const start = data.measure ? performance.now() : undefined
  try {
    const patch = parser.parse(data.content, Boolean(data.append), data.incompleteCitation)
    self.postMessage({ id: data.id, patch: JSON.stringify(patch), ...(start !== undefined ? { parseMs: performance.now() - start } : {}) })
  } catch {
    parser = new StreamingMarkdownParser()
    self.postMessage({ id: data.id })
  }
}
