import { installDomEnvironment } from './helpers/domEnv'
import assert from 'node:assert/strict'
import test from 'node:test'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { I18nProvider, useLocaleStore } from '../src/i18n'
import TaskManualStartControls, { TaskManualStartProvider } from '../src/components/TaskManualStartControls'
import TaskDetailView from '../src/components/TaskDetailView'
import { taskDisplayStatus } from '../src/utils/taskDisplayStatus'
import { useTaskStore } from '../src/stores/taskStore'

test('manual step controls identify waiting branches, prevent duplicate clicks and allow failure retry', async () => {
  const { window } = installDomEnvironment()
  useLocaleStore.setState({ locale: 'zh-CN' })
  const host = document.body.appendChild(document.createElement('div')), root = createRoot(host)
  const long = '开发实现与主题切换兼容性处理及验收准备'
  let finish: () => void = () => {}, calls: string[] = []
  const start = async (key: string) => { calls.push(key); await new Promise<void>(resolve => { finish = resolve }); throw new Error('启动失败') }
  try {
    await act(async () => root.render(<I18nProvider><TaskManualStartControls
      steps={[{key:'build',label:long},{key:'publish',label:'发布'},{key:'test',label:'测试'}]}
      stepProgress={[{step_key:'build',status:'awaiting_start'}, {step_key:'publish',status:'pending'}, {step_key:'test',status:'awaiting_start'}]}
      onStart={start}/></I18nProvider>))
    const buttons = [...host.querySelectorAll('button')]
    assert.equal(buttons.length, 2)
    assert.equal(host.querySelector('.task-manual-start-name')?.getAttribute('title'), long)
    assert.ok(!host.textContent?.includes('待手动开始'), 'no duplicate status in the compact action row')
    await act(async () => { buttons[0].click(); buttons[0].click() })
    assert.deepEqual(calls, ['build'])
    assert.equal(buttons[0].disabled, true)
    assert.equal(buttons[0].getAttribute('aria-busy'), 'true')
    await act(async () => finish())
    assert.match(host.querySelector('[role=alert]')?.textContent || '', /启动失败/)
    assert.equal(buttons[0].disabled, false)
    await act(async () => buttons[0].click())
    assert.deepEqual(calls, ['build', 'build'])
    await act(async () => finish())
  } finally { await act(async () => root.unmount()); await window.happyDOM.close() }
})

test('read only task details cannot start a step', async () => {
  const { window } = installDomEnvironment()
  const host = document.body.appendChild(document.createElement('div')), root = createRoot(host)
  try {
    await act(async () => root.render(<I18nProvider><TaskManualStartControls
      steps={[{key:'build',label:'开发'}]} stepProgress={[{step_key:'build',status:'awaiting_start'}]}/></I18nProvider>))
    assert.equal(host.querySelectorAll('button').length, 0)
  } finally { await act(async () => root.unmount()); await window.happyDOM.close() }
})

test('task details place step start next to workflow editing and show a static waiting graph status', async () => {
  const { window } = installDomEnvironment()
  useLocaleStore.setState({locale:'zh-CN'})
  const host = document.body.appendChild(document.createElement('div')), root = createRoot(host)
  const step = {key:'build',label:'开发实现',color:'blue',prompt:'',inputs:[],outputs:[]}
  const onStart = async () => {}
  try {
    await act(async () => root.render(<I18nProvider><TaskDetailView {...{
      task:{id:'manual-task',title:'手动任务',status:'waiting',status_reason:'manual_start',steps:[{step_key:'build',status:'awaiting_start'}],created_at:'2026-11-28T00:00:00Z'},
      steps:[step], stepProgress:[{step_key:'build',status:'awaiting_start',visualState:'awaiting_start'}],
      selectedStep:0,onStepClick:()=>{},currentStep:step,activeStep:step,currentStepColor:'blue',activeStepColor:'blue',
      taskCompleted:false,runningSteps:[],executionStepModel:'',sessionIdForStep:()=>null,onViewingPromptChange:()=>{},
      historyMessages:[],liveMessages:{},events:[],content:'',reviews:[],artifacts:[],locale:'zh-CN',durationNowMs:Date.now(),
      workflowTools:<div className="task-workflow-tools"><button>编辑任务流程</button></div>,
      onStartStep:onStart,chatEnabled:false,actionEnabled:false,
    } as any}/></I18nProvider>))
    const toolbar=host.querySelector('.task-step-toolbar')!
    assert.ok(toolbar.querySelector('.task-workflow-tools'))
    assert.ok(toolbar.querySelector('.task-manual-start-item'))
    assert.ok(Boolean(toolbar.compareDocumentPosition(host.querySelector('.task-step-io')!) & window.Node.DOCUMENT_POSITION_FOLLOWING))
    const card=host.querySelector('.task-step-progress-card.is-awaiting_start')!
    assert.match(card.textContent||'',/待手动开始/)
    assert.equal(Boolean(card.querySelector('.is-spinning')),false)
    assert.ok(!toolbar.textContent?.includes('待手动开始'))
  } finally {await act(async()=>root.unmount());await window.happyDOM.close()}
})

