import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';
import test from 'node:test';

const source=readFileSync(new URL('../static/app.js',import.meta.url),'utf8');
const moduleSource=source.slice(source.indexOf('const JobQualityReview='),source.indexOf('\nasync function delJob('));
const functionSource=name=>{const start=source.lastIndexOf('function '+name+'('),begin=source.slice(start-6,start)==='async '?start-6:start;return source.slice(begin,source.indexOf('\n}\n',start)+2);};
const formula='有 1 段公式或特殊字符需对照原书核对';
const item=(status='pending')=>({anchor:'B70-01-P25',page:25,chapter:'第一章',text:'可读原文。',status,revision:'v1',can_verify:true,can_confirm_unchanged:true,has_original_pdf:true,issue_label:'公式或特殊字符待核对'});
const book=(overrides={})=>({row:{code:'B70',book:'测试图书',status:'pending',confidence:'高'},record:{code:'B70'},book:{'结构审计':{'异常':true,'说明':formula}},quality_review:{pending:1,items:[item()]},book_alerts:{archive_pending:false,audit_detail:formula,has_other_audit:false,page_pending:0},_byType:{},...overrides});
const deferred=()=>{let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b;});return {promise,resolve,reject};};

function setup(initial=book()){
  let data=initial,connected=true,modalVisible=false;
  const calls={get:[],post:[],book:[]},view={innerHTML:''},root={innerHTML:'',dataset:{}},checked={},confirm={};
  const context={
    URLSearchParams,arr:x=>Array.isArray(x)?x:[],num:String,pct:String,PROTO:{},MODE_CN:{},
    esc:x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])),
    state:{bookCache:{},kgBuilt:new Set(),detailTab:'archive',archFocus:'audit'},capturePageRequest:()=>()=>connected,
    document:{getElementById:id=>id==='view'?view:!modalVisible?null:id==='jobQualityReview'?root:id==='jobQualityChecked'?checked:id==='jobQualityConfirm'?confirm:null},
    api:async url=>{calls.get.push(url);return url.startsWith('/api/jobs/')?{job:{id:'historical-job',book_code:data.row.code,quality_review:structuredClone(data.quality_review)}}:{ok:true,quality_review:structuredClone(data.quality_review)};},
    jget:async url=>{calls.book.push(url);return structuredClone(data);},
    post:async(url,payload)=>{calls.post.push({url,payload:structuredClone(payload)});data.quality_review.items[0].status=payload.action;data.quality_review.pending=payload.action==='pending'?1:0;data.book_alerts.audit_detail=payload.action==='pending'?formula:'';return {ok:true,quality_review:structuredClone(data.quality_review)};},
    openModal:html=>{modalVisible=true;root.dataset.token=html.match(/data-token="(\d+)"/)[1];root.innerHTML=html;},modalX:()=>'<button>关闭</button>',
    crumb(){},loading:x=>x,clip:x=>x,coverChar:()=>'',keNames:()=>[],drawDetailTab(){},fillBookKgPanel(){},kgCapabilityRow:()=>'',
  };
  const bookFunctions=['libraryBookPresentation','bookStatusText','status','renderBook','moduleCountText','auditBody','columnReviewGroups'];
  runInNewContext([moduleSource,'this.review=JobQualityReview;',...bookFunctions.map(functionSource)].join('\n'),context);
  return {context,ui:context.review,calls,view,root,render:tab=>context.renderBook(view,'B70',tab),open:job=>context.review.open({dataset:{code:'B70',origin:'book',...(job?{job}:{})}}),setData:value=>data=value,detach:()=>connected=false,close:()=>modalVisible=false};
}

test('module books show modules and numbered sections instead of the mixed chapter count',()=>{
  const app=setup();
  const html=app.context.auditBody(book({book:{'篇数':990},page_roles:{stats:{module_count:31,numbered_section_count:365}}}));
  assert.match(html,/31 个模块 · 365 个编号小节/);
  assert.doesNotMatch(html,/990 个章节条目/);
});

