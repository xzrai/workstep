import assert from 'node:assert/strict'
import fs from 'node:fs'
import test from 'node:test'

const bubbleSource = fs.readFileSync(new URL('../src/components/ChatMessageBubble.tsx', import.meta.url), 'utf8')
const taskDetailSource = fs.readFileSync(new URL('../src/components/TaskConversationMessage.tsx', import.meta.url), 'utf8')
const assistantSource = fs.readFileSync(new URL('../src/components/AssistantChatPanel.tsx', import.meta.url), 'utf8')
const userHeaderSource = fs.readFileSync(new URL('../src/components/ConversationUserHeader.tsx', import.meta.url), 'utf8')
const mobileStyles = fs.readFileSync(new URL('../src/mobile.css', import.meta.url), 'utf8')
const styles = fs.readFileSync(new URL('../src/index.css', import.meta.url), 'utf8')

test('remote user avatars expose identity without a native tooltip', () => {
  assert.match(bubbleSource, /senderTitle\?: string/)
  assert.match(bubbleSource, /const label = senderTitle \|\| sender/)
  assert.match(bubbleSource, /aria-label=\{label\}/)
  assert.doesNotMatch(bubbleSource, /title=\{senderTitle \|\| sender\}/)
  assert.doesNotMatch(bubbleSource, /from 'antd'/)
  assert.match(bubbleSource, /className="chat-message-avatar-tooltip-wrap"[\s\S]*<MarqueeText text=\{label\} forceActive speed=\{48\} \/>/)
  assert.match(taskDetailSource, /senderTitle=\{\s*isUser && !isCoordinatorDispatch\s*\? displayUserDetail/)
  assert.match(
    assistantSource,
    /senderTitle=\{\s*message\.role === 'user'\s*\? displayUserDetail/,
  )
  assert.doesNotMatch(
    taskDetailSource,
    /senderTitle=\{isUser[\s\S]{0,200}\$\{sender\} ·/,
  )
  assert.doesNotMatch(
    assistantSource,
    /senderTitle=\{message\.role === 'user'[\s\S]{0,200}\$\{userSender\} ·/,
  )
})

test('hovering a user message row scrolls an overflowing sender name', () => {
  assert.match(taskDetailSource, /<ConversationUserHeader[\s\S]*sender=\{sender\}/)
  assert.match(userHeaderSource, /<MarqueeText[\s\S]*user-sender-marquee/)
  assert.match(assistantSource, /<MarqueeText text=\{userSender\} className="user-sender-marquee" \/>/)
  assert.match(styles, /\.chat-message-row:hover \.ws-marquee\.user-sender-marquee\.is-overflowing \.ws-marquee__inner/)
})

test('own task-message senders stay mobile-only while shared headers retain the timestamp', () => {
  assert.match(
    userHeaderSource,
    /className=\{`user-sender-marquee\$\{ownMessage \? ' chat-message-sender-mobile' : ''\}`\}/,
  )
  assert.match(styles, /\.chat-message-sender-mobile\s*\{\s*display: none/)
  assert.match(mobileStyles, /\.chat-message-row \.chat-message-sender-mobile\s*\{\s*display: block/)
  assert.match(userHeaderSource, /formatConversationDateTime\(timestamp, Date\.now\(\), locale\)/)
  assert.match(
    assistantSource,
    /userSender !== copy\.me && \(\s*<MarqueeText text=\{userSender\} className="user-sender-marquee" \/>/,
  )
})
