import { unified } from 'unified'
import remarkParse from 'remark-parse'
import remarkGfm from 'remark-gfm'
import remarkRehype from 'remark-rehype'
import type { Root, RootContent } from 'hast'
import { isMarkdownContainer, markdownTableContainers, type MarkdownTreeNode } from './markdownTree'
import rehypeWebCitations from '../utils/rehypeWebCitations'

// This module belongs to the worker bundle, never the UI rendering path.
const processor = unified().use(remarkParse).use(remarkGfm).use(remarkRehype, { allowDangerousHtml: true })
export function parseMarkdownTree(content: string, incompleteCitation?: string): Root {
  const tree = processor.runSync(processor.parse(content)) as Root
  rehypeWebCitations(incompleteCitation)(tree)
  return tree
}

/** Native structured-cloning thousands of positioned AST objects blocks the UI
 * when the reply arrives. Transport JSON instead; display-only worker trees do
 * not need parser coordinates after citation processing. */
export const encodeMarkdownNode = (node: RootContent): MarkdownTreeNode => node.type === 'element' && isMarkdownContainer(node.tagName, node.children.length)
    ? { type: node.type, tagName: node.tagName, properties: node.properties, children: node.children
      .filter(child => !markdownTableContainers.has(node.tagName) || child.type !== 'text' || !/^\s*$/.test(child.value)).map(encodeMarkdownNode) }
    : JSON.stringify(node, (key, value) => key === 'position' ? undefined : value)

export function serializeMarkdownTree(tree: Root): string {
  return JSON.stringify({ type: 'root', children: tree.children.map(encodeMarkdownNode) })
}
