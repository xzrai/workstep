import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { fsApi, type Project } from '../src/api/client'
import OpenLocationButton from '../src/components/OpenLocationButton'
import ConversationTitleActions from '../src/components/ConversationTitleActions'
import ConversationDirectoryDialog from '../src/components/ConversationDirectoryDialog'
import { ConversationFileProvider } from '../src/contexts/ConversationFileContext'
import { I18nProvider, zhCNT } from '../src/i18n'
import { installDomEnvironment } from './helpers/domEnv'

test('the conversation toolbar opens the bound Worktree and follows changes to the binding', async () => {
  const { window } = installDomEnvironment()
  const originalOpen = fsApi.openDirectory
  const originalOpeners = fsApi.directoryOpeners
  const opened: string[] = []
  fsApi.directoryOpeners = async () => ({ openers: [] })
  fsApi.openDirectory = async path => { opened.push(path); return { path } }
  const project = { id: 'p', name: 'Project', path: '/project', steps: [], workflows: [] } as Project
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const noop = () => {}
  try {
    for (const worktreePath of ['.workstep/conversation-worktrees/chat', null]) {
      await act(async () => root.render(<MemoryRouter><I18nProvider>
        <ConversationFileProvider projectId={project.id} worktreePath={worktreePath}>
          <ConversationTitleActions project={project} sessionId="chat" creating={false}
            onNew={noop} onArchive={noop} onSettings={noop} />
        </ConversationFileProvider>
      </I18nProvider></MemoryRouter>))
      await act(async () => container.querySelector<HTMLButtonElement>('.conversation-title-location button')!.click())
    }
    assert.deepEqual(opened, ['/project/.workstep/conversation-worktrees/chat', '/project'])
  } finally {
    await act(async () => root.unmount())
    fsApi.openDirectory = originalOpen
    fsApi.directoryOpeners = originalOpeners
    container.remove()
    await window.happyDOM.close()
  }
})

test('the conversation directory dialog starts at the Worktree with the original project scope', async () => {
  const { window } = installDomEnvironment()
  const originalBrowse = fsApi.browse
  const browsed: [string | undefined, string | undefined][] = []
  fsApi.browse = async (path, projectId) => {
    browsed.push([path, projectId])
    return { path: path || '/project', name: 'Project', entries: [], parent: null }
  }
  const project = { id: 'p', name: 'Project', path: '', steps: [], workflows: [] } as Project
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  const worktreePath = '.workstep/conversation-worktrees/chat'
  try {
    await act(async () => root.render(<I18nProvider>
      <ConversationFileProvider projectId={project.id} worktreePath={worktreePath}>
        <ConversationDirectoryDialog project={project} onClose={() => {}} />
      </ConversationFileProvider>
    </I18nProvider>))
    assert.deepEqual(browsed, [[worktreePath, project.id]])
    assert.equal(document.querySelector('.project-directory-dialog-heading .copyable-path')?.getAttribute('title'), worktreePath)
  } finally {
    await act(async () => root.unmount())
    fsApi.browse = originalBrowse
    container.remove()
    await window.happyDOM.close()
  }
})

test('directory button opens the supplied worktree path in the selected local app', async () => {
  const { window } = installDomEnvironment()
  const originalOpen = fsApi.openDirectory
  const originalOpeners = fsApi.directoryOpeners
  const calls: [string, string | undefined][] = []
  fsApi.directoryOpeners = async () => ({ openers: [{ id: 'file_manager', label: 'file_manager', available: true }] })
  fsApi.openDirectory = async (path, opener) => { calls.push([path, opener]); return { path } }
  const project = { id: 'p', name: 'Project', path: '/project', steps: [], workflows: [] } as Project
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  try {
    await act(async () => root.render(<I18nProvider><OpenLocationButton activeProject={project} directoryPath="/project/.workstep/worktrees/t" t={zhCNT} /></I18nProvider>))
    await act(async () => container.querySelector<HTMLButtonElement>('button')!.click())
    assert.deepEqual(calls, [['/project/.workstep/worktrees/t', 'file_manager']])
    assert.equal(Boolean(container.querySelector('[role="status"]')), false)
    assert.doesNotMatch(document.body.textContent ?? '', /已打开/)
  } finally {
    await act(async () => root.unmount())
    fsApi.openDirectory = originalOpen
    fsApi.directoryOpeners = originalOpeners
    container.remove()
    await window.happyDOM.close()
  }
})

