// Must stay first: react-dom snapshots DOM availability when it is imported.
import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { useState } from 'react'
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import ChatInput from '../src/components/ChatInput'
import { LARGE_PASTE_TEXT_LIMIT } from '../src/hooks/useChatInputAttachments'
import { I18nProvider } from '../src/i18n'
import { resizeComposerTextarea } from '../src/utils/composerResize'

const firstImage = '![one](.workstep/uploads/one.png)'
const secondImage = '![two](.workstep/uploads/two.png)'

test('image-only composer keeps empty caret segments compact and editable', async () => {
  const { window } = installDomEnvironment()
  const changes: string[] = []
  let root!: Root
  try {
    const container = window.document.body.appendChild(window.document.createElement('div'))
    await act(async () => {
      root = createRoot(container as never)
      root.render(<Harness initial={firstImage} onChange={(value) => changes.push(value)} />)
    })
    const textareas = Array.from(container.querySelectorAll('textarea')) as HTMLTextAreaElement[]
    assert.equal(textareas.length, 2)
    assert.ok(textareas.every((element) => element.classList.contains('chat-input-text-segment--empty')),
      'empty caret targets must not reserve the default textarea width before or after an image')
    await act(async () => {
      Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value')!.set!.call(textareas[0], '说明')
      textareas[0].dispatchEvent(new window.Event('input', { bubbles: true }))
    })
    assert.equal(changes.at(-1), `说明${firstImage}`)
    assert.equal(textareas[0].classList.contains('chat-input-text-segment--empty'), false)
    assert.equal(textareas[1].classList.contains('chat-input-text-segment--empty'), true)
    await act(async () => { root.unmount() })
  } finally {
    await window.happyDOM.close()
  }
})

function Harness({
  initial,
  onChange,
  imageAttach,
}: {
  initial: string
  onChange: (value: string) => void
  imageAttach?: React.ComponentProps<typeof ChatInput>['imageAttach']
}) {
  const [value, setValue] = useState(initial)
  return (
    <I18nProvider>
      <ChatInput
        value={value}
        onChange={(next) => {
          setValue(next)
          onChange(next)
        }}
        onSend={() => {}}
        imageAttach={imageAttach}
      />
    </I18nProvider>
  )
}

test('composer keeps consecutive images in one visual row and backspace removes the adjacent image', async () => {
  const { window } = installDomEnvironment()
  const changes: string[] = []
  let root!: Root

  try {
    const container = window.document.body.appendChild(window.document.createElement('div'))
    await act(async () => {
      root = createRoot(container as never)
      root.render(<Harness initial={`${firstImage}\n\n${secondImage}`} onChange={(value) => changes.push(value)} />)
      await Promise.resolve()
    })

    assert.equal(container.querySelectorAll('.chat-input-image-block').length, 2)
    assert.equal(
      Array.from(container.querySelectorAll('textarea')).some((element) => element.value === '\n\n'),
      false,
      'blank markdown separators between images must not force a separate row',
    )

    const finalTextarea = Array.from(container.querySelectorAll('textarea')).at(-1) as HTMLTextAreaElement
    finalTextarea.setSelectionRange(0, 0)
    await act(async () => {
      finalTextarea.dispatchEvent(new window.KeyboardEvent('keydown', {
        bubbles: true,
        cancelable: true,
        key: 'Backspace',
      }))
    })

    assert.equal(changes.at(-1), firstImage)
    assert.equal(container.querySelectorAll('.chat-input-image-block').length, 1)

    await act(async () => { root.unmount() })
  } finally {
    await window.happyDOM.close()
  }
})

