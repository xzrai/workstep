import Icon from './Icon'
import { engineIcon } from '../engineMeta'
import './EngineAvatar.css'

const brandAssets = new Map<string, string>([
  ['antigravity', new URL('../assets/engine-icons/antigravity.png', import.meta.url).href],
  ['claude', new URL('../assets/engine-icons/claude.png', import.meta.url).href],
  ['codebuddy', new URL('../assets/engine-icons/codebuddy.png', import.meta.url).href],
  ['codex', new URL('../assets/engine-icons/codex.png', import.meta.url).href],
  ['cursor', new URL('../assets/engine-icons/cursor.png', import.meta.url).href],
  ['deepseek', new URL('../assets/engine-icons/deepseek.png', import.meta.url).href],
  ['hermes', new URL('../assets/engine-icons/hermes.png', import.meta.url).href],
  ['openclaw', new URL('../assets/engine-icons/openclaw.png', import.meta.url).href],
  ['opencode', new URL('../assets/engine-icons/opencode.png', import.meta.url).href],
  ['pydantic_ai', new URL('../assets/engine-icons/pydantic-ai.svg', import.meta.url).href],
  ['pydantic-ai', new URL('../assets/engine-icons/pydantic-ai.svg', import.meta.url).href],
  ['qoder', new URL('../assets/engine-icons/qoder.png', import.meta.url).href],
  ['tau', new URL('../assets/engine-icons/tau.png', import.meta.url).href],
])

export default function EngineAvatar({ id, mode, icon }: { id: string; mode?: string | null; icon?: string | null }) {
  const iconName = icon ?? engineIcon(id)
  const image = iconName ? brandAssets.get(iconName) ?? null : null

  return (
    <span className="engine-settings-icon">
      {image ? <img src={image} alt="" /> : <Icon name="plug" size={18} />}
      {mode === 'cli' && <span className="engine-settings-icon-mode">CLI</span>}
    </span>
  )
}