test('a failed directory open displays the error outside the toolbar', async () => {
  const { window } = installDomEnvironment()
  const originalOpen = fsApi.openDirectory
  const originalOpeners = fsApi.directoryOpeners
  fsApi.directoryOpeners = async () => ({ openers: [] })
  fsApi.openDirectory = async () => { throw new Error('directory unavailable') }
  const project = { id: 'p', name: 'Project', path: '/project', steps: [], workflows: [] } as Project
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  try {
    await act(async () => root.render(<I18nProvider><OpenLocationButton activeProject={project} t={zhCNT} /></I18nProvider>))
    await act(async () => container.querySelector<HTMLButtonElement>('button')!.click())
    assert.doesNotMatch(container.textContent ?? '', /directory unavailable/)
    const dialog = document.body.querySelector('[role="dialog"]')
    assert.match(dialog?.textContent ?? '', /directory unavailable/)
    await act(async () => dialog?.querySelector<HTMLButtonElement>('button')?.click())
    assert.equal(Boolean(document.body.querySelector('[role="dialog"]')), false)
  } finally {
    await act(async () => root.unmount())
    fsApi.openDirectory = originalOpen
    fsApi.directoryOpeners = originalOpeners
    container.remove()
    await window.happyDOM.close()
  }
})

test('remote directory button previews the supplied path with its browser scope', async () => {
  const { window } = installDomEnvironment()
  const originalBrowse = fsApi.browse
  const calls: [string | undefined, string | undefined][] = []
  fsApi.browse = async (path, projectId) => {
    calls.push([path, projectId])
    return { path: path || '', entries: [], parent: null } as Awaited<ReturnType<typeof fsApi.browse>>
  }
  const project = { id: 'p', name: 'Project', path: '/project', type: 'remote', steps: [], workflows: [] } as Project
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  try {
    await act(async () => root.render(<I18nProvider><OpenLocationButton activeProject={project} directoryPath="/external/tree" browserProjectId="" t={zhCNT} /></I18nProvider>))
    await act(async () => container.querySelector<HTMLButtonElement>('button')!.click())
    assert.deepEqual(calls, [['/external/tree', '']])
    assert.equal(document.querySelector('.project-directory-dialog-heading .copyable-path')?.getAttribute('title'), '/external/tree')
  } finally {
    await act(async () => root.unmount())
    fsApi.browse = originalBrowse
    container.remove()
    await window.happyDOM.close()
  }
})

for (const url of ['http://localhost/workspace/device-one/chat', 'http://d-device-one.localhost/chat']) {
test(`gateway project directory button previews the remote root with a desktop bridge at ${url}`, async () => {
  const { window } = installDomEnvironment()
  window.happyDOM.setURL(url)
  Object.defineProperty(window.navigator, 'userAgent', { value: 'Electron/43', configurable: true })
  const originalBrowse = fsApi.browse
  const originalOpen = fsApi.openDirectory
  const originalOpeners = fsApi.directoryOpeners
  const browsed: [string | undefined, string | undefined][] = []
  let detected = 0
  let opened = 0
  fsApi.browse = async (path, projectId) => {
    browsed.push([path, projectId])
    return { path: '/remote/project', name: 'Project', entries: [], parent: null }
  }
  fsApi.directoryOpeners = async () => { detected++; return { openers: [] } }
  fsApi.openDirectory = async path => { opened++; return { path } }
  Object.assign(window, { workstepDesktop: { directories: {
    openers: async () => { detected++; return { openers: [] } },
    open: async (path: string) => { opened++; return { path } },
  } } })
  const project = { id: 'p', name: 'Project', path: '/remote/project', type: 'local', steps: [], workflows: [] } as Project
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  try {
    await act(async () => root.render(<I18nProvider><OpenLocationButton activeProject={project} t={zhCNT} /></I18nProvider>))
    assert.equal(container.querySelectorAll('button').length, 1)
    await act(async () => container.querySelector<HTMLButtonElement>('button')!.click())
    assert.ok(document.querySelector('[role="dialog"]'))
    const pathButton = document.querySelector<HTMLButtonElement>('.project-directory-dialog-heading .copyable-path')
    assert.equal(pathButton?.title, project.path)
    assert.equal(pathButton?.querySelector('.ws-marquee__inner')?.textContent, project.path)
    let copied = ''
    Object.defineProperty(window.navigator, 'clipboard', { configurable: true, value: {
      writeText: async (value: string) => { copied = value },
    } })
    await act(async () => pathButton?.click())
    assert.equal(copied, project.path)
    assert.deepEqual(browsed, [[undefined, 'p']])
    assert.equal(detected, 0)
    assert.equal(opened, 0)
  } finally {
    await act(async () => root.unmount())
    fsApi.browse = originalBrowse
    fsApi.openDirectory = originalOpen
    fsApi.directoryOpeners = originalOpeners
    container.remove()
    await window.happyDOM.close()
  }
})
}