test('pasting an image inserts it at the caret without adding line breaks', async () => {
  const { window } = installDomEnvironment()
  const changes: string[] = []
  let root!: Root

  try {
    const container = window.document.body.appendChild(window.document.createElement('div'))
    await act(async () => {
      root = createRoot(container as never)
      root.render(
        <Harness
          initial="前后"
          onChange={(value) => changes.push(value)}
          imageAttach={{
            upload: async () => ({
              url: '.workstep/uploads/shot.png',
              filename: 'shot.png',
              size: 3,
            }),
          }}
        />,
      )
      await Promise.resolve()
    })

    const textarea = container.querySelector('textarea') as HTMLTextAreaElement
    textarea.setSelectionRange(1, 1)
    await act(async () => {
      textarea.dispatchEvent(new window.MouseEvent('click', { bubbles: true }))
    })

    const file = new window.File(['png'], 'shot.png', { type: 'image/png' })
    const pasteEvent = new window.Event('paste', { bubbles: true, cancelable: true })
    Object.defineProperty(pasteEvent, 'clipboardData', {
      value: {
        items: [{ kind: 'file', getAsFile: () => file }],
      },
    })
    await act(async () => {
      textarea.dispatchEvent(pasteEvent)
      await Promise.resolve()
      await Promise.resolve()
    })

    assert.equal(changes.at(-1), '前![shot.png](.workstep/uploads/shot.png)后')
    assert.doesNotMatch(changes.at(-1) ?? '', /\n/)

    const trailingTextarea = Array.from(container.querySelectorAll('textarea')).at(-1) as HTMLTextAreaElement
    await act(async () => {
      trailingTextarea.dispatchEvent(new window.KeyboardEvent('keydown', {
        bubbles: true,
        cancelable: true,
        key: 'z',
        ctrlKey: true,
      }))
    })
    assert.equal(changes.at(-1), '前后')
    assert.equal(container.querySelectorAll('.chat-input-image-block').length, 0)

    await act(async () => { root.unmount() })
  } finally {
    await window.happyDOM.close()
  }
})

test('pasting several attachments keeps successful uploads in order when one fails', async () => {
  const { window } = installDomEnvironment()
  const changes: string[] = []
  const errors: string[] = []
  let root!: Root

  try {
    const container = window.document.body.appendChild(window.document.createElement('div'))
    await act(async () => {
      root = createRoot(container as never)
      root.render(<Harness initial="前后" onChange={(value) => changes.push(value)} imageAttach={{
        upload: async (file) => {
          if (file.name === 'broken.pdf') throw new Error('上传失败')
          return { url: `.workstep/uploads/${file.name}`, filename: file.name, size: 1 }
        },
        onError: (message) => errors.push(message),
      }} />)
    })

    const textarea = container.querySelector('textarea') as HTMLTextAreaElement
    textarea.setSelectionRange(1, 1)
    await act(async () => { textarea.dispatchEvent(new window.MouseEvent('click', { bubbles: true })) })
    const files = [
      new window.File(['pdf'], 'one.pdf', { type: 'application/pdf' }),
      new window.File(['png'], 'shot.png', { type: 'image/png' }),
      new window.File(['pdf'], 'broken.pdf', { type: 'application/pdf' }),
    ]
    const pasteEvent = new window.Event('paste', { bubbles: true, cancelable: true })
    Object.defineProperty(pasteEvent, 'clipboardData', {
      value: { items: files.map((file) => ({ kind: 'file', getAsFile: () => file })) },
    })
    await act(async () => {
      textarea.dispatchEvent(pasteEvent)
      await Promise.resolve()
      await Promise.resolve()
    })

    assert.equal(changes.at(-1), '前\n\n[one.pdf](.workstep/uploads/one.pdf)\n\n![shot.png](.workstep/uploads/shot.png)后')
    assert.deepEqual(errors, ['', '上传失败'])
    assert.equal(container.querySelector('.chat-input-attach')?.hasAttribute('disabled'), false)

    await act(async () => { root.unmount() })
  } finally {
    await window.happyDOM.close()
  }
})

test('delete removes an image immediately after the caret', async () => {
  const { window } = installDomEnvironment()
  const changes: string[] = []
  let root!: Root

  try {
    const container = window.document.body.appendChild(window.document.createElement('div'))
    await act(async () => {
      root = createRoot(container as never)
      root.render(<Harness initial={`说明${firstImage}`} onChange={(value) => changes.push(value)} />)
      await Promise.resolve()
    })

    const firstTextarea = container.querySelector('textarea') as HTMLTextAreaElement
    firstTextarea.setSelectionRange(firstTextarea.value.length, firstTextarea.value.length)
    await act(async () => {
      firstTextarea.dispatchEvent(new window.KeyboardEvent('keydown', {
        bubbles: true,
        cancelable: true,
        key: 'Delete',
      }))
    })

    assert.equal(changes.at(-1), '说明')
    assert.equal(container.querySelectorAll('.chat-input-image-block').length, 0)

    await act(async () => { root.unmount() })
  } finally {
    await window.happyDOM.close()
  }
})

