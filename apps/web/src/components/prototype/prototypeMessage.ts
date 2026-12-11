import type { PrototypeSelection } from '../../api/prototype'

/** Keep the selected target visible in the shared message bubble and history. */
export function prototypeMessage(path: string, content: string, selection: PrototypeSelection | null) {
  if (!selection) return content
  const code = (value: string) => '`' + value.replaceAll('`', '').replace(/[\r\n]/g, ' ') + '`'
  if(selection.kind==='region'){
    const lines=[`> ${code(path)}  `,'> `region`']
    for(const item of selection.elements?.slice(0,6)||[]){
      const location=item.source_location?.line?`${path}:${item.source_location.line}`:path
      lines.push(`> ${code(location)} ${code(item.selector)} ${item.text.replace(/[\r\n]/g,' ').slice(0,120)}`)
    }
    return lines.join('\n')+'\n\n'+content
  }
  const selector = selection.tag + (selection.id ? `#${selection.id}` : '')
    + (selection.classes ? '.' + selection.classes.trim().split(/\s+/).join('.') : '')
  const location = selection.source_location?.line ? `${path}:${selection.source_location.line}` : path
  const text = selection.text.replace(/[\r\n]/g, ' ').slice(0, 120)
  return `> ${code(location)}  \n> ${code(selector)} ${code(selection.node_id || 'dynamic')}  \n> ${text}\n\n${content}`
}
