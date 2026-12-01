import type { Element, Root, RootContent } from 'hast'

export const markdownContainers = new Set(['table', 'thead', 'tbody', 'tfoot', 'ul', 'ol', 'blockquote'])
export const markdownTableContainers = new Set(['table', 'thead', 'tbody', 'tfoot'])

/** Container structure stays visible; leaf blocks travel as stable JSON strings
 * so React can reuse unchanged paragraphs, list items and table rows. */
export type MarkdownTreeNode = RootContent | string | (Omit<Element, 'children'> & { children: MarkdownTreeNode[] })
export type MarkdownTree = Omit<Root, 'children'> & { children: MarkdownTreeNode[] }