test('caret navigation crosses an inline image without a visual line break', async () => {
  const { window } = installDomEnvironment()
  let root!: Root

  try {
    const container = window.document.body.appendChild(window.document.createElement('div'))
    await act(async () => {
      root = createRoot(container as never)
      root.render(<Harness initial={`前${firstImage}后`} onChange={() => {}} />)
      await Promise.resolve()
    })

    const textareas = Array.from(container.querySelectorAll('textarea')) as HTMLTextAreaElement[]
    const imageButton = container.querySelector('.chat-input-image') as HTMLButtonElement
    assert.equal(textareas.length, 2)
    assert.ok(textareas.every((element) => element.classList.contains('chat-input-text-segment--inline')))

    await act(async () => {
      textareas[0].focus()
      textareas[0].setSelectionRange(textareas[0].value.length, textareas[0].value.length)
      textareas[0].dispatchEvent(new window.KeyboardEvent('keydown', {
        bubbles: true,
        cancelable: true,
        key: 'ArrowRight',
      }))
    })
    assert.ok(window.document.activeElement === imageButton)

    await act(async () => {
      imageButton.dispatchEvent(new window.KeyboardEvent('keydown', {
        bubbles: true,
        cancelable: true,
        key: 'ArrowRight',
      }))
    })
    assert.ok(window.document.activeElement === textareas[1])
    assert.equal(textareas[1].selectionStart, 0)

    await act(async () => { root.unmount() })
  } finally {
    await window.happyDOM.close()
  }
})

test('pasting a large diagnostics report attaches all of it without expanding the composer', async () => {
  const { window } = installDomEnvironment()
  const payload = JSON.stringify({
    schemaVersion: 1, exportedAt: '2026-11-23T00:00:00.000Z',
    environment: { platform: 'android' }, recording: null,
    logs: Array.from({ length: 500 }, () => ({ summary: 'recorded diagnostic event '.repeat(8) })),
    truncated: false,
  })
  const ordinaryText = JSON.stringify({ schemaVersion: 1, body: 'x'.repeat(64) })
  const files: File[] = []
  const changes: string[] = []
  let root!: Root
  try {
    const container = window.document.body.appendChild(window.document.createElement('div'))
    await act(async () => {
      root = createRoot(container as never)
      root.render(<Harness initial="请检查" onChange={(value) => changes.push(value)} imageAttach={{
        upload: async (file) => {
          files.push(file)
          return { url: `.workstep/uploads/${file.name}`, filename: file.name, size: file.size }
        },
      }} />)
    })
    const textarea = container.querySelector('textarea')!
    const paste = async (text: string) => {
      const event = new window.Event('paste', { bubbles: true, cancelable: true })
      Object.defineProperty(event, 'clipboardData', { value: { items: [], getData: () => text } })
      await act(async () => { textarea.dispatchEvent(event) })
      return event.defaultPrevented
    }
    assert.equal(await paste(ordinaryText), false)
    assert.equal(await paste(payload), true)
    assert.equal(files.length, 1)
    assert.equal(files[0].type, 'application/json')
    assert.equal(await files[0].text(), payload)
    assert.match(changes.at(-1) ?? '', /\[WorkStep-runtime-diagnostics\.json\]\(\.workstep\/uploads\/WorkStep-runtime-diagnostics\.json\)/)
    assert.match(changes.at(-1) ?? '', /请检查/)
    assert.ok((changes.at(-1)?.length ?? 0) < 160)
  } finally {
    if (root) await act(async () => { root.unmount() })
    await window.happyDOM.close()
  }
})