test('manual waits round-trip through status events and clear when the step runs', () => {
  const steps=[{step_key:'build',status:'pending'}]
  useTaskStore.setState({tasks:[{id:'manual',status:'running',steps} as any],events:{},liveMessages:{},content:{}})
  const status=(value:string)=>useTaskStore.getState().handleWsEvent({type:'CUSTOM',name:'workstep.status',task_id:'manual',step_key:'build',value:{status:value,step_key:'build'}})
  status('awaiting_start')
  let task=useTaskStore.getState().tasks[0]
  assert.equal(task.status,'waiting')
  assert.equal(task.status_reason,'manual_start')
  assert.equal(taskDisplayStatus(task.status,task.steps,false,task.status_reason).displayStatus,'awaiting_start')
  status('running')
  task=useTaskStore.getState().tasks[0]
  assert.equal(task.status,'running')
  assert.deepEqual(task.pending_confirmations,[])
  assert.equal(task.steps[0].waiting_reason,null)
})


test('composer lists reached manual steps and shares pending starts with the workflow toolbar', async () => {
  const { window } = installDomEnvironment()
  useLocaleStore.setState({locale:'zh-CN'})
  const host = document.body.appendChild(document.createElement('div')), root = createRoot(host)
  const steps = ['开发实现', '界面设计', '移动端兼容性与无障碍检查'].map((label, index) =>
    ({key:String(index),label,color:'blue',prompt:'',inputs:[],outputs:[]}))
  const calls: string[] = []
  const completions = new Map<string, {resolve: () => void; reject: (error: Error) => void}>()
  const props: any = {
    task:{id:'composer-manual',title:'手动任务',status:'waiting',steps:[],created_at:'2026-11-28T00:00:00Z'},
    steps, stepProgress:steps.map(step => ({step_key:step.key,status:'awaiting_start'})),
    selectedStep:0,onStepClick:()=>{},currentStep:steps[0],activeStep:steps[0],currentStepColor:'blue',activeStepColor:'blue',
    taskCompleted:false,runningSteps:[],executionStepModel:'',sessionIdForStep:()=>null,onViewingPromptChange:()=>{},
    historyMessages:[],liveMessages:{},events:[],content:'',reviews:[],artifacts:[],locale:'zh-CN',durationNowMs:Date.now(),
    chatEnabled:true,actionEnabled:false,prompt:'',onPromptChange:()=>{},
    onStartStep:async (key: string) => { calls.push(key); await new Promise<void>((resolve,reject) => completions.set(key,{resolve,reject})) },
  }
  const render = async () => { await act(async () => root.render(<I18nProvider><TaskDetailView {...props}/></I18nProvider>)) }
  const composer = () => host.querySelector('.task-manual-start-controls--composer')
  try {
    await render()
    assert.equal(composer()?.querySelectorAll('button').length,3)
    assert.equal(composer()?.querySelector('.task-manual-start-count')?.textContent,'3')
    assert.equal(composer()?.querySelectorAll('.task-manual-start-name')[2]?.getAttribute('title'),steps[2].label)
    assert.equal(Boolean(host.querySelector('[data-ui=composer]')?.contains(composer()!)),true)
    const first = composer()!.querySelector('button')!
    const toolbarFirst = host.querySelector<HTMLButtonElement>('.task-step-toolbar .task-manual-start-item button')!
    await act(async () => { first.click(); toolbarFirst.click() })
    assert.deepEqual(calls,['0'])
    assert.equal(toolbarFirst.disabled,true)
    assert.equal(first.getAttribute('aria-busy'),'true')
    await act(async () => composer()!.querySelectorAll('button')[1].click())
    assert.deepEqual(calls,['0','1'])
    await act(async () => completions.get('0')!.reject(new Error('启动失败')))
    assert.match(composer()?.querySelector('[role=alert]')?.textContent || '',/启动失败/)
    assert.equal(first.disabled,false)
    await act(async () => first.click())
    assert.deepEqual(calls,['0','1','0'])
    await act(async () => { completions.get('0')!.resolve(); completions.get('1')!.resolve() })
    props.stepProgress[0] = {step_key:'0',status:'running'}
    await render()
    assert.equal(composer()?.querySelectorAll('button').length,2)
    assert.equal(host.querySelectorAll('.task-step-toolbar .task-manual-start-item').length,2)
    for (const width of [320,390,1023]) {
      await act(async () => window.happyDOM.setWindowSize({width,height:844}))
      await render()
      const mobile = () => host.querySelector<HTMLButtonElement>('.mobile-manual-start-entry')
      assert.equal(composer()?.querySelectorAll('button').length,2,'specific starts stay above the message input')
      assert.equal(mobile()?.textContent,'待手动开始','mobile entry contains only its current status')
      assert.equal(mobile()?.querySelectorAll('svg').length,2,'state icon and navigation arrow')
      props.reviews = [{id:'manual-review',step_key:'0',status:'pending',mode:'manual'}]
      props.stepProgress[0] = {step_key:'0',status:'awaiting_review'}
      props.currentStep = steps[1]
      await render()
      assert.equal(mobile()?.nextElementSibling?.classList.contains('mobile-review-entry'),true,'review and manual start entries coexist')
      assert.equal(mobile()?.classList.contains('task-mobile-status-entry'),true)
      assert.equal(host.querySelector('.mobile-review-entry')?.classList.contains('task-mobile-status-entry'),true,'both states use the same component')
      const tabs = host.querySelector('.mobile-detail-tabs')!
      assert.equal(tabs.nextElementSibling === mobile(),true,'status sits directly below mobile tabs')
      assert.equal(Boolean(host.querySelector('.task-detail-content')?.contains(mobile()!)),false,'entry is outside tab content')
      await act(async () => host.querySelector<HTMLButtonElement>('.mobile-review-entry')!.click())
      assert.equal(tabs.querySelector('[aria-selected=true]')?.textContent,'步骤','review navigation is preserved')
      let scrolls = 0
      host.querySelector<HTMLElement>('[data-ui=composer]')!.scrollIntoView = () => { scrolls++ }
      for (const tab of tabs.querySelectorAll<HTMLButtonElement>('[role=tab]')) {
        await act(async () => tab.click())
        assert.equal(Boolean(mobile()),true,'status remains in every tab')
        const previousCalls = calls.length
        await act(async () => { mobile()!.click(); await new Promise(resolve => setTimeout(resolve,20)) })
        assert.equal(tabs.querySelector('[aria-selected=true]')?.textContent,'对话')
        assert.equal(calls.length,previousCalls,'navigation does not start any step')
      }
      assert.equal(scrolls,3,'navigation reveals the composer')
      await act(async () => composer()!.querySelector('button')!.click())
      assert.equal(composer()!.querySelector('button')!.disabled,true)
      await act(async () => completions.get('1')!.resolve())
      assert.equal(composer()!.querySelector('button')!.disabled,false)
      const start = props.onStartStep
      props.onStartStep = undefined
      await render()
      assert.equal(Boolean(mobile()),false,'no entry without start permission')
      props.onStartStep = start
      props.task = {...props.task,status:'stopped'}
      await render()
      assert.equal(Boolean(mobile()),false,'no entry after task stop')
      props.task = {...props.task,status:'waiting'}
      await render()
    }
    await act(async () => window.happyDOM.setWindowSize({width:1440,height:900}))
    await render()
    assert.equal(Boolean(host.querySelector('.mobile-manual-start-entry')),false)
    assert.equal(composer()?.querySelectorAll('button').length,2)
    props.task = {...props.task,status:'stopped'}
    await render()
    assert.equal(Boolean(composer()),false)
    props.task = {...props.task,status:'waiting'}
    props.onStartStep = undefined
    await render()
    assert.equal(Boolean(composer()),false)
    props.onStartStep = async () => {}
    props.stepProgress = steps.map(step => ({step_key:step.key,status:'pending'}))
    await render()
    assert.equal(Boolean(composer()),false)
  } finally { await act(async () => root.unmount()); await window.happyDOM.close() }
})