test('ignored or confirmed formula-only history has no outstanding colored warning',()=>{
  for(const status of ['ignored','confirmed']){
    const d=book({quality_review:{pending:0,items:[item(status)]},book_alerts:{archive_pending:false,audit_detail:'',has_other_audit:false,page_pending:0}}),app=setup(d);
    const html=app.ui.bookAlerts(d,'B70');assert.match(html,/查看核对记录/);assert.doesNotMatch(html,/class="banner/);
    assert.doesNotMatch(html,new RegExp(formula));assert.match(html,/data-code="B70" data-origin="book"/);
    assert.equal(app.ui.displayRow(d).status,'ready');assert.ok(!app.ui.displayRow(d).confirmed);
    assert.equal(d.row.status,'pending','original record is not rewritten');
    const audit=app.context.auditBody(d);assert.doesNotMatch(audit,new RegExp(formula));assert.doesNotMatch(audit,/badge red|需要核对<\/b>/);
    assert.match(audit,status==='ignored'?/有已忽略的原文提醒/:/原文核对已记录/);
  }
});

test('page issues remain independent and link to the existing parsing report',()=>{
  const d=book({quality_review:{pending:0,items:[item('ignored')]},book_alerts:{archive_pending:false,audit_detail:'',has_other_audit:false,page_pending:6}}),app=setup(d),html=app.ui.bookAlerts(d,'B70');
  assert.match(html,/6 页需要查看/);assert.match(html,/href="#\/report\/B70"/);
  assert.match(html,/查看核对记录/);assert.doesNotMatch(html,/banner red|参考书型待确认/);
  assert.equal(app.ui.displayRow(d).status,'pending');
});

test('column checks distinguish a partially corrected page and pending pages',()=>{
  const d=book({column_review:{resolved:[2],partial:[4],unresolved:[6,6],anchors:{6:'B70-01-P02'}},
    row:{code:'B70',status:'pending',review_actions:[{kind:'columns',label:'2 页分栏待核对'}]}});
  const app=setup(d),html=app.ui.bookAlerts(d,'B70');
  assert.match(html,/分栏阅读顺序/);
  assert.match(html,/1 页待核对 · 1 页有部分正文待核对/);
  assert.doesNotMatch(html,/正文已按栏整理/);
  assert.match(html,/href="#\/report\/B70"/);
  assert.match(app.context.status(d.row),/status info.*有解析记录/);
  assert.equal(app.context.libraryBookPresentation(d.row).href,'#/report/B70');
});

test('archive confirmation has its own link and explicit projection overrides legacy pending status',()=>{
  const app=setup(),d=book({quality_review:{pending:0,items:[]},book_alerts:{archive_pending:true,audit_detail:'',has_other_audit:false}});
  assert.match(app.ui.bookAlerts(d,'B70'),/参考书型待确认/);assert.match(app.ui.bookAlerts(d,'B70'),/href="#\/book\/B70\/audit"/);
  assert.equal(app.ui.displayRow(d).status,'pending');
  assert.equal(app.ui.archivePending(book({book_alerts:undefined})),true);
  assert.equal(app.ui.archivePending(book({book_alerts:{archive_pending:false}})),false);
});

test('archive offers classification confirmation only for an actionable item',()=>{
  const app=setup();
  const diagnostic=book({book_alerts:{archive_pending:true},review_queue:{items:[],diagnostics_count:1}});
  assert.equal(app.ui.archivePending(diagnostic),false);
  assert.doesNotMatch(app.context.auditBody(diagnostic),/确认参考书型/);
  const choice=book({book_alerts:{archive_pending:false},review_queue:{items:[{kind:'classification'}],diagnostics_count:0}});
  assert.equal(app.ui.archivePending(choice),true);
  assert.match(app.context.auditBody(choice),/确认参考书型/);
});

test('live formula and unrelated audits retain separate actionable destinations',()=>{
  const d=book({book_alerts:{archive_pending:false,audit_detail:'有 2 段正文缺失',has_other_audit:true}}),app=setup(d),html=app.ui.bookAlerts(d,'B70');
  assert.equal((html.match(/banner red/g)||[]).length,2);assert.match(html,/查看并核对/);assert.match(html,/data-code="B70"/);
  assert.match(html,/有 2 段正文缺失/);assert.match(html,/href="#\/book\/B70\/audit"/);
  assert.doesNotMatch(html,new RegExp(formula));assert.equal(app.ui.displayRow(d).status,'pending');
  const audit=app.context.auditBody(d);assert.match(audit,/有 2 段正文缺失/);assert.match(audit,/有 1 段原文待核对/);
});

test('legacy formula text without a current count offers lookup instead of asserting an outstanding error',()=>{
  const d=book({quality_review:undefined,book_alerts:undefined}),app=setup(d),html=app.ui.bookAlerts(d,'B70');
  assert.match(html,/查看原文核对情况/);assert.doesNotMatch(html,/banner red/);
});

test('an audit with missing paragraph records keeps its explanation and audit destination',()=>{
  const d=book({quality_review:{pending:0,items:[]},book_alerts:{archive_pending:false,audit_detail:formula,has_other_audit:true}});
  const html=setup(d).ui.bookAlerts(d,'B70');
  assert.match(html,new RegExp(formula));assert.match(html,/href="#\/book\/B70\/audit"/);
});

test('real book render uses projected alerts and both archive route aliases',async()=>{
  const d=book({quality_review:{pending:0,items:[item('ignored')]},book_alerts:{archive_pending:false,audit_detail:'',has_other_audit:false,page_pending:6}}),app=setup(d);
  await app.render('archive');assert.equal(app.context.state.detailTab,'archive');assert.match(app.view.innerHTML,/6 页需要查看/);
  assert.doesNotMatch(app.view.innerHTML,/章节和正文需要核对|这本书有待核对|标为已确认|待确认<\/|banner red/);
  assert.match(app.view.innerHTML,/有解析记录/);await app.render('audit');assert.equal(app.context.state.detailTab,'archive');assert.equal(app.context.state.archFocus,'audit');
});

test('standalone book modal loads by code and refreshes the same book tab after ignore',async()=>{
  const app=setup();await app.open();assert.deepEqual(app.calls.get,['/api/book/quality-review?code=B70']);
  await app.ui.save('ignored');assert.equal(app.calls.post[0].payload.code,'B70');assert.equal(app.calls.post[0].payload.action,'ignored');
  assert.deepEqual(app.calls.book,['/api/book?code=B70']);assert.equal(app.context.state.detailTab,'archive');assert.equal(app.context.state.archFocus,'audit');
  assert.match(app.view.innerHTML,/查看核对记录/);assert.doesNotMatch(app.view.innerHTML,/banner red/);
  assert.match(app.root.innerHTML,/恢复待核对/);
});

test('a job-backed entry on a book still refreshes the book instead of rendering a task',async()=>{
  const app=setup();await app.open('historical-job');assert.deepEqual(app.calls.get,['/api/jobs/historical-job']);
  await app.ui.save('ignored');assert.deepEqual(app.calls.book,['/api/book?code=B70']);assert.match(app.view.innerHTML,/book-workspace/);assert.match(app.view.innerHTML,/id="bookAlerts"/);assert.match(app.view.innerHTML,/查看核对记录/);
});

test('detached book save and detached refresh responses cannot replace the new page',async()=>{
  const app=setup(),pending=deferred();await app.open();app.context.post=()=>pending.promise;
  const saving=app.ui.save('ignored');app.detach();app.view.innerHTML='另一页';pending.resolve({quality_review:{pending:0,items:[item('ignored')]}});await saving;
  assert.equal(app.view.innerHTML,'另一页');assert.equal(app.calls.book.length,0);

  const second=setup(),refresh=deferred();await second.open();second.context.jget=()=>refresh.promise;
  const saving2=second.ui.save('ignored');await Promise.resolve();second.detach();second.view.innerHTML='新页面';refresh.resolve(book());await saving2;
  assert.equal(second.view.innerHTML,'新页面');
});

test('closing a book modal while its lookup is pending does not redraw it',async()=>{
  const app=setup(),pending=deferred();app.context.api=()=>pending.promise;
  const opening=app.open();app.close();const before=app.root.innerHTML;pending.resolve({quality_review:{pending:1,items:[item()]}});await opening;
  assert.equal(app.root.innerHTML,before);
});
