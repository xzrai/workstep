import type { Element, Root, RootContent } from 'hast'

const markdownContainers = new Set(['table', 'thead', 'tbody', 'tfoot', 'ul', 'ol', 'blockquote'])
export const markdownTableContainers = new Set(['table', 'thead', 'tbody', 'tfoot'])

export function isMarkdownContainer(tag: string, childCount: number) {
  return markdownContainers.has(tag) || (tag === 'p' && childCount >= 64)
}

/** Container structure stays visible; leaf blocks travel as stable JSON strings
 * so React can reuse unchanged paragraphs, list items and table rows. */
export type MarkdownTreeNode = RootContent | string | (Omit<Element, 'children'> & { children: MarkdownTreeNode[] })
export type MarkdownTree = Omit<Root, 'children'> & { children: MarkdownTreeNode[] }

export interface MarkdownPatch { kind: 'blocks' | 'rows'; start: number; nodes: MarkdownTreeNode[] }

export function applyMarkdownPatch(previous: MarkdownTree | null, patch: MarkdownPatch): MarkdownTree {
  if (patch.kind === 'blocks') {
    return { type: 'root', children: patch.start ? previous!.children.slice(0, patch.start).concat(patch.nodes) : patch.nodes }
  }
  const table = previous?.children[0]
  if (!table || typeof table === 'string' || table.type !== 'element' || table.tagName !== 'table') throw Error('Missing table')
  const body = table.children.find(node => typeof node !== 'string' && node.type === 'element' && node.tagName === 'tbody')
  if (!body || typeof body === 'string' || body.type !== 'element') throw Error('Missing table body')
  return { type: 'root', children: [{ ...table, children: table.children.map(node => node === body
    ? { ...body, children: [...body.children.slice(0, patch.start), ...patch.nodes] } : node) }] }
}
