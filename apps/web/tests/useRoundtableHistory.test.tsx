import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { chatSessionApi } from '../src/api/client'
import { roundtableApi, type RoundtableSnapshot } from '../src/api/roundtable'
import { useUserSettingsStore } from '../src/stores/userSettingsStore'
import { useRoundtable, useRoundtableMessages } from '../src/components/roundtable/useRoundtable'

test('roundtable waits for shared settings, pages by the current value and keeps located messages out of the offset', async () => {
  const { window } = installDomEnvironment()
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  const settings = useUserSettingsStore.getState()
  const original = { snapshot: roundtableApi.get, page: chatSessionApi.get, message: roundtableApi.getMessage }
  const rows = Array.from({ length: 7 }, (_, i) => ({ id: `m${i}`, role: 'user' as const, status: 'succeeded', content: `Message ${i}` }))
  let loads = 0
  const pages: number[][] = []
  let current: ReturnType<typeof useRoundtable>
  function Harness() { current = useRoundtable('project', 'table', () => {}); return null }
  const messages = () => useRoundtableMessages.getState().sessions.table?.messages ?? []
  useUserSettingsStore.setState({ loaded: false, loading: true, messageHistoryPageSize: 20 })
  roundtableApi.get = async () => {
    loads++
    return { session_id: 'table', members: [], messages: rows.slice(-2), rounds: [], drafts: [], topic: null,
      history_page_size: 2, has_older_messages: true } as unknown as RoundtableSnapshot
  }
  chatSessionApi.get = async (_id, _project, limit = 300, offset = 0) => {
    pages.push([limit, offset])
    return { messages: rows.slice(Math.max(0, rows.length - offset - limit), rows.length - offset), running: false } as Awaited<ReturnType<typeof chatSessionApi.get>>
  }
  roundtableApi.getMessage = async () => rows[0]
  try {
    await act(async () => root.render(<Harness />))
    assert.equal(loads, 0, 'The first snapshot must wait for the shared settings load')
    await act(async () => useUserSettingsStore.setState({ loaded: true, loading: false, messageHistoryPageSize: 2 }))
    assert.equal(loads, 1)
    assert.equal(messages().length, 2)
    await act(async () => current.loadHistoryMessage('m0'))
    assert.equal(messages().length, 3)
    await act(async () => useUserSettingsStore.setState({ messageHistoryPageSize: 3 }))
    assert.equal(loads, 1, 'Changing the setting must not reload the open conversation')
    let prepends = 0
    await act(async () => Promise.all([current.loadOlderHistory(() => { prepends++ }), current.loadOlderHistory()]))
    assert.deepEqual(pages, [[3, 2]])
    assert.equal(prepends, 1)
    assert.deepEqual(messages().map(row => row.id), ['m0', 'm2', 'm3', 'm4', 'm5', 'm6'])
    await act(async () => useUserSettingsStore.setState({ messageHistoryPageSize: 1 }))
    await act(async () => current.loadOlderHistory())
    assert.deepEqual(pages.at(-1), [1, 5])
    await act(async () => current.loadOlderHistory())
    await act(async () => current.loadOlderHistory())
    await act(async () => current.loadOlderHistory())
    assert.deepEqual(pages, [[3, 2], [1, 5], [1, 6], [1, 7]])
    assert.equal(messages().length, 7)
    await act(async () => current.refresh())
    assert.equal(messages().length, 7, 'Refreshing the latest page keeps loaded older history')
  } finally {
    await act(async () => root.unmount())
    roundtableApi.get = original.snapshot
    chatSessionApi.get = original.page
    roundtableApi.getMessage = original.message
    useUserSettingsStore.setState(settings)
    await window.happyDOM.close()
  }
})

test('a short first roundtable page does not request older history', async () => {
  const { window } = installDomEnvironment()
  const root = createRoot(document.body.appendChild(document.createElement('div')))
  const settings = useUserSettingsStore.getState()
  const original = { snapshot: roundtableApi.get, page: chatSessionApi.get }
  let pages = 0
  let current: ReturnType<typeof useRoundtable>
  function Harness() { current = useRoundtable('project', 'short', () => {}); return null }
  useUserSettingsStore.setState({ loaded: true, loading: false, messageHistoryPageSize: 40 })
  roundtableApi.get = async () => ({ session_id: 'short', members: [], messages: [], rounds: [], drafts: [], topic: null,
    history_page_size: 40, has_older_messages: false }) as unknown as RoundtableSnapshot
  chatSessionApi.get = async () => { pages++; throw new Error('Unexpected older-page request') }
  try {
    await act(async () => root.render(<Harness />))
    await act(async () => current.loadOlderHistory())
    assert.equal(pages, 0)
  } finally {
    await act(async () => root.unmount())
    roundtableApi.get = original.snapshot
    chatSessionApi.get = original.page
    useUserSettingsStore.setState(settings)
    await window.happyDOM.close()
  }
})
