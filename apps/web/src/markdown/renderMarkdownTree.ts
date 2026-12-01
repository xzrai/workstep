import { cloneElement, Fragment, memo, type ComponentProps, type ReactElement } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'
import ReactMarkdown, { defaultUrlTransform, type UrlTransform } from 'react-markdown'
import { toJsxRuntime } from 'hast-util-to-jsx-runtime'
import { urlAttributes } from 'html-url-attributes'
import type { Element, Root, RootContent } from 'hast'
import { markdownContainers, markdownTableContainers, type MarkdownTree, type MarkdownTreeNode } from './markdownTree'

type Components = ComponentProps<typeof ReactMarkdown>['components']

/** A transition can yield between blocks, but cannot interrupt a single
 * recursive toJsxRuntime call over the entire reply. */
export function renderMarkdownTree(tree: MarkdownTree, components: Components, urlTransform: UrlTransform = defaultUrlTransform) {
  return jsx(Fragment, { children: tree.children.map((node, index) =>
    jsx(MarkdownTreeBlock, { node, components, urlTransform }, index)) })
}

/** Keep react-markdown's default escaping and URL policy on worker output. */
const MarkdownTreeBlock = memo(function MarkdownTreeBlockRender({ node: input, components, urlTransform }: { node: MarkdownTreeNode; components: Components; urlTransform: UrlTransform }): ReactElement {
  const node: Exclude<MarkdownTreeNode, string> = typeof input === 'string' ? JSON.parse(input) as RootContent : input
  const transformUrls = (element: Element) => {
    for (const key of Object.keys(element.properties)) {
      const tags = urlAttributes[key]
      if (Object.hasOwn(urlAttributes, key) && (tags === null || tags.includes(element.tagName))) {
        element.properties[key] = urlTransform(String(element.properties[key] || ''), key, element)
      }
    }
  }
  if (node.type === 'element' && markdownContainers.has(node.tagName)) {
    transformUrls(node as Element)
    // Preserve one Markdown parse context, but let React yield between rows or
    // list items even when the document is one enormous table/list block.
    const shell = toJsxRuntime({ ...node, children: [] }, {
      Fragment, components, jsx, jsxs, passKeys: true, passNode: true, ignoreInvalidStyle: true,
    })
    const children = markdownTableContainers.has(node.tagName)
      ? node.children.filter(child => typeof child === 'string' || child.type !== 'text' || !/^\s*$/.test(child.value)) : node.children
    return cloneElement(shell, {
      ...(components?.[node.tagName as keyof typeof components] ? { node } : {}),
      children: children.map((child, index) => jsx(MarkdownTreeBlock, { node: child, components, urlTransform }, index)),
    })
  }
  const tree: Root = { type: 'root', children: [node as RootContent] }
  const visit = (parent: Root | Element) => {
    parent.children = parent.children.map(child => {
      if (child.type === 'raw') return { type: 'text' as const, value: child.value }
      if (child.type === 'element') {
        transformUrls(child)
        visit(child)
      }
      return child
    }) as typeof parent.children
  }
  visit(tree)
  return toJsxRuntime(tree, { Fragment, components, jsx, jsxs, passKeys: true, passNode: true, ignoreInvalidStyle: true })
})
