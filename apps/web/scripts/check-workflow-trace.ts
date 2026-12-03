/** Replay an actual live-workflow trace through the production frontend store and feed. */
import '../tests/helpers/domEnv'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { useTaskStore } from '../src/stores/taskStore'
import { buildTaskConversationTimeline } from '../src/components/taskConversationFeed'

const directory = path.resolve(process.argv[2])
const events = JSON.parse(fs.readFileSync(path.join(directory, 'events.json'), 'utf8'))
const files = fs.readdirSync(directory).filter(name => /^history-.+\.json$/.test(name))
assert.ok(files.length > 0, 'real persisted histories are required')
useTaskStore.setState({ liveMessages: {}, userMessageEvents: {} })
for (const event of events) useTaskStore.getState().handleWsEvent(event)
// Deliver real user-start events a second time in reverse order. Assistant token streams
// retain their transport order; the fault targets replayed durable message identities.
const repeated = events.filter((event: any) => event.type === 'TEXT_MESSAGE_START' && event.role === 'user').reverse()
for (const event of repeated) useTaskStore.getState().handleWsEvent(event)
let recoveredUsers = 0, liveUsers = 0
for (const file of files) {
  const taskId = file.slice('history-'.length, -'.json'.length)
  const history = JSON.parse(fs.readFileSync(path.join(directory, file), 'utf8'))
  const live = useTaskStore.getState().liveMessages[taskId] || {}
  const build = (historyMessages: any[]) => buildTaskConversationTimeline({
    historyMessages, liveMessages: live, actionRuns: [], coordinatorRunning: false, actionTitle: title => title,
  }).orderedMessages
  const streamed = build([])
  const recovered = build(history)
  for (const user of history.filter((message: any) => message.role === 'user' && message.content?.trim())) {
    assert.equal(recovered.filter(message => message.id === user.id).length, 1, `history user lost or duplicated: ${user.id}`)
    assert.equal(recovered.find(message => message.id === user.id)?.content, user.content)
    recoveredUsers += 1
    if (events.some((event: any) => event.messageId === user.id && event.role === 'user' && (event.content || event.delta))) {
      assert.equal(streamed.filter(message => message.id === user.id).length, 1, `live user lost or duplicated: ${user.id}`)
      assert.equal(streamed.find(message => message.id === user.id)?.content, user.content)
      liveUsers += 1
    }
  }
}
assert.ok(liveUsers > 0, 'no real live user messages were tested')
console.log(JSON.stringify({ liveUsers, recoveredUsers, tasks: files.length, repeatedReversedUserEvents: repeated.length }))
