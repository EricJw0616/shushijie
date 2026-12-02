import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import {runInNewContext} from 'node:vm';

const source=readFileSync(new URL('../static/app.js',import.meta.url),'utf8');
const reportSource=source.slice(source.indexOf('const ENT_CN='),source.indexOf('async function renderReport('));
const valueSource=source.slice(source.indexOf('function fmtVal('),source.indexOf('function annoEvidence('));
const context={
  URLSearchParams,PROTO:{},num:n=>String(n),arr:x=>Array.isArray(x)?x:[],
  esc:s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])),
};
runInNewContext(valueSource+'\n'+reportSource+'\nthis.api={reportPageIssues,reportHtml,BookReviewQueue}',context);
const {reportPageIssues,reportHtml,BookReviewQueue}=context.api;

test('legacy coverage stays unknown while an empty new record is reported explicitly',()=>{
  for(const value of [undefined,null,[],false]){
    const view=reportPageIssues({source_page_issues:value,source_pages:200});
    assert.equal(view.summary,'尚无逐页记录');
    assert.match(view.html,/暂不能列出/);
    assert.doesNotMatch(view.html,/0 页|没有记录待处理/);
  }
  const current=reportPageIssues({source_page_issues:{},source_pages:200});
  assert.equal(current.summary,'共 200 页 · 未记录待处理页');
  assert.match(current.html,/本次解析没有记录待处理的页面/);
  assert.doesNotMatch(current.html,/<a|<details/);
});

test('problem pages link to physical PDF pages and count shared reasons once',()=>{
  const view=reportPageIssues({code:'T01',has_original_pdf:true,source_pages:40,source_page_issues:{
    failed:[17],unavailable:[18],review:[9,8,8],layout_review:[8],no_text:[20],blank:[1,40],non_body:[39],
  }});
  assert.equal(view.summary,'共 40 页 · 5 页需查看');
  assert.match(view.html,/PDF 阅读器中的页序/);
  assert.match(view.html,/可能与书上印刷页码不同/);
  for(const page of [1,8,9,17,18,20,39,40]){
    assert.ok(view.html.includes(`href="/api/book/source?code=T01#page=${page}"`));
    assert.ok(view.html.includes(`aria-label="打开 PDF 第 ${page} 页"`));
  }
  for(const key of ['failed','unavailable','review','layout_review','no_text']){
    assert.ok(view.html.includes(`data-page-issue="${key}" open`));
  }
  for(const key of ['blank','non_body']){
    assert.ok(view.html.includes(`data-page-issue="${key}"><summary>`));
    assert.ok(!view.html.includes(`data-page-issue="${key}" open`));
  }
});

test('confirmed blank and isolated promotion pages do not inflate actionable counts',()=>{
  const view=reportPageIssues({code:'T01',has_original_pdf:true,source_page_issues:{blank:[1,2],non_body:[30]}});
  assert.equal(view.summary,'未记录待处理页');
  assert.match(view.html,/已确认空白页/);
  assert.match(view.html,/已分开的非正文页/);
  assert.doesNotMatch(view.summary,/需查看/);
});

test('missing original PDF leaves usable page numbers without broken source links',()=>{
  const view=reportPageIssues({code:'T01',has_original_pdf:false,source_page_issues:{review:[4]}});
  assert.match(view.html,/第 4 页/);
  assert.match(view.html,/原始 PDF 暂不可用/);
  assert.doesNotMatch(view.html,/<a |href=/);
});

