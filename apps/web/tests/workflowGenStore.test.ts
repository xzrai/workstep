import assert from 'node:assert/strict'
import test from 'node:test'

import { useWorkflowGenStore } from '../src/stores/workflowGenStore.ts'


test('keeps the generated workflow name on proposal cards', () => {
  useWorkflowGenStore.setState({ sessions: {} })
  const store = useWorkflowGenStore.getState()
  store.newSession('flow-1')
  store.handleWsEvent({
    type: 'CUSTOM',
    name: 'workstep.flow_proposals',
    channel: 'flow_gen',
    session_id: 'flow-1',
    messageId: 'assistant-1',
    value: {
      proposals: [{
        id: 'p1',
        title: '标准版',
        workflowName: '发布流程',
        summary: '需求到发布',
        steps: { nodes: [], connections: [] },
      }],
    },
  })

  assert.equal(
    useWorkflowGenStore.getState().sessions['flow-1'].latestProposals[0]?.workflowName,
    '发布流程',
  )
})


test('proposal cards stay on their reply across later turns and history hydration', () => {
  useWorkflowGenStore.setState({ sessions: {} })
  const store = useWorkflowGenStore.getState()
  const proposals = (id: string) => [{ id, title: id, summary: '', steps: { nodes: [], connections: [] } }]
  store.newSession('owned')
  for (const id of ['a', 'b']) {
    store.handleWsEvent({ type: 'CUSTOM', name: 'workstep.flow_proposals', channel: 'flow_gen',
      session_id: 'owned', messageId: id, value: { proposals: proposals(id) } })
  }
  assert.deepEqual(useWorkflowGenStore.getState().sessions.owned.messages.map(m => [m.id, m.proposals?.[0]?.id]), [['a', 'a'], ['b', 'b']])
  store.newSession('history')
  store.hydrateSession('history', ['a', 'b'].map((id, index) => ({
    id, role: 'assistant', content: '', status: 'succeeded',
    events: [index === 0
      ? { type: 'flow_proposals', data: { proposals: proposals(id) } }
      : { type: 'CUSTOM', name: 'workstep.flow_proposals', value: { proposals: proposals(id) } }],
  })))
  assert.deepEqual(useWorkflowGenStore.getState().sessions.history.messages.map(m => [m.id, m.proposals?.[0]?.id]), [['a', 'a'], ['b', 'b']])
  assert.equal(useWorkflowGenStore.getState().sessions.history.latestProposals[0]?.id, 'b')
})