test('pasting text beyond the composer limit attaches it as a labeled text file', async () => {
  const { window } = installDomEnvironment()
  const payload = `粘贴的大段内容。\n${'正文片段 '.repeat(2000)}`
  const files: File[] = []
  const changes: string[] = []
  let root!: Root
  try {
    const container = window.document.body.appendChild(window.document.createElement('div'))
    await act(async () => {
      root = createRoot(container as never)
      root.render(<Harness initial="请检查" onChange={(value) => changes.push(value)} imageAttach={{
        upload: async (file) => {
          files.push(file)
          return { url: `.workstep/uploads/${file.name}`, filename: file.name, size: file.size }
        },
      }} />)
    })
    const textarea = container.querySelector('textarea')!
    Object.defineProperty(textarea, 'scrollHeight', {
      get: () => textarea.classList.contains('chat-input-text-segment--inline') ? 24 : 72,
    })
    resizeComposerTextarea(textarea)
    assert.equal(textarea.style.height, '72px')
    const event = new window.Event('paste', { bubbles: true, cancelable: true })
    Object.defineProperty(event, 'clipboardData', { value: { items: [], getData: () => payload } })
    await act(async () => {
      textarea.dispatchEvent(event)
      await Promise.resolve()
      await Promise.resolve()
    })
    assert.equal(event.defaultPrevented, true)
    assert.equal(files.length, 1)
    assert.equal(files[0].type, 'text/plain')
    assert.match(files[0].name, /^pasted-text-\d{8}-\d{6}\.txt$/)
    assert.equal(await files[0].text(), payload)
    const inserted = changes.at(-1) ?? ''
    assert.match(inserted, /\[pasted-text-\d{8}-\d{6}\.txt\]\(\.workstep\/uploads\/pasted-text-\d{8}-\d{6}\.txt\)/)
    assert.ok(inserted.includes('请检查'))
    assert.ok(inserted.length < 300, 'the composer value must stay small instead of carrying the pasted text')
    const removeButton = container.querySelector<HTMLButtonElement>('.chat-input-pasted-text .composer-context-chip-remove')
    assert.ok(removeButton)
    const visibleFields = Array.from(container.querySelectorAll('textarea'))
    assert.deepEqual(visibleFields.map((field) => field.value), ['请检查', ''])
    assert.ok(visibleFields.every((field) => field.classList.contains('chat-input-text-segment--inline')))
    assert.equal(visibleFields[0].style.height, '24px')
    await act(async () => { removeButton.click() })
    assert.equal(changes.at(-1), '请检查')
    assert.equal(container.querySelectorAll('.chat-input-pasted-text').length, 0)
    assert.equal(container.querySelector('textarea')?.value, '请检查')
    assert.equal(container.querySelector('textarea')?.style.height, '72px')
  } finally {
    if (root) await act(async () => { root.unmount() })
    await window.happyDOM.close()
  }
})

test('removing one restored pasted-text chip preserves the rest of the draft', async () => {
  const { window } = installDomEnvironment()
  const firstPaste = '[pasted-text-20261212-120000.txt](.workstep/uploads/first.txt)'
  const secondPaste = '[pasted-text-20261212-120000.txt](.workstep/uploads/second.txt)'
  const otherLink = '[notes.txt](.workstep/uploads/notes.txt)'
  const remaining = `开头\n\n${secondPaste}\n\n${firstImage}\n\n${otherLink}\n\n结尾`
  const changes: string[] = []
  let root!: Root
  try {
    const container = window.document.body.appendChild(window.document.createElement('div'))
    await act(async () => {
      root = createRoot(container as never)
      root.render(<Harness initial={`开头\n\n${firstPaste}${remaining.slice('开头'.length)}`} onChange={(value) => changes.push(value)} />)
    })
    const buttons = container.querySelectorAll<HTMLButtonElement>('.chat-input-pasted-text .composer-context-chip-remove')
    assert.equal(buttons.length, 2)
    assert.equal(container.querySelector('textarea')?.value, '开头')
    await act(async () => { buttons[0].click() })
    assert.equal(changes.at(-1), remaining)
    assert.equal(container.querySelectorAll('.chat-input-pasted-text').length, 1)
    assert.equal(container.querySelectorAll('.chat-input-image-block').length, 1)
  } finally {
    if (root) await act(async () => { root.unmount() })
    await window.happyDOM.close()
  }
})