test('switching tasks clears start state and ignores late results from the previous task', async () => {
  const { window } = installDomEnvironment()
  const host = document.body.appendChild(document.createElement('div')), root = createRoot(host)
  const requests: Array<{resolve: () => void; reject: (reason: Error) => void}> = []
  const start = async () => { await new Promise<void>((resolve,reject) => requests.push({resolve,reject})) }
  const render = async (taskId: string) => { await act(async () => root.render(<I18nProvider>
    <TaskManualStartProvider taskId={taskId} onStart={start}><TaskManualStartControls placement="composer"
      steps={[{key:'build',label:'开发'}]} stepProgress={[{step_key:'build',status:'awaiting_start'}]}
      onStart={start}/></TaskManualStartProvider></I18nProvider>)) }
  try {
    await render('first')
    const button = host.querySelector('button')!
    await act(async () => button.click())
    await render('second')
    assert.equal(host.querySelector('button') === button,true,'task switch preserves DOM nodes')
    assert.equal(button.disabled,false)
    await act(async () => button.click())
    assert.equal(requests.length,2)
    await act(async () => requests[0].reject(new Error('旧任务失败')))
    assert.equal(button.disabled,true,'old request cannot clear the new pending state')
    assert.equal(Boolean(host.querySelector('[role=alert]')),false)
    await act(async () => requests[1].resolve())
    assert.equal(button.disabled,false)
  } finally { await act(async () => root.unmount()); await window.happyDOM.close() }
})
