import type { Element, Root } from 'hast'
import { parseMarkdownTree, encodeMarkdownNode } from './parseMarkdownTree'
import type { MarkdownPatch } from './markdownTree'

/** Only independent heading/paragraph prefixes and complete pipe-table rows can be
 * omitted from a later parse. All other syntax retains full document context. */
export class StreamingMarkdownParser {
  private source = ''
  private offset = 0
  private blockIndex = 0
  private table?: { header: string; row: number; offset: number }

  parse(text: string, append: boolean, citation?: string): MarkdownPatch {
    if (append) this.source += text
    else {
      this.source = text
      this.offset = this.blockIndex = 0
      this.table = undefined
    }
    const table = this.table
    if (table) {
      const tail = this.source.slice(table.offset)
      // A non-row can end the table or introduce a definition that resolves
      // links in old rows. Reparse in document context in that case.
      if (tail.split('\n').every((line, index, lines) => line.startsWith('|') || (line === '' && index === lines.length - 1))) {
        const tree = parseMarkdownTree(table.header + tail, citation)
        const rows = this.tableRows(tree)
        if (rows?.length) {
          this.rememberTable(table.header, rows, table.offset - table.header.length, table.row)
          return { kind: 'rows', start: table.row, nodes: rows.map(encodeMarkdownNode) }
        }
      }
      this.table = undefined
    }
    const start = this.blockIndex
    const base = this.offset
    const tail = this.source.slice(base)
    const tree = parseMarkdownTree(tail, citation)
    const header = base === 0 ? /^(\|[^\n]*\n\|[^\n]*\n)/.exec(tail)?.[0] : undefined
    const rows = header ? this.tableRows(tree) : undefined
    if (header && rows?.length && tail.slice(header.length).trimEnd().split('\n').every(line => line.startsWith('|'))) {
      this.rememberTable(header, rows, 0, 0)
    } else {
      // Align the checkpoint with a real parser node. Definitions, HTML,
      // footnotes and indented continuations cannot be detached from context.
      for (let index = 0; index + 2 < tree.children.length; index += 2) {
        const child = tree.children[index]
        const next = tree.children[index + 2]
        const offset = child.position?.start.offset
        const boundary = next.position?.start.offset
        if (child.type !== 'element' || (child.tagName !== 'p' && !/^h[1-6]$/.test(child.tagName)) || offset === undefined || boundary === undefined) break
        if (offset !== this.offset - base || !/^(?:[\p{L}\p{N}]|#{1,6} )[^\n\[<\r]*\n\n$/u.test(tail.slice(offset, boundary))) break
        this.offset = base + boundary
        // Keep the inter-block newline in the reparsed suffix. An unfinished
        // reference definition may cease to emit any visible node at all.
        this.blockIndex = start + (base ? 1 : 0) + index + 1
      }
    }
    const nodes = tree.children.map(encodeMarkdownNode)
    if (base && nodes.length) nodes.unshift(encodeMarkdownNode({ type: 'text', value: '\n' }))
    return { kind: 'blocks', start, nodes }
  }

  private tableRows(tree: Root) {
    const table = tree.children[0]
    if (tree.children.length !== 1 || table?.type !== 'element' || table.tagName !== 'table') return
    const body = table.children.find(node => node.type === 'element' && node.tagName === 'tbody')
    if (body?.type === 'element') return body.children.filter((node): node is Element => node.type === 'element' && node.tagName === 'tr')
  }

  private rememberTable(header: string, rows: Element[], base: number, row: number) {
    const offset = rows.at(-1)?.position?.start.offset
    if (offset !== undefined) this.table = { header, row: row + rows.length - 1, offset: base + offset }
  }
}
