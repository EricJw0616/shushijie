import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';
import test from 'node:test';

const source=readFileSync(new URL('../static/workspace.js',import.meta.url),'utf8');
const start=source.indexOf('  async function exportProject('),end=source.indexOf('  function showExportSources(',start);
function setup(kind='editorial'){
  const project={id:'project-a',kind,brief:{marketing_task:'channel',channels:['公众号']},exports:[],draft:'正文'};
  const nodes=new Map([['projectBrief',{}]]),calls={exports:0,downloads:[],copies:[],errors:[]};
  let buttons=[];
  const ctx={S:{project},location:{hash:'#/projects/project-a/results'},CHANNEL_VIEWS:{},ExportCopies:new Map(),
    document:{getElementById:id=>nodes.get(id)||null,querySelector:()=>null},
    e:String,modalX:()=>'',btn:(label,fn,data)=>JSON.stringify({label,fn,data}),
    MarketingScenes:{deliveryInfo:()=>null,workflow:()=>({noun:'正文'})},
    openModal:html=>{calls.html=html;buttons=[];nodes.set('projectExportDownload',{querySelectorAll:()=>buttons});nodes.set('projectExportNotice',{});nodes.set('projectExportSources',{});},
    mutate:async body=>{calls.exports++;calls.body=body;const entry={id:'export-'+calls.exports,mode:body.mode,project_id:project.id,content_kind:kind==='marketing'?'channel_content':undefined};project.exports.push(entry);return {export:entry,text:'冻结正文'};},
    downloadExport:async el=>{calls.downloads.push({id:el.dataset.id,format:el.dataset.format});},
    copyExport:async (el,snapshot)=>{calls.copies.push({id:el.dataset.id,text:snapshot.text});},
    report:error=>calls.errors.push(error.message)};
  runInNewContext(source.slice(start,end)+'\nthis.api={exportProject,commitExport};',ctx);
  function button(operation='download',format='pdf'){
    const node={dataset:{project:project.id,operation,format},disabled:false,isConnected:true};buttons.push(node);return node;
  }
  return {ctx,calls,nodes,button,api:ctx.api};
}
test('opening or closing the format selector neither exports nor changes project state',async()=>{
  const app=setup(),before=JSON.stringify(app.ctx.S.project);
  await app.api.exportProject({dataset:{mode:'approved'}});
  assert.equal(app.calls.exports,0);assert.equal(JSON.stringify(app.ctx.S.project),before);
  assert.match(app.calls.html,/选择下载或复制后/);
  const button=app.button();app.nodes.delete('projectExportDownload');button.isConnected=false;
  await app.api.commitExport(button);assert.equal(app.calls.exports,0);
});
test('the marketing download action opens the chooser without saving or exporting first',async()=>{
  let saves=0,opened=0;
  const ctx={S:{section:'review'},document:{getElementById:()=>({disabled:false,dataset:{action:'export'}})},
    saveCurrent:async()=>{saves++;},exportProject:()=>{opened++;},report:error=>{throw error;}};
  const from=source.indexOf('  async function marketingNext('),to=source.indexOf('  function returnToSourceOrigin(',from);
  runInNewContext(source.slice(from,to)+'\nthis.run=marketingNext;',ctx);
  await ctx.run();assert.equal(opened,1);assert.equal(saves,0);
});
test('explicit format actions freeze once and share the immutable version within the chooser',async()=>{
  const app=setup();await app.api.exportProject({dataset:{mode:'approved'}});
  await app.api.commitExport(app.button());await app.api.commitExport(app.button('download','md'));
  assert.equal(app.calls.exports,1);assert.equal(app.calls.body.mode,'approved');
  assert.deepEqual(app.calls.downloads,[{id:'export-1',format:'pdf'},{id:'export-1',format:'md'}]);
  assert.match(app.nodes.get('projectExportNotice').textContent,/已生成并保留/);
});
test('copying a channel manuscript creates and uses the frozen export instead of the mutable editor',async()=>{
  const app=setup('marketing');await app.api.exportProject({dataset:{mode:'review'}});await app.api.commitExport(app.button('copy'));
  assert.equal(app.calls.exports,1);assert.equal(app.calls.body.mode,'review');
  assert.deepEqual(app.calls.copies,[{id:'export-1',text:'冻结正文'}]);
});
test('a rejected review gate never downloads and a download retry reuses the saved version',async()=>{
  const app=setup(),mutate=app.ctx.mutate;await app.api.exportProject({dataset:{mode:'approved'}});
  app.ctx.mutate=async()=>{throw Error('正文或材料尚未审核');};const button=app.button();
  await app.api.commitExport(button);assert.equal(app.calls.downloads.length,0);assert.equal(app.ctx.S.exportChoice.entry,null);assert.equal(button.disabled,false);
  app.ctx.mutate=mutate;app.ctx.downloadExport=async()=>{throw Error('网络中断');};await app.api.commitExport(button);
  assert.equal(app.calls.exports,1);assert.equal(app.ctx.S.exportChoice.entry.id,'export-1');
  app.ctx.downloadExport=async el=>app.calls.downloads.push(el.dataset.id);await app.api.commitExport(button);
  assert.equal(app.calls.exports,1);assert.deepEqual(app.calls.downloads,['export-1']);
});
test('navigation and stale modal buttons cannot start an export or trigger late downloads',async()=>{
  const app=setup();await app.api.exportProject({dataset:{mode:'approved'}});const button=app.button();
  app.ctx.location.hash='#/dashboard';await app.api.commitExport(button);assert.equal(app.calls.exports,0);
  app.ctx.location.hash=app.ctx.S.exportChoice.hash;
  let finish;app.ctx.mutate=()=>new Promise(resolve=>{finish=resolve;});const pending=app.api.commitExport(button);
  assert.equal(button.disabled,true);app.nodes.delete('projectExportDownload');button.isConnected=false;
  finish({export:{id:'frozen-late'},text:'正文'});await pending;
  assert.equal(app.calls.downloads.length,0);assert.equal(app.ctx.S.exporting,false);
});
