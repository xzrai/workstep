import type { HTMLAttributes, ReactNode, Ref } from 'react'

/** Scroll viewport shared by assistant and task conversations. Each owner supplies its timeline. */
export default function ConversationHistory({
  children, contentClassName, contentRef, scrollRef, className, ...props
}: HTMLAttributes<HTMLDivElement> & {
  children: ReactNode
  contentClassName: string
  contentRef?: Ref<HTMLDivElement>
  scrollRef?: Ref<HTMLDivElement>
}) {
  return <div {...props} ref={scrollRef} className={`chat-history-scroll ${className ?? ''}`}>
    <div ref={contentRef} className={`chat-history-content ${contentClassName}`}>{children}</div>
  </div>
}
