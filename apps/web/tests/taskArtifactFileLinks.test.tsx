import { installDomEnvironment } from './helpers/domEnv.ts'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import type { TaskArtifact } from '../src/api/client'
import { resolveTaskArtifactFileLink } from '../src/utils/taskArtifactFileLinks'
import MarkdownMessage from '../src/components/MarkdownMessage'
import { MarkdownAssetUrlProvider } from '../src/contexts/MarkdownAssetUrlContext'
import { I18nProvider } from '../src/i18n'

const name = '推广闭环与下轮行动.html'
const link = `../archive/2/${name}`
const artifact = {
  step_key: 'archive', round: 2, relative_path: name,
  path: `/project/.workstep/artifacts/flow/task/archive/2/${name}`,
} as TaskArtifact

test('resolves task workspace links using the exact step, round and relative filename', () => {
  assert.equal(resolveTaskArtifactFileLink(link, [artifact]), artifact.path)
  assert.equal(resolveTaskArtifactFileLink(`..\\archive\\2\\${name}`, [artifact]), artifact.path)
  for (const path of [`../archive/1/${name}`, `../other/2/${name}`, name,
    '../archive/2/../../secret.html', '/outside/secret.html', '.workstep/uploads/file.html']) {
    assert.equal(resolveTaskArtifactFileLink(path, [artifact]), path)
  }
  const nested = { ...artifact, relative_path: `site/${name}`, path: `${artifact.path}/nested` }
  assert.equal(resolveTaskArtifactFileLink(`../archive/2/site/${name}`, [nested]), nested.path)
  const shared = { ...artifact, path: 'artifact:authorized' }
  assert.equal(resolveTaskArtifactFileLink(link, [shared]), shared.path)
})

for (const shared of [false, true]) test(`clicking a task artifact link previews the resolved file (${shared ? 'share' : 'owner'})`, async () => {
  const { window } = installDomEnvironment()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const target = shared ? { ...artifact, path: 'artifact:authorized' } : artifact
  const loaded: string[] = []
  try {
    await act(async () => root.render(
      <I18nProvider>
        <MarkdownAssetUrlProvider filePreview={{
          resolvePath: path => resolveTaskArtifactFileLink(path, [target]),
          load: async path => {
            loaded.push(path)
            return { type: 'text', content: '报告内容', content_type: 'text/plain', file_size: 12, extension: '.txt', relative_path: null }
          },
          rawUrl: path => `/raw?path=${encodeURIComponent(path)}`,
        }}>
          <MarkdownMessage content={`[第二轮报告](${link})`} projectId={shared ? undefined : 'project-1'} />
        </MarkdownAssetUrlProvider>
      </I18nProvider>,
    ))
    const anchor = container.querySelector<HTMLAnchorElement>('[data-file-preview]')
    assert.ok(anchor)
    await act(async () => anchor.click())
    assert.deepEqual(loaded, [target.path])
    assert.equal(document.querySelector('.copyable-path')?.textContent?.includes(target.path), true)
    assert.match(document.querySelector('.file-preview-dialog-body')?.textContent || '', /报告内容/)
  } finally {
    await act(async () => root.unmount())
    await window.happyDOM.close()
  }
})
