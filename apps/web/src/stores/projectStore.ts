import { create } from 'zustand'
import { projectApi, remoteProjectApi, workflowApi, type Project, type WorkflowDetail } from '../api/client'
import { zhCNT } from '../i18n'
import { useGatewaySessionStore } from './gatewaySessionStore'

const hasWhitespace = (s: string) => /\s/.test(s)

interface ProjectState {
  projects: Project[]
  activeProject: Project | null
  activeWorkflowId: string | null
  loading: boolean
  loadError: string | null
  remoteLoadErrors: Record<string, string | undefined>
  workflowLoadError: string | null
  canvasDirty: boolean
  /** Local per-project running state, updated incrementally from WS events. */
  projectRunningState: Record<string, boolean>

  fetchProjects: () => Promise<void>
  refreshProjects: () => void
  fetchRemoteProject: (projectId: string) => Promise<void>
  applyRemoteProject: (project: Project) => void
  setActiveProject: (p: Project | null) => void
  setActiveWorkflow: (id: string | null) => void
  setCanvasDirty: (d: boolean) => void
  setProjectRunning: (projectId: string, running: boolean) => void
  initProject: (path: string, name?: string, followProject?: boolean, gitUrl?: string, cloneId?: string) => Promise<Project>
  addRemoteProject: (shareString: string) => Promise<Project>
  renameProject: (path: string, name: string) => Promise<void>
  deleteProject: (projectId: string) => Promise<Project | null>
  createWorkflow: (projectId: string, name: string, templateId?: string, steps?: any) => Promise<WorkflowDetail>
  deleteWorkflow: (id: string, projectId: string) => Promise<void>
  restoreWorkflow: (id: string, projectId: string) => Promise<void>
  reorderProjects: (orderedIds: string[]) => Promise<void>
  reorderWorkflows: (projectId: string, orderedIds: string[]) => Promise<void>
  renameWorkflow: (id: string, projectId: string, name: string) => Promise<WorkflowDetail>
  saveSteps: (projectId: string, steps: any) => Promise<void>
}

let fetchProjectsInFlight: Promise<void> | null = null
let pendingProjectRefresh = false
let remoteRevision = 0
const remoteSnapshots = new Map<string, { project: Project; revision: number }>()
const remoteLoads = new Map<string, Promise<void>>()

