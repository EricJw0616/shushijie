import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';
import test from 'node:test';

const source=readFileSync(new URL('../static/app.js',import.meta.url),'utf8');
const moduleSource=source.slice(source.indexOf('const JobQualityReview='),source.indexOf('\nasync function delJob('));
const functionSource=name=>{const start=source.indexOf('function '+name+'(');return source.slice(start,source.indexOf('\n}\n',start)+2);};
const formula='有 1 段公式或特殊字符需对照原书核对';
const item=(overrides={})=>({anchor:'B70-01-P25',page:25,chapter:'第一章',text:'有待核对的 (cid:123) 文字。',status:'pending',revision:'v1',can_verify:true,can_confirm_unchanged:false,has_original_pdf:true,pdf_url:'/api/book/source?code=B70#page=25',preview_url:'/api/book/source-page?code=B70&page=25',source_url:'#/book/B70/text/B70-01-P25',...overrides});
const job=(overrides={})=>({id:'old-job',kind:'upload',book_code:'B70',title:'原文核对',status:'partial',steps:[{key:'audit',status:'partial',detail:formula}],warnings:[formula],quality_review:{pending:1,items:[item()]},...overrides});
const deferred=()=>{let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b;});return {promise,resolve,reject};};
const settle=async()=>{for(let i=0;i<10;i++)await Promise.resolve();};

function setup(initial=job()){
  let current=initial,visible=false,routeCurrent=true;
  const calls=[],recognitions=[],view={innerHTML:''},checked={},confirm={},root={dataset:{},innerHTML:''};
  const context={
    arr:x=>Array.isArray(x)?x:[],num:String,URLSearchParams,
    esc:x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])),
    state:{bookCache:{B70:{old:true}}},capturePageRequest:()=>()=>routeCurrent,
    document:{getElementById:id=>id==='view'?view:!visible?null:id==='jobQualityReview'?root:id==='jobQualityChecked'&&root.innerHTML.includes('id="jobQualityChecked"')?checked:id==='jobQualityConfirm'&&root.innerHTML.includes('id="jobQualityConfirm"')?confirm:null},
    openModal:html=>{visible=true;root.dataset.token=html.match(/data-token="(\d+)"/)[1];root.innerHTML=html;},modalX:()=>'<button>关闭</button>',
    api:async()=>({job:structuredClone(current)}),
    recognize:async()=>{throw Error('暂未取得完整段落，请重试识别或先忽略提醒。');},
    post:async(path,body)=>{if(path.endsWith('/recognize')){recognitions.push(structuredClone(body));return context.recognize(body);}calls.push({path,body:structuredClone(body)});const selected=current.quality_review.items.find(row=>row.anchor===body.anchor);selected.status=body.action;if(body.text)selected.text=body.text;selected.revision='v2';current.quality_review.pending=current.quality_review.items.filter(row=>row.status==='pending').length;return {ok:true,quality_review:structuredClone(current.quality_review)};},
  };
  runInNewContext(moduleSource+'\nthis.review=JobQualityReview;\n'+functionSource('stepIcon')+'\n'+functionSource('renderJob'),context);
  return {context,api:context.review,calls,recognitions,view,root,checked,confirm,open:()=>context.review.open({dataset:{job:'old-job'}}),close:()=>visible=false,navigate:()=>routeCurrent=false,setJob:value=>current=value,render:value=>context.renderJob(view,value)};
}