test('finishing another upload does not restore a pasted-text chip removed while it was pending', async () => {
  const { window } = installDomEnvironment()
  const firstPaste = '[pasted-text-20261212-120000.txt](.workstep/uploads/first.txt)'
  const uploaded = Promise.withResolvers<{ url: string; filename: string; size: number }>()
  const changes: string[] = []
  let root!: Root
  try {
    const container = window.document.body.appendChild(window.document.createElement('div'))
    await act(async () => {
      root = createRoot(container as never)
      root.render(<Harness initial={firstPaste} onChange={(value) => changes.push(value)} imageAttach={{ upload: () => uploaded.promise }} />)
    })
    const paste = new window.Event('paste', { bubbles: true, cancelable: true })
    Object.defineProperty(paste, 'clipboardData', {
      value: { items: [], getData: () => 'x'.repeat(LARGE_PASTE_TEXT_LIMIT + 1) },
    })
    await act(async () => { container.querySelector('textarea')!.dispatchEvent(paste) })
    assert.equal(paste.defaultPrevented, true)
    await act(async () => { container.querySelector<HTMLButtonElement>('.chat-input-pasted-text button')!.click() })
    assert.equal(changes.at(-1), '')
    await act(async () => {
      uploaded.resolve({ url: '.workstep/uploads/second.txt', filename: 'second.txt', size: LARGE_PASTE_TEXT_LIMIT + 1 })
    })
    assert.equal(container.querySelectorAll('.chat-input-pasted-text').length, 1)
    assert.equal(changes.at(-1)?.includes(firstPaste), false)
  } finally {
    if (root) await act(async () => { root.unmount() })
    await window.happyDOM.close()
  }
})

test('pasting text within the composer limit keeps the default inline insertion', async () => {
  const { window } = installDomEnvironment()
  const uploads: File[] = []
  let root!: Root
  try {
    const container = window.document.body.appendChild(window.document.createElement('div'))
    await act(async () => {
      root = createRoot(container as never)
      root.render(<Harness initial="" onChange={() => {}} imageAttach={{
        upload: async (file) => {
          uploads.push(file)
          return { url: `.workstep/uploads/${file.name}`, filename: file.name, size: file.size }
        },
      }} />)
    })
    const textarea = container.querySelector('textarea')!
    const event = new window.Event('paste', { bubbles: true, cancelable: true })
    Object.defineProperty(event, 'clipboardData', { value: { items: [], getData: () => 'x'.repeat(LARGE_PASTE_TEXT_LIMIT) } })
    await act(async () => {
      textarea.dispatchEvent(event)
      await Promise.resolve()
      await Promise.resolve()
    })
    assert.equal(event.defaultPrevented, false)
    assert.equal(uploads.length, 0)
  } finally {
    if (root) await act(async () => { root.unmount() })
    await window.happyDOM.close()
  }
})

test('clipboard files take precedence over large pasted text', async () => {
  const { window } = installDomEnvironment()
  const changes: string[] = []
  let root!: Root
  try {
    const container = window.document.body.appendChild(window.document.createElement('div'))
    await act(async () => {
      root = createRoot(container as never)
      root.render(<Harness initial="" onChange={(value) => changes.push(value)} imageAttach={{
        upload: async () => ({ url: '.workstep/uploads/shot.png', filename: 'shot.png', size: 3 }),
      }} />)
    })
    const textarea = container.querySelector('textarea')!
    const file = new window.File(['png'], 'shot.png', { type: 'image/png' })
    const event = new window.Event('paste', { bubbles: true, cancelable: true })
    Object.defineProperty(event, 'clipboardData', {
      value: {
        items: [{ kind: 'file', getAsFile: () => file }],
        getData: () => 'x'.repeat(LARGE_PASTE_TEXT_LIMIT + 1),
      },
    })
    await act(async () => {
      textarea.dispatchEvent(event)
      await Promise.resolve()
      await Promise.resolve()
    })
    assert.equal(event.defaultPrevented, true)
    assert.equal(changes.at(-1), '![shot.png](.workstep/uploads/shot.png)')
  } finally {
    if (root) await act(async () => { root.unmount() })
    await window.happyDOM.close()
  }
})