test('invalid page entries cannot become links or misleading counts',()=>{
  const view=reportPageIssues({code:'T01"&',has_original_pdf:true,source_page_issues:{
    review:[2,2,0,-1,2.5,true,'3','<script>'],failed:'4',unsupported:[5],
  }});
  assert.equal(view.summary,'1 页需查看');
  assert.equal((view.html.match(/href=/g)||[]).length,1);
  assert.match(view.html,/code=T01%22%26#page=2/);
  assert.doesNotMatch(view.html,/<script>/);
});

test('shared modal and full-page report render the actionable section',()=>{
  const html=reportHtml({code:'T01',book:'页面测试',source_page_issues:{failed:[6]},has_original_pdf:true,
    identity:{found:[],missing:[],total:0},structure:{found:[],missing:[],total:0},
    content:{total:0,entity_counts:{},entity_total:0},usage:{},trust:{}});
  assert.match(html,/>1 页面检查</);
  assert.match(html,/文字识别失败/);
  assert.match(html,/#page=6/);
  assert.match(html,/>6 出处检查</);
});

test('image-dominant pages explain extraction coverage without creating a review task',()=>{
  const sample={code:'T01',book:'图鉴',review_queue:{items:[],diagnostics_count:1},
    source_reading:{segments:90,image_pages:[15,20],structure_unconfirmed:false},
    identity:{found:[],missing:[],total:0},structure:{found:[],missing:[],total:0},
    content:{total:0,entity_counts:{},entity_total:0},usage:{},trust:{}};
  const current=reportHtml({...sample,has_original_pdf:true});
  const older=reportHtml({...sample,has_original_pdf:false});
  assert.match(current,/已提取 90 段正文/);
  assert.match(current,/PDF 中有 2 页以图片为主/);
  assert.match(current,/当前无须人工处理/);
  assert.match(current,/source\?code=T01#page=20/);
  assert.match(older,/暂未关联原始 PDF/);
  assert.doesNotMatch(older,/source\?code=T01#page=20|处理待办/);
});

test('column verification opens the paragraph editor and keeps completed pages folded',()=>{
  const html=reportHtml({code:'T01',book:'页面测试',has_original_pdf:true,
    column_review:{resolved:[165],partial:[167],unresolved:[166,167],anchors:{166:'T01-07-P02',167:'T01-07-P03'},
      pending_previews:{166:'带有 <括号> 的原文…'}},
    identity:{found:[],missing:[],total:0},structure:{found:[],missing:[],total:0},
    content:{total:0,entity_counts:{},entity_total:0},usage:{},trust:{}});
  assert.match(html,/分栏阅读顺序/);
  assert.match(html,/data-page="166" data-anchor="T01-07-P02" onclick="ColumnReview.open\(this\)"/);
  assert.match(html,/开始核对/);
  assert.match(html,/待核对文字 · 带有 &lt;括号&gt; 的原文…/);
  assert.doesNotMatch(html,/data-column-review="(?:unresolved|resolved)" open/);
  assert.match(html,/#page=165/);
  assert.match(html,/#page=166/);
  assert.equal((html.match(/#page=167/g)||[]).length,1);
  assert.doesNotMatch(html,/#page=168|PageReview.open|部分校正.*均已/);
  assert.match(html,/尚无逐页记录/);
});

test('tracked PDF issue pages offer processing while old and non-actionable pages retain source links',()=>{
  const current=reportPageIssues({code:'T01',has_original_pdf:true,source_page_reviews:{},source_page_issues:{no_text:[9],blank:[2],non_body:[20]}});
  assert.match(current.html,/data-code="T01" data-page="9" onclick="PageReview.open/);
  assert.doesNotMatch(current.html,/data-page="2"|data-page="20"/);
  const legacy=reportPageIssues({code:'T01',has_original_pdf:true,source_page_issues:{no_text:[9]}});
  assert.doesNotMatch(legacy.html,/PageReview.open/);assert.match(legacy.html,/#page=9/);
});

test('partly corrected pages open processing once and retain separate PDF links',()=>{
  const html=reportHtml({code:'T01',book:'页面测试',has_original_pdf:true,source_page_reviews:{60:{status:'ignored'}},
    source_page_issues:{layout_review:[34,60]},column_review:{partial:[34,60]},
    identity:{found:[],missing:[],total:0},structure:{found:[],missing:[],total:0},
    content:{total:0,entity_counts:{},entity_total:0},usage:{},trust:{}});
  assert.equal((html.match(/处理第 34 页<\/button>/g)||[]).length,1);
  assert.match(html,/处理第 34 页<\/button>.*#page=34/);
  assert.doesNotMatch(html,/处理第 60 页<\/button>|data-page-issue="layout_review"/);
  assert.match(html,/已处理页面/);
});

test('handled records are folded, remove repeated issue counts and retain title/body source text',()=>{
  const r={code:'T01',has_original_pdf:true,source_page_issues:{no_text:[9,45,171],review:[9],layout_review:[143]},source_page_reviews:{
    9:{status:'accepted',role:'title',text:'第一篇 <示例>'},45:{status:'ignored',role:'non_body',text:''},143:{status:'accepted',role:'body',text:'补录的正文。'},171:{status:'pending',role:'title',text:''},
  }};
  const current=reportPageIssues(r);assert.equal(current.summary,'1 页需查看 · 3 页已处理');
  assert.match(current.html,/data-page-issue="handled"><summary>/);assert.doesNotMatch(current.html,/data-page-issue="handled" open/);
  assert.doesNotMatch(current.html,/data-page-issue="review"|data-page-issue="layout_review"/);
  assert.match(current.html,/第 9 页 · 第一篇 &lt;示例&gt; ↗/);assert.match(current.html,/#page=9/);
  assert.match(current.html,/补录的正文/);assert.match(current.html,/已忽略/);assert.match(current.html,/重新查看/);
});

test('when all actionable pages are handled the report distinguishes resolution from an empty initial parse',()=>{
  const current=reportPageIssues({code:'T01',has_original_pdf:true,source_page_issues:{no_text:[9]},source_page_reviews:{9:{status:'accepted',role:'title',text:'第一章'}}});
  assert.equal(current.summary,'当前无待查看页 · 1 页已处理');assert.match(current.html,/处理记录保留在下方/);
});

test('automatically verified pages remain traceable without creating another page-review task',()=>{
  const current=reportPageIssues({code:'T01',has_original_pdf:true,source_page_issues:{layout_review:[9]},
    source_page_reviews:{9:{status:'resolved',review_reason:'已与原页核实。'}}});
  assert.equal(current.summary,'当前无待查看页 · 1 页已由系统核实');
  assert.match(current.html,/系统已核实/);
  assert.match(current.html,/#page=9/);
  assert.doesNotMatch(current.html,/PageReview.open|data-page-issue="layout_review"/);
});

test('document checks show original values with page links and keep unknown types separate',()=>{
  const html=reportHtml({code:'T01',book:'样本',has_original_pdf:true,source_page_issues:{},
    identity:{checks:[{status:'found',name:'责任编辑',value:'刘 编辑',evidence:[{page:2,quote:'责任编辑 刘 编辑'}]},
      {status:'found',name:'分类信息',value:[{system:'中图法',code:'K123=45',name:'历史'}]},
      {status:'registered',name:'作者',value:'入库档案值'},{status:'unreadable',name:'页数'}]},
    structure:{checks:[{status:'not_found',name:'后记'},{status:'not_checked',name:'索引'},
      {status:'needs_review',name:'书名页',evidence:[{page:1,quote:'样本'}],note:'当前证据不足，候选信息仅供参考。'}],note:'原书没有该结构'},
    content:{total:0,entity_counts:{},entity_total:0},usage:{},trust:{}});
  assert.match(html,/有原文出处 2 项/);
  assert.match(html,/责任编辑 刘 编辑/);
  assert.match(html,/K123=45 历史/);
  assert.match(html,/source\?code=T01#page=2/);
  assert.match(html,/仅有档案值 1 项/);
  assert.match(html,/相关页面未读清 1 项/);
  assert.match(html,/本次未定位到 1 项/);
  assert.match(html,/尚未检查 1 项/);
  assert.match(html,/候选尚未确认 1 项/);
  assert.match(html,/当前证据不足，候选信息仅供参考/);
  assert.match(html,/source\?code=T01#page=1/);
  assert.doesNotMatch(html,/原书没有该结构|待核对|data-review-open/);
});

test('report marks book type as pending only when the current queue offers that decision',()=>{
  const report={code:'T01',book:'样本',identity:{},structure:{},content:{total:0},usage:{},
    trust:{archive_pending:true,pending:true}};
  assert.match(reportHtml(report),/待确认书型/);
  const page={kind:'page',page:52};
  assert.doesNotMatch(reportHtml({...report,review_queue:{items:[page],diagnostics_count:1}}),/待确认书型/);
  const classification={kind:'classification'};
  assert.match(reportHtml({...report,trust:{archive_pending:false},review_queue:{items:[classification]}}),/待确认书型/);
});

test('review checklist describes a specific decision and opens that page directly',()=>{
  const html=BookReviewQueue.html('T01',{diagnostics_count:2,items:[{
    id:'page:52',kind:'page',page:52,title:'核对一个无法识别的字',location:'PDF 第 52 页',
    reason:'请查看原页上的标记。',outcome:'保存后更新原文。',action_label:'核对这个字',
  }]});
  assert.match(html,/待核对清单/);
  assert.match(html,/PDF 第 52 页/);
  assert.match(html,/保存后更新原文/);
  assert.match(html,/data-review-open="page:52".*data-page="52".*onclick="PageReview.open\(this\)"/);
  assert.doesNotMatch(html,/2 项待核对|重新排版/);
  const empty=BookReviewQueue.html('T01',{items:[],diagnostics_count:2});
  assert.match(empty,/当前没有需要你决定的项目/);
  assert.match(empty,/仍待识别/);
  assert.doesNotMatch(empty,/data-review-open/);
});