export const useProjectStore = create<ProjectState>((set, get) => ({
  projects: [],
  activeProject: null,
  activeWorkflowId: null,
  loading: false,
  loadError: null,
  remoteLoadErrors: {},
  workflowLoadError: null,
  canvasDirty: false,
  projectRunningState: {},

  fetchProjects: () => {
    if (fetchProjectsInFlight) return fetchProjectsInFlight
    set({ loading: true, loadError: null })
    fetchProjectsInFlight = (async () => {
      const revision = remoteRevision
      try {
        const response = await projectApi.list()
        const projects = response.projects.map(project => {
          const snapshot = remoteSnapshots.get(project.id)
          return project.type === 'remote' && snapshot && snapshot.revision > revision ? snapshot.project : project
        })
        set((state) => {
          let activeProject = null
          if (state.activeProject) {
            const found = projects.find((p) => p.id === state.activeProject!.id)
            if (found) {
              // If the user has selected a non-default workflow, preserve the
              // frontend-loaded steps (set by setActiveWorkflow) to avoid
              // overwriting with the backend's default workflow steps.
              const defaultWf = found.workflows?.find((w) => w.is_default) || found.workflows?.[0]
              const isNonDefault = state.activeWorkflowId && defaultWf && state.activeWorkflowId !== defaultWf.id
              activeProject = isNonDefault || state.canvasDirty || found.steps === undefined
                ? { ...found, steps: state.activeProject!.steps }
                : found
            } else {
              activeProject = state.activeProject
            }
          }
          const boundProjectId = useGatewaySessionStore.getState().session?.host_project_id
          if (boundProjectId && activeProject?.id !== boundProjectId) {
            activeProject = projects.find(p => p.id === boundProjectId) ?? null
          }
          if (!boundProjectId && !activeProject) {
            activeProject = projects.find(p => p.type !== 'remote' && p.is_default_workspace) ?? null
          }
          const defaultWorkflow = activeProject?.workflows?.find(w => w.is_default)
            ?? activeProject?.workflows?.[0]
          return { projects, activeProject, loading: false, loadError: null,
            ...((boundProjectId && state.activeProject?.id !== boundProjectId)
              || (!state.activeWorkflowId && activeProject?.type === 'remote' && defaultWorkflow)
              ? { activeWorkflowId: defaultWorkflow?.id ?? null } : {}) }
        })
      } catch (error) {
        set({ loading: false, loadError: error instanceof Error ? error.message : zhCNT('layout.projectLoadFailed') })
      } finally {
        fetchProjectsInFlight = null
        if (pendingProjectRefresh) {
          pendingProjectRefresh = false
          void get().fetchProjects()
        }
      }
    })()
    return fetchProjectsInFlight
  },

  refreshProjects: () => {
    if (fetchProjectsInFlight) pendingProjectRefresh = true
    else void get().fetchProjects()
  },

  applyRemoteProject: (project) => {
    const bound = useGatewaySessionStore.getState().session?.host_project_id
    if (project.type !== 'remote' || (bound && bound !== project.id)) return
    remoteSnapshots.set(project.id, { project, revision: ++remoteRevision })
    set(state => {
      const selected = state.activeProject?.id === project.id
      const defaultWorkflow = project.workflows?.find(w => w.is_default) ?? project.workflows?.[0]
      const preserveSteps = state.canvasDirty || (state.activeWorkflowId && defaultWorkflow
        && state.activeWorkflowId !== defaultWorkflow.id)
      return {
        projects: state.projects.map(p => p.id === project.id ? project : p),
        remoteLoadErrors: { ...state.remoteLoadErrors, [project.id]: undefined },
        ...(selected ? {
          activeProject: preserveSteps ? { ...project, steps: state.activeProject!.steps } : project,
          activeWorkflowId: state.activeWorkflowId ?? defaultWorkflow?.id ?? null,
        } : {}),
      }
    })
  },

  fetchRemoteProject: (projectId) => {
    const pending = remoteLoads.get(projectId)
    if (pending) return pending
    const revision = remoteRevision
    set(state => ({ remoteLoadErrors: { ...state.remoteLoadErrors, [projectId]: undefined } }))
    const loading = (async () => {
      try {
        const project = await remoteProjectApi.summary(projectId)
        if (project.id !== projectId || project.type !== 'remote') throw new Error('Remote project response does not match request')
        if ((remoteSnapshots.get(projectId)?.revision ?? 0) <= revision) get().applyRemoteProject(project)
      } catch (error) {
        if ((remoteSnapshots.get(projectId)?.revision ?? 0) <= revision) {
          set(state => ({ remoteLoadErrors: { ...state.remoteLoadErrors,
            [projectId]: error instanceof Error ? error.message : zhCNT('layout.projectLoadFailed') } }))
        }
      } finally { remoteLoads.delete(projectId) }
    })()
    remoteLoads.set(projectId, loading)
    return loading
  },

  setActiveProject: (p) => {
    if (p && !useGatewaySessionStore.getState().selectProject(p.id)) return
    const prev = get().activeProject
    set({ activeProject: p && prev?.id === p.id && (p.steps === undefined || get().canvasDirty)
      ? { ...p, steps: prev.steps } : p,
      ...(p?.id !== prev?.id ? { workflowLoadError: null } : {}) })
    // Auto-select default workflow when switching projects
    if (p && p.id !== prev?.id) {
      const defaultWf = p.workflows?.find(w => w.is_default) || p.workflows?.[0]
      set({ activeWorkflowId: defaultWf?.id || null })
    }
    if (!p) set({ activeWorkflowId: null })
  },

  setCanvasDirty: (d) => set({ canvasDirty: d }),

  setProjectRunning: (projectId, running) => {
    set((s) => ({
      projectRunningState: { ...s.projectRunningState, [projectId]: running },
    }))
  },

  restoreWorkflow: async (id: string, projectId: string) => {
    await workflowApi.restore(id, projectId)
    const { activeProject } = get()
    if (activeProject && activeProject.id === projectId) {
      const updated = {
        ...activeProject,
        workflows: (activeProject.workflows || []).map((w: any) =>
          w.id === id ? { ...w, deleted: false } : w
        ),
      }
      set({ activeProject: updated })
      set((s) => ({
        projects: s.projects.map((p: any) => p.id === projectId ? updated : p),
      }))
    }
  },

  reorderProjects: async (orderedIds: string[]) => {
    const { projects } = get()
    const orderMap = new Map(orderedIds.map((id, index) => [id, index]))
    const sorted = [...projects].sort((a, b) =>
      (orderMap.get(a.id) ?? Number.MAX_SAFE_INTEGER) - (orderMap.get(b.id) ?? Number.MAX_SAFE_INTEGER)
    )
    set({ projects: sorted })
    try {
      await projectApi.reorder(orderedIds)
    } catch {
      await get().fetchProjects()
    }
  },

  reorderWorkflows: async (projectId: string, orderedIds: string[]) => {
    const { projects, activeProject } = get()
    const target = projects.find((p) => p.id === projectId)
    if (!target) return
    const orderMap = new Map(orderedIds.map((id, index) => [id, index]))
    const workflows = [...(target.workflows || [])].sort((a, b) =>
      (orderMap.get(a.id) ?? Number.MAX_SAFE_INTEGER) - (orderMap.get(b.id) ?? Number.MAX_SAFE_INTEGER)
    )
    const updated = { ...target, workflows }
    set((s) => ({
      projects: s.projects.map((p) => (p.id === projectId ? updated : p)),
    }))
    if (activeProject?.id === projectId) set({ activeProject: updated })
    try {
      await workflowApi.reorder(projectId, orderedIds)
    } catch {
      await get().fetchProjects()
    }
  },

  renameWorkflow: async (id: string, projectId: string, name: string) => {
    if (hasWhitespace(name)) throw new Error(zhCNT('taskList.workflowNameWhitespace'))
    const wf = await workflowApi.update(id, projectId, name)
    const { activeProject } = get()
    if (activeProject?.id === projectId) {
      const updated = {
        ...activeProject,
        workflows: (activeProject.workflows || []).map((w: any) =>
          w.id === id ? { ...w, name: wf.name } : w
        ),
      }
      set({ activeProject: updated })
      set((s) => ({
        projects: s.projects.map((p: any) => p.id === projectId ? updated : p),
      }))
    }
    return wf
  },

  setActiveWorkflow: async (id) => {
    const previous = get()
    if (id === previous.activeWorkflowId && previous.activeProject?.steps !== undefined) return
    set({ activeWorkflowId: id, workflowLoadError: null,
      ...(id !== previous.activeWorkflowId && previous.activeProject
        ? { activeProject: { ...previous.activeProject, steps: undefined } } : {}) })
    if (id) {
      const { activeProject } = get()
      if (activeProject?.id) {
        try {
          const wf = await workflowApi.get(id, activeProject.id)
          set((s) => s.activeProject?.id === activeProject.id && s.activeWorkflowId === id
            && (!s.canvasDirty || s.activeProject.steps === undefined)
            ? { activeProject: { ...s.activeProject, steps: wf.steps } }
            : {})
        } catch (e) {
          if (get().activeProject?.id === activeProject.id && get().activeWorkflowId === id) {
            set({ workflowLoadError: e instanceof Error ? e.message : zhCNT('flow.networkError') })
          }
        }
      }
    }
  },

  initProject: async (path, name, followProject = true, gitUrl, cloneId) => {
    if (name && hasWhitespace(name)) throw new Error(zhCNT('taskList.projectNameWhitespace'))
    const proj = await projectApi.init(path, name, followProject, gitUrl, cloneId)
    set((s) => ({
      projects: s.projects.some((p) => p.id === proj.id)
        ? s.projects.map((p) => p.id === proj.id ? proj : p)
        : [...s.projects, proj],
    }))
    return proj
  },

  addRemoteProject: async (shareString) => {
    const project = await remoteProjectApi.add(shareString.trim())
    set((state) => ({
      projects: [...state.projects.filter((item) => item.id !== project.id), project],
    }))
    return project
  },

  renameProject: async (path, name) => {
    if (hasWhitespace(name)) throw new Error(zhCNT('taskList.projectNameWhitespace'))
    await projectApi.rename(path, name)
    set((s) => ({
      projects: s.projects.map((p) =>
        p.path === path ? { ...p, name } : p,
      ),
      activeProject: s.activeProject?.path === path ? { ...s.activeProject, name } : s.activeProject,
    }))
  },

  deleteProject: async (projectId) => {
    await projectApi.delete(projectId)
    const { projects, activeProject } = get()
    const remaining = projects.filter((project) => project.id !== projectId)
    if (activeProject?.id !== projectId) {
      set({ projects: remaining })
      return activeProject
    }

    const next = remaining.find(project => project.type !== 'remote' && project.is_default_workspace) ?? remaining[0] ?? null
    const defaultWorkflow = next?.workflows?.find((workflow) => workflow.is_default)
      ?? next?.workflows?.[0]
    set({
      projects: remaining,
      activeProject: next,
      activeWorkflowId: defaultWorkflow?.id ?? null,
      canvasDirty: false,
    })
    return next
  },

  createWorkflow: async (projectId, name, templateId, steps) => {
    if (hasWhitespace(name)) throw new Error(zhCNT('taskList.workflowNameWhitespace'))
    const wf = await workflowApi.create(projectId, name, steps, templateId)
    const { activeProject } = get()
    if (activeProject && activeProject.id === projectId) {
      const summary = {
        id: wf.id,
        name: wf.name,
        is_default: wf.is_default,
        nodeCount: (wf.steps?.nodes || wf.steps?.steps || []).length,
      }
      const updated = {
        ...activeProject,
        workflows: [...(activeProject.workflows || []), summary],
      }
      set({ activeProject: updated })
      set((s) => ({
        projects: s.projects.map(p => p.id === projectId ? updated : p),
      }))
    }
    return wf
  },

  deleteWorkflow: async (id, projectId) => {
    const res = await workflowApi.delete(id, projectId)
    const { activeProject, activeWorkflowId } = get()
    if (activeProject && activeProject.id === projectId) {
      const workflows = res.soft
        // Soft delete → keep the row, mark as deleted (recycle bin)
        ? (activeProject.workflows || []).map(w => w.id === id ? { ...w, deleted: true } : w)
        // Hard delete → remove permanently
        : (activeProject.workflows || []).filter(w => w.id !== id)
      const updated = { ...activeProject, workflows }
      set({ activeProject: updated })
      set((s) => ({
        projects: s.projects.map(p => p.id === projectId ? updated : p),
      }))
      // If deleted the active workflow, switch to default
      if (activeWorkflowId === id) {
        const defaultWf = updated.workflows.find(w => w.is_default && !w.deleted) || updated.workflows.find(w => !w.deleted)
        set({ activeWorkflowId: defaultWf?.id || null })
      }
    }
  },

  saveSteps: async (projectId, steps) => {
    const { activeWorkflowId } = get()
    await projectApi.saveSteps(projectId, steps, activeWorkflowId || undefined)
    const { activeProject } = get()
    if (activeProject && activeProject.id === projectId) {
      set({ activeProject: { ...activeProject, steps }, canvasDirty: false })
    }
  },
}))
