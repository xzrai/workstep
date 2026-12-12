import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import { resolveMarkdownImageSrc, splitMarkdownImages } from '../src/utils/markdownImages.ts'
import { removeMarkdownAttachment } from '../src/utils/markdownAttachment.ts'
const chatInputSource = await readFile(new URL('../src/components/ChatInput.tsx', import.meta.url), 'utf8')
const mobileCss = await readFile(new URL('../src/mobile.css', import.meta.url), 'utf8')

test('splits Markdown images into ordered visual-editor segments without changing the source', () => {
  const value = '先看这里\n\n![界面](demo/.workstep/uploads/shot.png)\n\n再看下面'
  const segments = splitMarkdownImages(value)

  assert.deepEqual(segments.map((segment) => segment.type), ['text', 'image', 'text'])
  assert.equal(segments[1].alt, '界面')
  assert.equal(segments[1].url, 'demo/.workstep/uploads/shot.png')
  assert.equal(segments.map((segment) => segment.markdown).join(''), value)
})

test('an image at the start does not create an empty line before its preview', () => {
  const value = '![界面](.workstep/uploads/shot.png)'
  const segments = splitMarkdownImages(value)

  assert.deepEqual(segments.map((segment) => segment.type), ['image', 'text'])
  assert.equal(segments.map((segment) => segment.markdown).join(''), value)
})

test('removing an image deletes its Markdown token and only the adjacent separator', () => {
  const value = '上面的文字\n\n![图片](demo/.workstep/uploads/shot.png)\n\n下面的文字'
  const image = splitMarkdownImages(value).find((segment) => segment.type === 'image')

  assert.ok(image)
  assert.equal(removeMarkdownAttachment(value, image), '上面的文字\n\n下面的文字')
})

test('resolves project and global upload paths through the upload serving endpoint', () => {
  assert.equal(
    resolveMarkdownImageSrc('.workstep/uploads/界面.png', 'project-id'),
    '/api/fs/serve/%E7%95%8C%E9%9D%A2.png?project_id=project-id',
  )
  assert.equal(
    resolveMarkdownImageSrc('demo/.workstep/uploads/界面.png', 'project-id'),
    '/api/fs/serve/%E7%95%8C%E9%9D%A2.png?project_id=project-id',
  )
  assert.equal(
    resolveMarkdownImageSrc('data/uploads/shared.png'),
    '/api/fs/serve/shared.png',
  )
})

test('chat input renders image blocks in source order and exposes preview and removal actions', () => {
  assert.match(chatInputSource, /splitComposerSegments\(value\)/)
  assert.match(chatInputSource, /className="chat-input-image"/)
  assert.match(chatInputSource, /className="chat-input-image-remove"/)
  assert.match(chatInputSource, /removeMarkdownAttachment\(value, segment\)/)
})

test('attachment pickers upload every selected file and keep the add button available', () => {
  assert.match(chatInputSource, /ref=\{attachInputRef\}[\s\S]*?multiple/)
  assert.match(chatInputSource, /ref=\{attachFileInputRef\}[\s\S]*?multiple/)
  assert.match(chatInputSource, /handleAttachments\(Array\.from\(e\.target\.files \|\| \[\]\)\)/)
  assert.match(chatInputSource, /className="chat-input-attach"/)
})

test('mobile attachment previews keep a compact landscape footprint', () => {
  assert.match(mobileCss, /\.chat-input-image-block\s*\{[^}]*flex:\s*0 0 120px[^}]*width:\s*120px\s*!important[^}]*height:\s*68px\s*!important/s)
})

test('mobile attachment button keeps the toolbar height after an upload', () => {
  assert.match(mobileCss, /\.chat-input-attach\s*\{[^}]*width:\s*var\(--mobile-control-composer\)\s*!important[^}]*height:\s*var\(--mobile-control-composer\)\s*!important[^}]*min-height:\s*var\(--mobile-control-composer\)\s*!important/s)
})
