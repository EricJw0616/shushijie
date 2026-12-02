import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';
import test from 'node:test';
const source=readFileSync(new URL('../static/records.js',import.meta.url),'utf8');
const escape=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const first='prj-1111111111111111',second='prj-2222222222222222';
function setup(wide=true){
  const requests=[],stored=new Map(),events={},calls=[];
  let context;
  const node=()=>({attrs:{},dataset:{},style:{},inert:false,isConnected:true,innerHTML:'',hidden:false,
    setAttribute(k,v){this.attrs[k]=v;},getAttribute(k){return this.attrs[k]??null;},removeAttribute(k){delete this.attrs[k];},
    classList:{toggle(){}},querySelectorAll(){return [];},contains(el){return el===this;},getClientRects(){return [{}];},
    focus(){context.document.activeElement=this;},addEventListener(){}});
  const panel=node(),list={...node(),scrollTop:181},main=node(),pageHead=node(),skip=node(),backdrop=node(),sidebar=node(),topbar=node(),body={style:{overflow:'clip'}};
  const host={...node(),querySelector:s=>({'#recordPreview':panel,'#recordResults':list,'.records-main':main,'.page-head':pageHead,'.record-preview-backdrop':backdrop}[s])};
  context={esc:escape,URLSearchParams,location:{hash:'#/records/marketing'},state:{},document:{body,activeElement:body,
    getElementById:id=>id==='projectRecords'?host:null,querySelector:s=>({'.sidebar':sidebar,'.topbar':topbar,'.skip-link':skip}[s])},
    sessionStorage:{getItem:k=>stored.get(k)||null,setItem:(k,v)=>stored.set(k,v)},matchMedia:()=>({matches:wide}),
    addEventListener:(name,fn)=>events[name]=fn,go:(...args)=>calls.push(['go',...args]),
    Studio:{openDraftForEdit:(...args)=>calls.push(['edit',...args])},
    jget:url=>new Promise((resolve,reject)=>requests.push({url,resolve,reject}))};
  context.window=context;
  runInNewContext(source.replace('return {render,search,','return {R,selectPreview,previewStatus,previewContent,previewKeydown,rememberPosition,render,search,'),context);
  const ui=context.ProjectRecords;
  Object.assign(ui.R,{host,kind:'marketing',q:'植物',scene:'公众号',offset:20,items:[
    {id:first,title:'第一项目',kind:'marketing'},{id:second,title:'第二项目',kind:'marketing'}]});
  return {ui,context,requests,calls,stored,events,node,panel,list,main,pageHead,skip,sidebar,topbar,body};
}
function project(id,extra={}){return {id,title:id===first?'第一项目':'第二项目',kind:'marketing',brief:{goal:'真实目标'},items:[],draft:'已保存的正文',draft_asset_ids:[],draft_review:null,...extra};}

test('preview selection reads only one project and rejects an out-of-order response without moving the list',async()=>{
  const app=setup(),a=app.ui.selectPreview(first),b=app.ui.selectPreview(second);
  assert.deepEqual(app.requests.map(x=>x.url),['/api/projects/'+first,'/api/projects/'+second]);
  app.requests[1].resolve({ok:true,project:project(second)});await b;
  app.requests[0].resolve({ok:true,project:project(first)});await a;
  assert.equal(app.ui.R.previewData.id,second);assert.equal(app.ui.R.selectedId,second);
  assert.equal(app.context.location.hash,'#/records/marketing');assert.equal(app.list.scrollTop,181);
  assert.equal(app.ui.R.q,'植物');assert.equal(app.ui.R.offset,20);assert.equal(app.ui.R.scene,'公众号');
  assert.equal(app.calls.length,0);assert.ok(Object.values(app.ui.R.positions).some(p=>p.id===second&&p.scrollTop===181));
});

