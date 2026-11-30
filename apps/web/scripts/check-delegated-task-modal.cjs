// Real production components, synthetic scoped responses; no application server.
const fs = require('node:fs'), path = require('node:path'), assert = require('node:assert/strict');
const { chromium } = require('../../desktop/node_modules/playwright-core');
const root = path.resolve(__dirname, '..'), output = path.resolve(root, '../../tmp/delegated-task-modal');
(async () => {
 fs.mkdirSync(output, {recursive:true});
 const fixture = path.join(output, 'fixture'); fs.mkdirSync(fixture, {recursive:true});
 const source = file => JSON.stringify(path.join(root, 'src', file));
 fs.writeFileSync(path.join(fixture, 'index.html'), '<html><meta name="viewport" content="width=device-width,initial-scale=1"><div id="root"></div><script type="module" src="./fixture.tsx"></script></html>');
 fs.writeFileSync(path.join(fixture, 'fixture.tsx'), `
 import React from 'react'; import {createRoot} from 'react-dom/client';
 import {MemoryRouter,useLocation} from 'react-router-dom';
 import {I18nProvider} from ${source('i18n/index.tsx')};
 import {useProjectStore} from ${source('stores/projectStore.ts')};
 import Timeline from ${source('components/digital-person/DigitalPersonDelegationTimeline.tsx')};
 import Activity from ${source('components/digital-person/DigitalPersonActivity.tsx')};
 import Drawer from ${source('components/digital-person/DigitalPersonActivityDrawer.tsx')};
 import MarkdownContent from ${source('components/MarkdownContent.tsx')};
 import ${source('index.css')}; import ${source('mobile.css')}; import ${source('components/digital-person/DigitalPersonHome.css')};
 const home={id:'home',name:'数字中枢',path:'/demo/home',steps:{nodes:[]},workflows:[]};
 const target={id:'target',name:'演示项目',path:'/demo/target',steps:{nodes:[]},workflows:[{id:'flow',name:'演示流程'}]};
 useProjectStore.setState({activeProject:home,projects:[home,target]});
 const items=['running','succeeded','missing','forbidden',...Array(20).fill('succeeded')].map((status,i)=>({id:String(i),project_id:'target',task_id:i<4?status:i===4?'vanished':'task'+i,session_id:'',title:'委派任务 '+status,instruction:'演示需求',status,created_at:'2026-11-30T09:00:00+08:00'}));
 function App(){window.route=useLocation().pathname+useLocation().search;window.active=useProjectStore(s=>s.activeProject?.id);return <div className="digital-home"><Drawer available onOpen={()=>{}}><aside className="digital-home-context"><Timeline items={items} viewedResults={{}} loading={false} pageError={false} canLoadMore={false} onLoadMore={()=>{}} onOpen={()=>{window.conversation=true}}/></aside></Drawer><div className="fixture-activity"><Activity/></div><div className="fixture-message"><MarkdownContent projectId="target" content="[打开任务详情](workstep-task://open?project_id=target&task_id=succeeded)"/></div></div>}
 createRoot(document.getElementById('root')).render(<MemoryRouter initialEntries={['/companion?tab=activity']}><I18nProvider><App/></I18nProvider></MemoryRouter>);
 `);
 // Resolve dependencies relative to the Web app even though fixture files live under tmp.
 const {build}=await import('vite');
 const dist=path.join(output,'browser');
 await build({root:fixture,configFile:path.join(root,'vite.config.ts'),logLevel:'error',publicDir:false,resolve:{alias:{react:path.join(root,'node_modules/react'),'react-dom':path.join(root,'node_modules/react-dom'),'react-router-dom':path.join(root,'node_modules/react-router-dom')}},build:{minify:false,sourcemap:true,outDir:dist,emptyOutDir:true,rolldownOptions:{input:path.join(fixture,'index.html')}}});
 const htmlPath=path.join(dist,path.relative(root,path.join(fixture,'index.html')).replace(/^(\.\.\/)+/,''));
 const findHtml=dir=>{for(const item of fs.readdirSync(dir,{withFileTypes:true})){const f=path.join(dir,item.name);if(item.isDirectory()){const hit=findHtml(f);if(hit)return hit}else if(item.name==='index.html')return f}};
 const html=fs.readFileSync(findHtml(dist));
 const browser=await chromium.launch({channel:'chrome',headless:true}); const results=[];
 try { for(const [width,height] of [[320,568],[390,844],[1023,900],[844,390],[1024,900],[1440,900]]) {
  const page=await browser.newPage({viewport:{width,height},hasTouch:width<=1023}), errors=[], requests=[];
  page.setDefaultTimeout(10000);
  page.on('pageerror',e=>errors.push(e.stack));
  await page.route('**/*',async route=>{
   const url=new URL(route.request().url()), p=url.pathname; requests.push(p+url.search);
   if(p.startsWith('/assets/')){const file=path.join(dist,p);return route.fulfill({path:file,contentType:p.endsWith('.js')?'text/javascript':p.endsWith('.css')?'text/css':undefined})}
   if(!p.startsWith('/api/'))return route.fulfill({body:html,contentType:'text/html'});
   if(p==='/api/task/vanished'&&requests.filter(r=>r.startsWith('/api/task/vanished?')).length>1)return route.fulfill({status:404,json:{detail:'任务已删除'}});
   if(p==='/api/task/missing'||p==='/api/task/forbidden')return route.fulfill({status:p.endsWith('missing')?404:403,json:{detail:p.endsWith('missing')?'任务已删除':'无权访问任务'}});
   if(/^\/api\/task\/[^/]+$/.test(p))return route.fulfill({json:{id:p.split('/').at(-1),title:'任务明细演示',description:'委派任务说明',workflow_id:'flow',status:p.endsWith('running')?'running':'completed',created_at:'2026-11-30T09:00:00Z',updated_at:'2026-11-30T09:01:00Z',steps:[],current_step:0}});
   if(p.endsWith('/discussion-groups'))return route.fulfill({json:[]});
   if(p.endsWith('/coordinator-config'))return route.fulfill({json:{configured:{},resolved:{engine:'pydantic_ai'},available_engines:[],models:[]}});
   if(p.endsWith('/workflow'))return route.fulfill({json:{workflow:{nodes:[],connections:[]},source:{nodes:[]},editable:true,revision:'demo',has_overrides:false}});
   if(p==='/api/digital-person/activity/records')return route.fulfill({json:{checking:false,run_total:0,runs:[],delegation_total:6,delegations:[{id:'activity',task_id:'succeeded',project_id:'target',session_id:'',instruction:'动态委派任务',status:'completed'}]}});
   return route.fulfill({json:{runs:[],messages:[],reviews:[],artifacts:[],files:[],rounds:[],schedules:[],tasks:[],providers:[],engines:[],assistants:[],buttons:[],active_action_ids:[],sessions:[],items:[],configured:{},available_engines:[]}});
  });
  const compact=width<=1023,activate=async locator=>compact?locator.tap():locator.click();
  await page.goto('http://modal.test');
  await page.addStyleTag({content:'.fixture-message{position:fixed;bottom:12px;right:12px}.fixture-activity{z-index:1300;position:fixed;left:12px;bottom:12px;width:280px}@media(min-width:1024px){.digital-home-context{height:500px}}@media(max-width:1023px){.fixture-activity,.fixture-message{display:none}}'});
  if(compact)await page.locator('.digital-home-activity-entry').tap();
  const list=page.locator('[data-activity-scroll="delegations"]');
  await page.locator('.digital-home-work-summary').first().waitFor();
  for(const [index,close] of [[0,'button'],[1,compact?'back':'escape'],[12,'button']]){
   const row=page.locator('.digital-home-work-summary').nth(index);await row.scrollIntoViewIfNeeded();await row.focus();const scroll=await list.evaluate(el=>el.scrollTop);await activate(row);
   const dialog=page.locator('.task-detail-window');await dialog.locator('.task-detail-header-close').waitFor();
   assert.match(await dialog.innerText(),/任务明细演示/);
   const badge=dialog.locator('.task-detail-header-badge[data-status]');
   if(index===0){assert.match(await badge.innerText(),/进行中/);assert.equal(await badge.locator('.task-status-spinner').count(),1)}
   else {assert.match(await badge.innerText(),/完成/);assert.equal(await badge.locator('.task-status-spinner').count(),0)}
   assert.equal(await page.evaluate(()=>window.route),'/companion?tab=activity');assert.equal(await page.evaluate(()=>window.active),'home');
   await dialog.evaluate(async el=>{await Promise.allSettled(el.getAnimations().map(a=>a.finished))});
   const b=await dialog.boundingBox();assert.ok(b.x>=0&&b.y>=0&&b.x+b.width<=width+.5&&b.y+b.height<=height+.5,JSON.stringify(b));
   assert.equal(await dialog.locator('.task-detail-resize-handle').count(),compact?0:8);
   assert.equal(await dialog.getAttribute('role'),'dialog');assert.equal(await dialog.getAttribute('aria-modal'),'true');assert.ok(await dialog.getAttribute('aria-label'));
   const closeButton=dialog.locator('.task-detail-header-close');const buttonBounds=await closeButton.boundingBox();assert.ok(buttonBounds.x>=0&&buttonBounds.x+buttonBounds.width<=width);
   await closeButton.focus();await page.keyboard.press('Tab');assert.equal(await dialog.evaluate(el=>el.contains(document.activeElement)),true);
   if(compact)assert.equal(await dialog.evaluate(el=>el.scrollWidth>el.clientWidth),false);
   if(index<2)await page.screenshot({path:path.join(output,`${width}-${height}-${index===0?'running':'completed'}.png`)});
   if(close==='back')await page.evaluate(()=>history.back());else if(close==='escape')await page.keyboard.press('Escape');else await activate(closeButton);
   await dialog.waitFor({state:'detached'});await page.waitForTimeout(40);
   assert.equal(await row.evaluate(el=>el===document.activeElement),true);assert.equal(await list.evaluate(el=>el.scrollTop),scroll);
   if(index===12)assert.ok(scroll>0,'long list must really scroll');
   if(compact)assert.equal(await page.locator('.digital-home-activity-dialog').count(),1);
  }
  for(const index of [2,3]){await activate(page.locator('.digital-home-work-summary').nth(index));await page.locator('.digital-home-work-task [role="alert"]').last().waitFor();assert.equal(await page.locator('.task-detail-window').count(),0)}
  await activate(page.locator('.digital-home-work-summary').nth(4));await page.locator('.task-detail-back').waitFor();await activate(page.locator('.task-detail-back'));await page.locator('.task-detail-window').waitFor({state:'detached'});await page.waitForTimeout(40);
  if(compact){await page.locator('.digital-home-activity-close').tap();await page.waitForTimeout(40);await page.addStyleTag({content:'.fixture-activity{display:block}'});}
  await activate(page.locator('.digital-person-activity-open'));await page.locator('.task-detail-header-close').waitFor();
  if(compact)await page.locator('.task-detail-header-close').tap();else await page.locator('.desktop-task-backdrop').click({position:{x:1,y:1}});
  await page.locator('.task-detail-window').waitFor({state:'detached'});await page.waitForTimeout(40);
  if(!compact){await page.locator('.fixture-message .markdown-task-link').click();await page.locator('.task-detail-header-close').waitFor();await page.keyboard.press('Escape');await page.locator('.task-detail-window').waitFor({state:'detached'});}
  assert.equal(await page.evaluate(()=>window.route),'/companion?tab=activity');assert.deepEqual(errors,[]);
  assert.ok(requests.some(url=>url.includes('/task/running?project_id=target')));
  results.push({width,height,viewportBounded:true,states:['running','completed','missing','forbidden','vanished'],close:compact?['touch','Back']:['Escape','button','backdrop'],focusRestored:true,listScrollPreserved:true,activityDialog:true,errors});await page.close();
 }} finally {await browser.close()}
 fs.writeFileSync(path.join(output,'results.json'),JSON.stringify(results,null,2));console.log(JSON.stringify(results));
})().catch(e=>{console.error(e);process.exitCode=1});
