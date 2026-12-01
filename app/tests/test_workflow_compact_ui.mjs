import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';
import test from 'node:test';
const read=name=>readFileSync(new URL('../static/'+name,import.meta.url),'utf8');
const escape=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

function draftUI(draft='',extra={}){
  const source=read('assist.js'),calls=[];
  const run={id:'draft-1',capability:'draft',status:'done',result:{},...extra};
  const context={A:{project:{id:'p',draft},runs:[run],dirty:false,busy:false},
    apply:el=>calls.push(['apply',el.dataset]),openPreview:el=>calls.push(['preview',el.dataset])};
  runInNewContext(source.slice(source.indexOf('  function canApply('),source.indexOf('  function canChooseRecommendation('))+
    source.slice(source.indexOf('  function continueDraft('),source.indexOf('  function openCollected(')),context);
  return {context,calls};
}
test('first draft continues to editing in one explicit action; existing human text still requires preview',()=>{
  const first=draftUI();first.context.previewLatest();
  assert.equal(first.calls.length,1);assert.equal(first.calls[0][0],'apply');
  assert.equal(first.calls[0][1].firstDraft,'true');
  const existing=draftUI('人工改过的正文');existing.context.previewLatest();
  assert.equal(existing.calls[0][0],'preview');assert.equal(existing.context.A.project.draft,'人工改过的正文');
});
test('first-draft shortcut never applies dirty, stale, failed or already-applied suggestions',()=>{
  for(const fields of [{stale:true},{source_stale:true},{status:'failed'},{applied:true}]){
    const ui=draftUI('',fields);ui.context.continueDraft({dataset:{run:'draft-1'}});
    assert.ok(ui.calls.every(([action])=>action!=='apply'));
  }
  const ui=draftUI();ui.context.A.dirty=true;ui.context.continueDraft({dataset:{run:'draft-1'}});
  assert.ok(ui.calls.every(([action])=>action!=='apply'));
});
test('first-draft application requests editing through the destination route; replacements only focus the draft',async()=>{
  for(const firstDraft of [true,false]){
    const {context}=draftUI(firstDraft?'':'已有工作稿'),calls=[];
    Object.assign(context,{render(){},host:()=>({}),toast(){},document:{getElementById:()=>null},
      Studio:{assistMutate:async body=>calls.push(['save',body]),focusDraft:options=>calls.push(['focus',options])}});
    const source=read('assist.js');
    runInNewContext(source.slice(source.indexOf('  async function apply('),source.indexOf('  function scopeChange(')),context);
    await context.apply({dataset:{run:'draft-1',firstDraft:String(firstDraft)}});
    assert.equal(calls[0][0],'save');assert.equal(calls[0][1].action,'apply_generation');
    assert.equal(calls[1][0],'focus');assert.equal(calls[1][1]?.edit,firstDraft?true:undefined);
    assert.equal(context.A.busy,false);
  }
});

function reviewUI(){
  const calls=[],storage=new Map(),host={};
  const context={esc:escape,sessionStorage:{getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)},
    URLSearchParams,location:{hash:'#/marketing/B1'},parse:()=>({extra:new URLSearchParams()}),
    state:{mktData:{code:'B1',groups:[]},bookCache:{}},document:{getElementById:id=>id==='mktBody'?host:null,querySelectorAll:()=>[]},
    mktRender(){},mktFlags:()=>({}),mktServerGroups:()=>[],toast(){},
    api:async url=>url.startsWith('/api/marketing/source-review?')?{
      asset_id:new URL('http://local'+url).searchParams.get('asset_id'),legacy_id:'keyword',revision:'rev-1',status:'review',
      text:'待核对的归纳',segments:[],pending_segments:[],can_proceed:true}:{blocked_items:[]},
    jget:async()=>({marketing_rows:[]}),post:async(url,body)=>calls.push({url,body})};
  context.window=context;runInNewContext(read('marketing-review.js'),context);
  return {ui:context.MarketingReview,context,calls};
}
test('saving one material advances immediately but does not approve the next material',async()=>{
  const {ui,calls}=reviewUI();
  ui.blocked('B1',{blocked_items:[{asset_id:'a',legacy_id:'a'},{asset_id:'b',legacy_id:'b'}]},'');
  await ui.start();ui.check(true);await ui.review('approved');
  const html=ui.panel('B1');assert.match(html,/资料 2 \/ 2/);assert.match(html,/上一条已确认可用/);
  assert.match(html,/id="marketingMaterialSave"[^>]* disabled/);
  assert.equal(calls.length,1);assert.equal(calls[0].body.id,'a');
  await ui.review('approved');assert.equal(calls.length,1);
  ui.check(true);await ui.review('approved');assert.equal(calls.length,2);
  assert.match(ui.panel('B1'),/本轮核对结束/);assert.match(ui.panel('B1'),/已确认 2 条/);
});
test('failed material save stays on the same item and clears approval consent',async()=>{
  const {ui,context,calls}=reviewUI();
  ui.blocked('B1',{blocked_items:[{asset_id:'a',legacy_id:'a'},{asset_id:'b',legacy_id:'b'}]},'');
  await ui.start();context.post=async()=>{calls.push('failed');throw Error('版本已更新');};
  ui.check(true);await ui.review('approved');
  assert.match(ui.panel('B1'),/资料 1 \/ 2/);assert.match(ui.panel('B1'),/版本已更新/);
  await ui.review('approved');assert.equal(calls.length,1);
});
