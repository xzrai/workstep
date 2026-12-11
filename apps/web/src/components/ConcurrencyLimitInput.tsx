import Input from './Input'
import './ConcurrencyLimitInput.css'

interface ConcurrencyLimitInputProps {
  id: string
  value: string
  unlimitedLabel: string
  onValueChange: (value: string) => void
}

/** Numeric concurrency input that presents zero as a user-facing unlimited label. */
export default function ConcurrencyLimitInput({
  id,
  value,
  unlimitedLabel,
  onValueChange,
}: ConcurrencyLimitInputProps) {
  return (
    <span className={`concurrency-limit-input${value === '0' ? ' is-unlimited' : ''}`}>
      <Input
        id={id}
        type="number"
        min={0}
        step={1}
        inputMode="numeric"
        autoComplete="off"
        value={value}
        aria-valuetext={value === '0' ? unlimitedLabel : undefined}
        onFocus={(event) => {
          if (value === '' || value === '0') event.currentTarget.select()
        }}
        onChange={(event) => onValueChange(event.target.value)}
      />
      {value === '0' && <span className="concurrency-limit-unlimited" aria-hidden="true">{unlimitedLabel}</span>}
    </span>
  )
}
