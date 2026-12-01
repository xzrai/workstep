import { useEffect, useState } from 'react'
import type { PrototypeState } from '../../api/prototype'
import { useI18n } from '../../i18n'
import { useProjectStore } from '../../stores/projectStore'
import ResizablePanel from '../ResizablePanel'
import OpenLocationButton from '../OpenLocationButton'
import GitDiffFileTree from '../git/GitDiffFileTree'

export default function PrototypeFiles({projectId, work, originalEntry, path, disabled, onSelect, onClose}: {
  projectId: string; work: PrototypeState; originalEntry?: string; path: string; disabled: boolean; onSelect: (path:string)=>void; onClose: ()=>void
}) {
  const {t}=useI18n()
  const [notice,setNotice]=useState('')
  const project=useProjectStore(state=>state.projects.find(item=>item.id===projectId)??(state.activeProject?.id===projectId?state.activeProject:null))
  useEffect(()=>{if(!project)void useProjectStore.getState().fetchProjects()},[projectId,Boolean(project)])
  let sourceRoot=work.source_root
  if(!sourceRoot&&originalEntry&&work.path){
    let entry=originalEntry.replace(/\\/g,'/')
    if(!/^(?:[A-Za-z]:\/|\/)/.test(entry)&&project?.path){
      if(entry.startsWith('.workstep/')&&project.follow_project!==true){
        entry=project.data_path?project.data_path.replace(/[\\/]+$/,'')+'/'+entry.slice('.workstep/'.length):''
      }else entry=project.path.replace(/[\\/]+$/,'')+'/'+entry.replace(/^\.\//,'')
    }
    const relative=work.path.replace(/\\/g,'/')
    if(/^(?:[A-Za-z]:\/|\/)/.test(entry)&&entry.endsWith('/'+relative))sourceRoot=entry.slice(0,-relative.length).replace(/\/$/,'')||'/'
  }
  const directory = path.slice(0,path.lastIndexOf('/')+1)
  const sourceDirectory=sourceRoot?(directory?sourceRoot.replace(/[\\/]+$/, '')+'/'+directory.replace(/\/$/, ''):sourceRoot):undefined
  const files = work.files.filter(file=>file.startsWith(directory)).map(file=>file.slice(directory.length))
  const documents = new Set(work.documents.map(doc=>doc.path))
  return <ResizablePanel className="prototype-tree" minWidth={300} minHeight={180} dragHandleSelector=".git-diff-tree-toolbar">
    <GitDiffFileTree key={directory} files={files} path={path.slice(directory.length)} disabled={disabled}
      isFileDisabled={file=>!documents.has(directory+file)} draggableHeader
      headerActions={<OpenLocationButton activeProject={sourceDirectory?project:null} directoryPath={sourceDirectory} showInlineNotice={false} onNoticeChange={setNotice} t={t}/>}
      onSelect={file=>{onSelect(directory+file);onClose()}}/>
    {(notice||(project&&!sourceDirectory))&&<span className="prototype-files-notice" role="status">{notice||t('prototype.directoryUnavailable')}</span>}
  </ResizablePanel>
}