test('current review replaces only the old formula warning and keeps the historical audit detail',()=>{
  const ui=setup();
  ui.render(job({warnings:[formula,'章节目录需人工检查']}));
  const main=ui.view.innerHTML.split('<details class="job-step-details"')[0];
  assert.match(main,/查看并核对/);
  assert.match(main,/章节目录需人工检查/);
  assert.doesNotMatch(main,new RegExp(formula));
  assert.match(ui.view.innerHTML,/当前有 1 段原文待核对/);
  assert.ok(ui.view.innerHTML.includes(formula),'original processing record remains available');
  ui.render(job({quality_review:{pending:0,items:[item({status:'ignored'})]}}));
  assert.match(ui.view.innerHTML,/查看核对记录/);
  assert.doesNotMatch(ui.view.innerHTML,/banner red job-notice/);
  assert.match(ui.view.innerHTML,/status wait">部分完成/,'historical task status is not rewritten');
  assert.match(ui.view.innerHTML,/<div class="step done">/);
  assert.match(ui.view.innerHTML,/class="det">已处理/);
});

test('single encoding issue uses the precise label and unrelated audit issues stay open',async()=>{
  const ui=setup(job({quality_review:{pending:1,items:[item({issue_label:'文字编码异常'})]}}));
  assert.match(ui.api.summary(job({quality_review:{pending:1,items:[item({issue_label:'文字编码异常'})]}})).html,/文字编码异常 · 1 段待核对/);
  await ui.open();assert.match(ui.root.innerHTML,/文字编码异常/);
  const record=job({quality_review:{pending:0,items:[item({status:'ignored'})]}});
  assert.equal(ui.api.stepHandled(record,{key:'audit',detail:formula+'；章节目录仍需核对'}),false);
  assert.equal(ui.api.stepHandled(record,{key:'audit',detail:formula}),true);
});

test('historical jobs without additive review data keep their existing warnings',()=>{
  const ui=setup();ui.render(job({quality_review:undefined}));
  assert.match(ui.view.innerHTML,new RegExp(formula));
  assert.doesNotMatch(ui.view.innerHTML,/JobQualityReview.open/);
});

test('combined warning and step retain unrelated clauses and the quality prefix',()=>{
  const ui=setup(),other='有 2 段文字没能完整读取，请查看原书';
  for(const joined of ['⚠ 本书质量待复核：'+formula+'；'+other,other+';'+formula,formula+'\n'+other]){
    const record=job({warnings:[joined],steps:[{key:'audit',status:'partial',detail:joined}]});
    const remaining=ui.api.warnings(record).join('');
    assert.ok(remaining.includes(other));assert.ok(!remaining.includes(formula));
    const detail=ui.api.stepDetail(record,joined);assert.ok(detail.includes(other));assert.match(detail,/当前有 1 段原文待核对/);
    if(joined.startsWith('⚠ 本书'))assert.ok(remaining.startsWith('⚠ 本书质量待复核：'));
    ui.render(record);const main=ui.view.innerHTML.split('<details class="job-step-details"')[0];assert.ok(main.includes(other));assert.ok(!main.includes(formula));
  }
});

test('garbled text requires correction and a fresh comparison assent before posting',async()=>{
  const ui=setup();await ui.open();
  assert.match(ui.root.innerHTML,/不能用局部识别文字替换整段原文/);
  assert.doesNotMatch(ui.root.innerHTML,/id="jobQualityText"|id="jobQualityChecked"|cid:123/);
  assert.match(ui.root.innerHTML,/source\?code=B70#page=25/);
  assert.match(ui.root.innerHTML,/source-page\?code=B70&amp;page=25/);
  ui.api.check(true);
  await ui.api.save('confirmed');assert.equal(ui.calls.length,0);
  ui.context.recognize=async()=>({text:'识别出的完整段落。',can_replace:true});await ui.api.recognize();
  assert.match(ui.root.innerHTML,/保存修正并确认/);
  ui.api.edit('已按原版修正的完整段落。');assert.equal(ui.checked.checked,false);
  await ui.api.save('confirmed');assert.equal(ui.calls.length,0);
  ui.api.check(true);assert.equal(ui.confirm.disabled,false);
  await ui.api.save('confirmed');
  assert.deepEqual(ui.calls,[{path:'/api/book/quality-review',body:{code:'B70',anchor:'B70-01-P25',revision:'v1',action:'confirmed',confirmed:true,text:'已按原版修正的完整段落。'}}]);
  assert.match(ui.root.innerHTML,/已由编辑核对确认/);
  assert.doesNotMatch(ui.root.innerHTML,/onclick="JobQualityReview.save/);
  assert.equal(ui.context.state.bookCache.B70,undefined);
});

test('readable text can be confirmed unchanged but only after explicit assent',async()=>{
  const ui=setup(job({quality_review:{pending:1,items:[item({text:'原版中的公式表达式。',can_confirm_unchanged:true})]}}));
  await ui.open();await ui.api.save('confirmed');assert.equal(ui.calls.length,0);
  assert.match(ui.root.innerHTML,/确认原文无误/);
  ui.api.check(true);await ui.api.save('confirmed');
  assert.equal(ui.calls[0].body.confirmed,true);
  assert.ok(!('text' in ui.calls[0].body));
  assert.match(ui.root.innerHTML,/已有成果和草稿未重新生成/);
});

test('ignore does not submit edits or mark the source verified and can be reopened',async()=>{
  const ui=setup();ui.context.recognize=async()=>({text:'识别出的完整段落。',can_replace:true});await ui.open();ui.api.edit('尚未保存的修正');await ui.api.save('ignored');
  assert.deepEqual(ui.calls[0].body,{code:'B70',anchor:'B70-01-P25',revision:'v1',action:'ignored'});
  assert.match(ui.root.innerHTML,/来源限制仍保留/);
  assert.match(ui.root.innerHTML,/恢复待核对/);
  assert.doesNotMatch(ui.root.innerHTML,/id="jobQualityText"/);
  await ui.api.save('pending');assert.equal(ui.calls[1].body.action,'pending');assert.equal(ui.calls[1].body.revision,'v2');
  assert.match(ui.root.innerHTML,/识别这段文字/);
  assert.doesNotMatch(ui.root.innerHTML,/id="jobQualityText"/);
  assert.ok(!ui.root.innerHTML.includes('尚未保存的修正'));
});

test('missing source disables confirmation and keeps a concrete explanation',async()=>{
  const ui=setup(job({quality_review:{pending:1,items:[item({can_verify:false,has_original_pdf:false,pdf_url:'',preview_url:'',blocked_reason:'原始 PDF 不可用，暂不能对照确认。'})]}}));
  await ui.open();ui.api.check(true);await ui.api.save('confirmed');
  assert.equal(ui.calls.length,0);assert.match(ui.root.innerHTML,/原始 PDF 不可用/);
  assert.doesNotMatch(ui.root.innerHTML,/id="jobQualityConfirm"|id="jobQualityText"/);
  await ui.api.save('ignored');assert.equal(ui.calls[0].body.action,'ignored');
});

test('revision conflicts preserve corrections and require fresh assent after loading the new revision',async()=>{
  const ui=setup(job({quality_review:{pending:1,items:[item({text:'旧的可读原文',can_confirm_unchanged:true})]}}));await ui.open();ui.api.edit('保留的整段修正。');ui.api.check(true);
  ui.context.post=async()=>{throw Error('原文已变化，请重新载入');};
  await ui.api.save('confirmed');
  assert.match(ui.root.innerHTML,/原文已变化/);assert.match(ui.root.innerHTML,/保留的整段修正/);
  ui.setJob(job({quality_review:{pending:1,items:[item({revision:'v3',text:'他人已更新的原文',can_confirm_unchanged:true})]}}));
  await ui.api.reload();assert.match(ui.root.innerHTML,/保留的整段修正/);
  const sent=[];ui.context.post=async(path,payload)=>{sent.push(payload);return {quality_review:{pending:0,items:[item({status:'confirmed',text:payload.text,revision:'v4'})]}};};
  await ui.api.save('confirmed');assert.equal(sent.length,0);
  ui.api.check(true);await ui.api.save('confirmed');assert.equal(sent[0].revision,'v3');
});

test('untouched text adopts the newest source on reload instead of turning old text into a correction',async()=>{
  const ui=setup();await ui.open();ui.setJob(job({quality_review:{pending:1,items:[item({text:'更新后的原文',revision:'v2'})]}}));
  await ui.api.reload();assert.match(ui.root.innerHTML,/更新后的原文/);assert.doesNotMatch(ui.root.innerHTML,/cid:123/);
});

test('duplicate saves are suppressed and a late result cannot redraw another route',async()=>{
  const ui=setup(),pending=deferred();await ui.open();ui.context.post=async()=>{ui.calls.push('post');return pending.promise;};
  const save=ui.api.save('ignored');await ui.api.save('ignored');assert.equal(ui.calls.length,1);
  ui.navigate();ui.view.innerHTML='another page';pending.resolve({quality_review:{pending:0,items:[]}});await save;
  assert.equal(ui.view.innerHTML,'another page');
});

test('late loading responses do not reopen a dismissed modal',async()=>{
  const ui=setup(),pending=deferred();ui.context.api=()=>pending.promise;
  const opening=ui.open();ui.close();const html=ui.root.innerHTML;pending.resolve({job:job()});await opening;
  assert.equal(ui.root.innerHTML,html);
});

test('one item has no selector and multiple options use short page labels',async()=>{
  const ui=setup();await ui.open();assert.doesNotMatch(ui.root.innerHTML,/<select/);
  const long='很长的章节标题'.repeat(30);
  ui.setJob(job({quality_review:{pending:2,items:[item({chapter:long}),item({anchor:'second',page:30,chapter:long})]}}));
  await ui.api.reload();const options=ui.root.innerHTML.match(/<option[^>]*>(.*?)<\/option>/g).join('');
  assert.match(options,/第 1 段 · PDF 第 25 页 · 待核对/);
  assert.match(options,/第 2 段 · PDF 第 30 页 · 待核对/);
  assert.ok(!options.includes(long));
});

test('encoding recognition runs once, remains an unsaved candidate and requires new assent',async()=>{
  const ui=setup();ui.context.recognize=async()=>({text:'可替换的完整段落。',can_replace:true,note:'请对照原页核对。'});
  await ui.open();assert.deepEqual(ui.recognitions,[{code:'B70',anchor:'B70-01-P25',revision:'v1'}]);
  assert.equal(ui.calls.length,0);assert.match(ui.root.innerHTML,/待核对文字/);
  assert.match(ui.root.innerHTML,/>可替换的完整段落。<\/textarea>/);
  assert.doesNotMatch(ui.root.innerHTML,/id="jobQualityChecked"[^>]* checked/);
  await ui.api.save('confirmed');assert.equal(ui.calls.length,0);
  await ui.api.reload();ui.close();await ui.open();assert.equal(ui.recognitions.length,1);
  ui.api.check(true);await ui.api.save('confirmed');assert.equal(ui.calls[0].body.text,'可替换的完整段落。');
});

test('uncertain range is reference-only and cannot be bypassed by typing or checking',async()=>{
  const ui=setup();ui.context.recognize=async()=>({text:'只定位到这一小段原文。',can_replace:false,note:'原段混合了两栏和图注，无法确定完整替换范围。'});
  await ui.open();assert.match(ui.root.innerHTML,/原页识别参考/);assert.match(ui.root.innerHTML,/原段混合了两栏和图注/);
  assert.match(ui.root.innerHTML,/只定位到这一小段原文/);
  assert.doesNotMatch(ui.root.innerHTML,/id="jobQualityText"|id="jobQualityChecked"|id="jobQualityConfirm"/);
  ui.api.edit('尝试绕过范围检查');ui.api.check(true);await ui.api.save('confirmed');assert.equal(ui.calls.length,0);
  await ui.api.save('ignored');assert.equal(ui.calls[0].body.action,'ignored');
});

test('an unsafe recognition result revokes prior editability while preserving unsaved text for a later safe result',async()=>{
  const ui=setup();ui.context.recognize=async()=>({text:'首次完整段落',can_replace:true});await ui.open();
  ui.api.edit('尚未保存的完整修正');ui.api.check(true);
  ui.context.recognize=async()=>({text:'后续仅定位到局部',can_replace:false,note:'不能确定完整范围'});await ui.api.recognize();
  assert.doesNotMatch(ui.root.innerHTML,/id="jobQualityText"|id="jobQualityChecked"|id="jobQualityConfirm"/);
  ui.api.check(true);await ui.api.save('confirmed');assert.equal(ui.calls.length,0);
  ui.context.recognize=async()=>({text:'再次识别完整段落',can_replace:true});await ui.api.recognize();
  assert.match(ui.root.innerHTML,/>尚未保存的完整修正<\/textarea>/);
  assert.doesNotMatch(ui.root.innerHTML,/id="jobQualityChecked"[^>]* checked/);
});

test('failed and garbled recognition never enable confirmation and offer retry',async()=>{
  const ui=setup();await ui.open();assert.match(ui.root.innerHTML,/重试识别/);assert.equal(ui.recognitions.length,1);
  ui.context.recognize=async()=>({text:'仍有 (cid:22) 乱码',can_replace:true});await ui.api.recognize();
  assert.match(ui.root.innerHTML,/没有识别出可用的段落文字/);
  assert.doesNotMatch(ui.root.innerHTML,/id="jobQualityChecked"|id="jobQualityConfirm"|cid:22/);
  ui.context.recognize=async()=>({text:'完整识别段落',can_replace:true});await ui.api.recognize();
  assert.match(ui.root.innerHTML,/id="jobQualityText"/);ui.api.edit('手填仍有 (cid:99)');ui.api.check(true);
  assert.equal(ui.checked.disabled,true);await ui.api.save('confirmed');assert.equal(ui.calls.length,0);
});

test('rerecognition preserves unsaved input including edits made while waiting',async()=>{
  const ui=setup();ui.context.recognize=async()=>({text:'首次识别的段落。',can_replace:true});await ui.open();
  ui.api.edit('用户未保存的修正。');const pending=deferred();ui.context.recognize=()=>pending.promise;
  const recognition=ui.api.recognize();await settle();ui.api.edit('等待时继续修改的文字。');
  pending.resolve({text:'重新识别的候选段落。',can_replace:true});await recognition;
  assert.match(ui.root.innerHTML,/>等待时继续修改的文字。<\/textarea>/);
  assert.match(ui.root.innerHTML,/查看识别结果（保留手工输入）/);assert.match(ui.root.innerHTML,/重新识别的候选段落/);
  assert.doesNotMatch(ui.root.innerHTML,/id="jobQualityChecked"[^>]* checked/);
  ui.close();await ui.open();assert.match(ui.root.innerHTML,/>等待时继续修改的文字。<\/textarea>/);
});

test('late recognition does not overwrite another item, a dismissed modal or ignored record',async()=>{
  for(const action of ['select','close','ignore']){
    const ui=setup(job({quality_review:{pending:2,items:[item(),item({anchor:'second',page:30,text:'另一段原文',can_confirm_unchanged:true})]}})),pending=deferred();
    ui.context.recognize=()=>pending.promise;const opening=ui.open();await settle();
    assert.match(ui.root.innerHTML,/正在识别文字并检查段落范围/);
    if(action==='select')ui.api.select(1);else if(action==='close')ui.close();else await ui.api.save('ignored');
    const before=ui.root.innerHTML;pending.resolve({text:'迟到的识别结果。',can_replace:true});await opening;
    assert.equal(ui.root.innerHTML,before,action);
    if(action==='select'){ui.api.select(0);assert.match(ui.root.innerHTML,/迟到的识别结果/);}
  }
});

test('source revision change cancels stale recognition and requires a fresh range result',async()=>{
  const ui=setup(),pending=deferred();ui.context.recognize=()=>pending.promise;const opening=ui.open();await settle();
  ui.setJob(job({quality_review:{pending:1,items:[item({revision:'v2'})]}}));await ui.api.reload();
  pending.resolve({text:'旧版本的识别结果。',can_replace:true});await opening;
  assert.doesNotMatch(ui.root.innerHTML,/旧版本的识别结果|id="jobQualityText"/);
  ui.context.recognize=async()=>({text:'新版本的识别结果。',can_replace:true});await ui.api.recognize();
  assert.equal(ui.recognitions.at(-1).revision,'v2');assert.match(ui.root.innerHTML,/新版本的识别结果/);
});