test('reviewed status requires a saved draft without current reference issues; preview escapes supplied content',()=>{
  const {ui}=setup();
  assert.equal(ui.previewStatus(project(first)).label,'待审核');
  assert.equal(ui.previewStatus(project(first,{draft_review:{id:'review'}})).label,'已审核');
  assert.equal(ui.previewStatus(project(first,{draft_review:{},draft_outdated:true})).label,'引用待核对');
  assert.equal(ui.previewStatus(project(first,{draft_review:{},draft_reference_issues:[{}]})).label,'引用待核对');
  assert.equal(ui.previewStatus(project(first,{draft:'',draft_review:{}})).label,'尚无工作稿');
  const html=ui.previewContent(project(first,{title:'<img onerror=evil()>',draft:'<script>evil()</script>'}));
  assert.doesNotMatch(html,/<script>|<img/);assert.match(html,/&lt;script&gt;/);assert.match(html,/已保存内容/);
});
test('detaching a list cannot replace its saved scroll position with a detached node zero',()=>{
  const app=setup();app.ui.R.selectedId=first;app.ui.rememberPosition();
  app.context.document.getElementById=()=>null;app.list.scrollTop=0;app.ui.rememberPosition();
  assert.equal(Object.values(app.ui.R.positions)[0].scrollTop,181);
});
test('saved drafts lead the preview while complete goals remain expandable; empty drafts keep goals visible',()=>{
  const {ui}=setup(),brief={goal:'完整目标'.repeat(400)+'目标末尾',audience:'目标读者全文'};
  const html=ui.previewContent(project(first,{brief,draft:'## 稿件标题\n> 引用正文\n>> 嵌套引用\n保留中间 > 比较符号'}));
  assert.ok(html.indexOf('record-preview-draft')<html.indexOf('record-preview-goal-details'));
  assert.match(html,/<details class="record-preview-goal record-preview-goal-details">/);
  assert.ok(html.includes(brief.goal));assert.ok(html.includes(brief.audience));
  assert.match(html,/稿件标题\n引用正文\n嵌套引用\n保留中间 &gt; 比较符号/);
  const empty=ui.previewContent(project(first,{brief,draft:''}));
  assert.doesNotMatch(empty,/record-preview-goal-details/);
  assert.ok(empty.indexOf('record-preview-goal')<empty.indexOf('record-preview-draft'));
  assert.ok(empty.includes(brief.goal));
});

test('drawer traps keyboard focus, closes with Escape, restores background and ignores late responses',async()=>{
  const app=setup(false),trigger=app.node(),firstControl=app.node(),lastControl=app.node();
  app.panel.querySelectorAll=()=>[firstControl,lastControl];
  const pending=app.ui.selectPreview(first,trigger);
  assert.equal(app.panel.getAttribute('role'),'dialog');assert.equal(app.panel.getAttribute('aria-modal'),'true');
  assert.equal(app.main.inert,true);assert.equal(app.sidebar.inert,true);assert.equal(app.topbar.inert,true);
  assert.equal(app.pageHead.inert,true);assert.equal(app.skip.inert,true);
  assert.equal(app.context.document.activeElement,app.panel);assert.equal(app.body.style.overflow,'hidden');
  const event={key:'Tab',shiftKey:true,preventDefault(){},stopPropagation(){}};
  app.ui.previewKeydown(event);assert.equal(app.context.document.activeElement,lastControl);
  app.ui.previewKeydown({...event,shiftKey:false});assert.equal(app.context.document.activeElement,firstControl);
  app.ui.previewKeydown({...event,key:'Escape'});assert.equal(app.context.document.activeElement,trigger);
  assert.equal(app.panel.hidden,true);assert.equal(app.main.inert,false);assert.equal(app.sidebar.inert,false);assert.equal(app.body.style.overflow,'clip');
  assert.equal(app.pageHead.inert,false);assert.equal(app.skip.inert,false);
  app.requests[0].resolve({ok:true,project:project(first)});await pending;assert.equal(app.ui.R.previewData,null);
});

test('preview failure preserves list state and can retry; an unmounted list cannot receive a response',async()=>{
  const app=setup();let pending=app.ui.selectPreview(first);
  app.requests[0].reject(Error('暂时无法读取'));await pending;
  assert.equal(app.ui.R.previewError,'暂时无法读取');assert.equal(app.list.scrollTop,181);
  pending=app.ui.retryPreview();app.context.document.getElementById=()=>null;
  app.requests[1].resolve({ok:true,project:project(first)});await pending;assert.equal(app.ui.R.previewData,null);
});

test('continue editing uses the explicit editor entry while title and materials preserve their routes',()=>{
  const app=setup(),event={preventDefault(){}};
  assert.equal(app.ui.openPreviewProject(event,{dataset:{id:first,kind:'marketing',section:'results',edit:'true'}}),false);
  assert.deepEqual(app.calls[0],['edit',first,'marketing']);
  app.ui.openPreviewProject(event,{dataset:{id:first,kind:'marketing',section:'sources'}});
  assert.deepEqual(app.calls[1],['go','campaigns',first,'sources']);
  const normal=app.ui.open({metaKey:true},{dataset:{id:first,kind:'marketing'}});assert.equal(normal,true);assert.equal(app.calls.length,2);
});
