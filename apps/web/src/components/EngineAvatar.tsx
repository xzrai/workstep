import Icon from './Icon'

const brands = new Map<string, string>([
  ['claude', 'claude'], ['claude_agent_sdk', 'claude'],
  ['codex', 'codex'], ['codex_sdk', 'codex'],
  ['cursor', 'cursor'], ['grok_build', 'cursor'], ['qoder_sdk', 'qoder'], ['tau', 'tau'],
  ['hermes', 'hermes'], ['opencode', 'opencode'], ['openclaw', 'openclaw'],
  ['deepseek_harness', 'deepseek'], ['antigravity', 'antigravity'], ['codebuddy', 'codebuddy'],
])

export default function EngineAvatar({ id, mode }: { id: string; mode?: string | null }) {
  const brand = brands.get(id)
  const image = brand
    ? new URL(`../assets/engine-icons/${brand}.png`, import.meta.url).href
    : id === 'pydantic_ai' ? new URL('../assets/engine-icons/pydantic-ai.svg', import.meta.url).href : null

  return (
    <span className="engine-settings-icon">
      {image ? <img src={image} alt="" /> : <Icon name="plug" size={18} />}
      {mode === 'cli' && <span className="engine-settings-icon-mode">CLI</span>}
    </span>
  )
}
