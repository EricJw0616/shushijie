import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';
import test from 'node:test';

const source=readFileSync(new URL('../static/workspace.js',import.meta.url),'utf8');
const extract=(a,b)=>source.slice(source.indexOf(a),source.indexOf(b,source.indexOf(a)));
function setup(section='materials'){
  const calls={navigation:[],edit:[],scroll:0},timers=[],editor={scrollIntoView(){calls.scroll++;}};
  const ctx={S:{project:{id:'p1',kind:'marketing'},section},ProjectUI:{},location:{hash:'#/campaigns/p1/'+section},
    document:{getElementById:id=>id==='projectDraftEditor'?editor:null},
    openProjectSection:section=>{calls.navigation.push(section);ctx.location.hash='#/campaigns/p1/'+section;},
    setDraftMode:mode=>{calls.edit.push({mode,hash:ctx.location.hash});},setTimeout:callback=>timers.push(callback)};
  runInNewContext(extract('  function focusDraft(', '  function rememberDraftDetails(')+'\nthis.api={focusDraft,finishDraftFocus};',ctx);
  return {ctx,calls,timers,editor,api:ctx.api};
}
test('first-draft editing waits for the results view and route completion before opening a structured editor',()=>{
  const app=setup();app.api.focusDraft({edit:true});
  assert.deepEqual(app.calls.navigation,['results']);assert.equal(app.timers.length,0);assert.equal(app.calls.edit.length,0);
  app.ctx.S.section='results';app.api.finishDraftFocus();assert.equal(app.calls.edit.length,0);
  app.timers.shift()();assert.deepEqual(app.calls.edit,[{mode:'edit',hash:'#/campaigns/p1/results'}]);assert.equal(app.ctx.ProjectUI.draftFocus,null);
});
test('same-view first-draft editing is deferred and consumed once',()=>{
  const app=setup('results');app.api.focusDraft({edit:true});app.api.finishDraftFocus();
  assert.equal(app.timers.length,1);assert.equal(app.calls.navigation.length,0);assert.equal(app.calls.edit.length,0);
  app.timers.shift()();app.api.finishDraftFocus();assert.equal(app.calls.edit.length,1);
});
test('a delayed first-draft action cannot open an editor after another navigation or remount',()=>{
  for(const leave of [app=>{app.ctx.location.hash='#/dashboard';},app=>{app.ctx.S.project={id:'p2'};},app=>{app.ctx.document.getElementById=()=>({});}]){
    const app=setup('results');app.api.focusDraft({edit:true});leave(app);app.timers.shift()();
    assert.equal(app.calls.edit.length,0);assert.equal(app.ctx.ProjectUI.draftFocus,null);
  }
});
test('a records edit shortcut validates its destination and waits without mutating either project',()=>{
  const app=setup(),target='prj-1234567890abcdef',before=JSON.stringify(app.ctx.S.project);
  app.ctx.go=(...args)=>app.calls.navigation.push(args);
  runInNewContext(extract('  function openDraftForEdit(', '  function focusDraft('),app.ctx);
  assert.equal(app.ctx.openDraftForEdit('../settings','marketing'),false);
  assert.equal(app.ctx.openDraftForEdit(target,'unknown'),false);
  assert.equal(app.calls.navigation.length,0);
  assert.equal(app.ctx.openDraftForEdit(target,'marketing'),true);
  assert.deepEqual(app.calls.navigation,[['campaigns',target,'results']]);
  assert.equal(app.ctx.ProjectUI.draftFocus.project,target);assert.equal(app.calls.edit.length,0);
  assert.equal(JSON.stringify(app.ctx.S.project),before);
  app.ctx.S.project={id:target,kind:'marketing'};app.ctx.S.section='results';app.ctx.location.hash=app.ctx.ProjectUI.draftFocus.hash;
  app.api.finishDraftFocus();app.timers.shift()();assert.equal(app.calls.edit.length,1);
});
