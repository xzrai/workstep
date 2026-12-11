export default function ComposerQuickActionsButton({ label, onClick, disabled }: {
  label: string
  onClick: () => void
  disabled?: boolean
}) {
  return <button type="button" className="chat-quick-bolt" disabled={disabled} onClick={onClick} aria-label={label}>
    ⚡
  </button>
}
