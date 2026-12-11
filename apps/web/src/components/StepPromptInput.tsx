import { useRef, type ComponentProps } from 'react'
import { useI18n } from '../i18n'
import Button from './Button'
import MarkdownEditor from './MarkdownEditor'
import './StepPromptInput.css'

const variables = [
  'name', 'trigger_name', 'creator_name', 'task_creator_name',
  'task_title', 'task_description', 'step_name', 'step_key', 'worktrees',
] as const

type Props = Omit<ComponentProps<typeof MarkdownEditor>, 'minHeight' | 'insertTextRef'> & {
  minHeight: number
}

export default function StepPromptInput({ minHeight, ...props }: Props) {
  const { t } = useI18n()
  const insertText = useRef<((text: string) => void) | null>(null)

  return (
    <div className="step-prompt-input">
      <MarkdownEditor {...props} minHeight={`var(--step-prompt-mobile-min-height, ${minHeight}px)`}
        insertTextRef={insertText}
      />
      <div className="step-prompt-templates" role="group" aria-label={t('flow.promptTemplates.label')}>
        <span className="step-prompt-template-label" aria-hidden="true">{t('flow.promptTemplates.label')}</span>
        {variables.map((name) => (
          <Button type="button" key={name} className="step-prompt-template-button"
            disabled={props.disabled || props.readOnly}
            onPointerDown={(event) => { if (event.button === 0) event.preventDefault() }}
            onClick={() => insertText.current?.(`{${name}}`)}>
            {t(`flow.promptTemplates.${name}`)}
          </Button>
        ))}
      </div>
    </div>
  )
}
