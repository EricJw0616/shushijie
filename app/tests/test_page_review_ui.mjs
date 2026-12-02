import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';
import test from 'node:test';

const source=readFileSync(new URL('../static/app.js',import.meta.url),'utf8');
const reportSource=source.slice(source.indexOf('const ENT_CN='),source.indexOf('async function renderReport('));
const pageBodyStart=source.indexOf('function pagesBody('),pageBody=source.slice(pageBodyStart,source.indexOf('\n}\n',pageBodyStart)+2);
const pageItem=(updates={})=>({page:9,revision:'r1',status:'pending',role:'',suggested_role:'title',text:'第一篇 认识世界',groups:['no_text'],pdf_url:'/api/book/source?code=B70#page=9',preview_url:'/api/book/source-page?code=B70&page=9',...updates});
const report=(reviews={})=>({code:'B70',book:'页面测试',source_pages:180,has_original_pdf:true,source_page_issues:{no_text:[9,45,171]},source_page_reviews:reviews,identity:{found:[],missing:[],total:0},structure:{found:[],missing:[],total:0},content:{total:0,entity_counts:{},entity_total:0},usage:{},trust:{}});
const deferred=()=>{let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b;});return {promise,resolve,reject};};

function setup(initial=pageItem()){
  let item=initial,visible=false,connected=true,modalKind='',modalHTML='',serial=1;
  const calls={get:[],post:[],preview:[]},view={innerHTML:''},root={innerHTML:'',dataset:{}},saveButton={},checkbox={},validation={},host={dataset:{reportCode:'B70'},outerHTML:'initial report'};
  const context={
    URLSearchParams,PROTO:{},num:String,esc:x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])),
    state:{bookCache:{B70:{old:true}}},capturePageRequest:()=>()=>connected,
    document:{getElementById:id=>id==='view'?view:id==='modalRoot'?{querySelector:()=>({setAttribute(){}})}:!visible||modalKind!=='page'?null:id==='pageReview'?root:id==='pageReviewSave'?saveButton:id==='pageReviewTableChecked'?checkbox:id==='pageReviewTableValidation'?validation:null,querySelectorAll:selector=>selector==='.book-report-content'?[host]:[]},
    openModal:html=>{visible=true;modalHTML=html;modalKind=html.includes('id="pageReview"')?'page':'report';root.innerHTML=html;if(modalKind==='page')root.dataset.token=html.match(/data-token="(\d+)"/)[1];},closeModal:()=>visible=false,modalX:()=>'<button>关闭报告</button>',
    jget:async url=>{calls.get.push(url);return url.startsWith('/api/book/page-review?')?{ok:true,item:structuredClone(item)}:{report:report({[item.page]:{status:item.status,role:item.role,text:item.text,table:item.table,pdf_url:item.pdf_url}})};},
    tablePreview:async()=>({ok:true,table:tableFixture()}),
    post:async(url,payload)=>{if(url.endsWith('/table-preview')){calls.preview.push(structuredClone(payload));return context.tablePreview(payload);}calls.post.push({url,payload:structuredClone(payload)});item={...item,status:payload.action,revision:'r'+(++serial)};if(payload.action==='accepted'){item.role=payload.role;item.text=payload.text;if(payload.table)item.table=structuredClone(payload.table);if(payload.rotation!=null)item.rotation=payload.rotation;}return {ok:true,item:structuredClone(item)};},
  };
  runInNewContext(reportSource+'\n'+pageBody+'\nthis.ui=PageReview;',context);
  return {context,ui:context.ui,root,calls,host,saveButton,checkbox,validation,open:(modal=false,queueId)=>context.ui.open({dataset:{code:'B70',page:String(initial.page),reviewOpen:queueId},closest:()=>modal?{}:null}),setItem:value=>item=value,detach:()=>connected=false,html:()=>modalHTML,visible:()=>visible};
}

// Representative dimensions and merged first-column structure; synthetic cell values.
const tableFixture=()=>({title:'表格核对示例',rows:Array.from({length:6},(_,r)=>Array.from({length:9},(_,c)=>r===2&&c===0?'':r===1&&c===0?'高强度':`${r+1}-${c+1}`)),merges:[{row:1,col:0,row_span:2,col_span:1}],notes:'① 单位说明\n② 符号定义',column_widths:[8,10,14,8,8,8,10,17,17]});
const tableItem=(updates={})=>pageItem({page:143,suggested_role:'table',suggested_rotation:90,text:'',groups:['layout_review'],pdf_url:'/api/book/source?code=B70#page=143',preview_url:'/api/book/source-page?code=B70&page=143',...updates});

test('suggested title is only prefilled; explicit save updates the report and keeps the modal open',async()=>{
  const app=setup();await app.open();assert.equal(app.calls.post.length,0);
  assert.match(app.root.innerHTML,/<option value="title" selected>/);assert.match(app.root.innerHTML,/第一篇 认识世界<\/textarea>/);
  assert.match(app.root.innerHTML,/source-page\?code=B70&amp;page=9/);
  await app.ui.save('accepted');assert.deepEqual(app.calls.post,[{url:'/api/book/page-review',payload:{code:'B70',page:9,revision:'r1',action:'accepted',role:'title',text:'第一篇 认识世界'}}]);
  assert.match(app.host.outerHTML,/2 页需查看 · 1 页已处理/);assert.match(app.host.outerHTML,/第 9 页 · 第一篇 认识世界 ↗/);
  assert.equal(app.visible(),true);assert.match(app.root.innerHTML,/恢复待查看/);assert.equal(app.context.state.bookCache.B70,undefined);
});

test('title and body need text while a blank decoration page can be confirmed without it',async()=>{
  const app=setup(pageItem({text:''}));await app.open();await app.ui.save('accepted');assert.equal(app.calls.post.length,0);
  app.ui.editRole('body');app.ui.editText('   ');assert.equal(app.saveButton.disabled,true);await app.ui.save('accepted');assert.equal(app.calls.post.length,0);
  app.ui.editRole('non_body');assert.equal(app.saveButton.disabled,false);await app.ui.save('accepted');assert.equal(app.calls.post[0].payload.role,'non_body');
  assert.match(app.root.innerHTML,/空白、插图或装饰页/);
});

test('an unlocalized page warning explains why it appeared and does not ask for a transcript',async()=>{
  const app=setup(pageItem({groups:['layout_review'],suggested_role:'',text:'',can_confirm_body:false,can_insert_text:false,
    review_reason:'系统无法确认这页的阅读顺序。',current_text:'已经入库的正文。'}));
  await app.open();
  assert.match(app.root.innerHTML,/为什么提示这页/);
  assert.match(app.root.innerHTML,/系统无法确认这页的阅读顺序/);
  assert.match(app.root.innerHTML,/已经入库的正文/);
  app.ui.editRole('body');
  assert.doesNotMatch(app.root.innerHTML,/id="pageReviewText"|<option value="body"/);
  await app.ui.save('accepted');
  assert.equal(app.calls.post.length,0);
});

test('a page correction displays the evidence and submits only the confirmed target',async()=>{
  const patch={anchor:'B70-02-P03',before:'原识别字'};
  const app=setup(pageItem({suggested_role:'body',text:'建议修正字',can_confirm_body:true,source_patch:patch,
    current_text:'已入库正文前缀。原识别字。后文照常。',review_reason:'这段文字有一处异常。',
    suspected_spans:[{kind:'encoding',current_text:'原识别字',original_text:'建议修正字'}]}));
  await app.open();
  assert.match(app.root.innerHTML,/需要对照的位置/);
  assert.match(app.root.innerHTML,/建议修正字/);
  assert.equal(app.saveButton.disabled,true);
  app.ui.checkText(true);
  assert.equal(app.saveButton.disabled,false);
  app.ui.editText('核对后修正字');
  assert.equal(app.saveButton.disabled,true);
  app.ui.checkText(true);
  const save=app.context.post;
  app.context.post=async (...args)=>{const response=await save(...args);response.item.applied_to_source=true;return response;};
  await app.ui.save('accepted');
  assert.deepEqual(app.calls.post[0].payload,{code:'B70',page:9,revision:'r1',action:'accepted',role:'body',text:'核对后修正字',confirmed:true,patch});
  assert.match(app.root.innerHTML,/可以在原文中阅读和搜索/);
  assert.match(app.root.innerHTML,/#\/book\/B70\/text/);
});

test('a marked character uses an empty single-character field and accepts supplementary Unicode',async()=>{
  const app=setup(pageItem({suggested_role:'body',text:'〔待核字〕',can_confirm_body:true,
    source_patch:{anchor:'B70-02-P03',before:'〔待核字〕'},suspected_spans:[{original_text:'姓名为〔待核字〕。',bounds:[0.2,0.3,0.6,0.4]}]}));
  await app.open();
  assert.match(app.root.innerHTML,/填入标出的原字/);
  assert.match(app.root.innerHTML,/id="pageReviewText" autocomplete="off" value=""/);
  assert.match(app.root.innerHTML,/定位原页/);
  assert.match(app.root.innerHTML,/id="pageReviewMark0"/);
  app.ui.editText('两个');app.ui.checkText(true);
  assert.equal(app.saveButton.disabled,true);
  app.ui.editText('𠮷');app.ui.checkText(true);
  await app.ui.save('accepted');
  assert.equal(app.calls.post[0].payload.text,'𠮷');
});

test('from the review list a marked character shows one question and the original position',async()=>{
  const app=setup(pageItem({suggested_role:'body',text:'〔待核字〕',can_confirm_body:true,
    source_patch:{anchor:'B70-02-P03',before:'〔待核字〕'},suspected_spans:[{original_text:'姓名为〔待核字〕。',bounds:[0.2,0.3,0.6,0.4]}]}));
  await app.open(false,'page:9');
  assert.match(app.root.innerHTML,/核对一个原字/);
  assert.match(app.root.innerHTML,/保存这个字/);
  assert.match(app.root.innerHTML,/定位原页/);
  assert.doesNotMatch(app.root.innerHTML,/为什么提示这页|选择页面类型/);
  assert.equal(app.saveButton.disabled,true);
});

test('partly corrected pages offer explicit choices without requiring a transcript',async()=>{
  const app=setup(pageItem({partial:true,suggested_role:'',text:'',retained_text:'已校对的正文。',
    suggestion_note:'剩余部分暂无可靠文字建议。',candidates:[]}));
  await app.open();
  assert.match(app.root.innerHTML,/查看已保留的正文/);
  assert.match(app.root.innerHTML,/剩余是图示或装饰/);
  assert.match(app.root.innerHTML,/手动补正文/);
  assert.match(app.root.innerHTML,/按表格处理/);
  assert.match(app.root.innerHTML,/暂时跳过/);
  assert.doesNotMatch(app.root.innerHTML,/id="pageReviewText"/);
  app.ui.editRole('body');assert.equal(app.saveButton.disabled,true);
  app.ui.editText('自己的补录文字。');assert.equal(app.saveButton.disabled,false);
  app.ui.editRole('non_body');await app.ui.save('accepted');
  assert.equal(app.calls.post[0].payload.role,'non_body');assert.equal(app.calls.post[0].payload.text,'');
  assert.match(app.root.innerHTML,/已校正的正文继续保留/);
});

test('choosing a candidate fills missing text and waits for explicit save',async()=>{
  const app=setup(pageItem({partial:true,suggested_role:'',text:'',candidates:[
    {role:'body',label:'建议正文',text:'可核对的剩余文字。',reason:'来自原页。'}]}));
  await app.open();assert.match(app.root.innerHTML,/建议正文/);
  app.ui.choose(0);assert.match(app.root.innerHTML,/可核对的剩余文字。<\/textarea>/);
  assert.equal(app.calls.post.length,0);
  await app.ui.save('accepted');assert.equal(app.calls.post[0].payload.text,'可核对的剩余文字。');
});

test('saving other pages records a description rather than claiming repaired table structure',async()=>{
  const app=setup(pageItem({suggested_role:'',text:''}));await app.open();
  await app.ui.save('accepted');assert.equal(app.calls.post.length,0);
  app.ui.editRole('other');app.ui.editText('横向表格，需另行核对排版。');await app.ui.save('accepted');
  assert.equal(app.calls.post[0].payload.role,'other');assert.match(app.root.innerHTML,/本页分类与文字已保存/);assert.doesNotMatch(app.root.innerHTML,/已修复表格/);
});

test('failed save and revision reload preserve the unsaved classification and text',async()=>{
  const app=setup(),save=app.context.post;await app.open();app.ui.editRole('body');app.ui.editText('未保存的正文补录。');
  app.context.post=async()=>{throw Error('这页记录已更新，请重新载入');};await app.ui.save('accepted');
  assert.match(app.root.innerHTML,/这页记录已更新/);assert.match(app.root.innerHTML,/未保存的正文补录/);
  app.setItem(pageItem({revision:'new-revision',text:'新版预填标题'}));await app.ui.reload();
  assert.match(app.root.innerHTML,/<option value="body" selected>/);assert.match(app.root.innerHTML,/未保存的正文补录/);
  app.context.post=save;await app.ui.save('accepted');assert.equal(app.calls.post[0].payload.revision,'new-revision');assert.equal(app.calls.post[0].payload.text,'未保存的正文补录。');
});

test('ignore does not save unsaved text and restore returns the page to the pending count',async()=>{
  const app=setup();await app.open();app.ui.editText('不应被忽略操作保存');await app.ui.save('ignored');
  assert.notEqual(app.calls.post[0].payload.text,'不应被忽略操作保存');assert.match(app.root.innerHTML,/已忽略本页提醒/);assert.match(app.host.outerHTML,/2 页需查看/);
  await app.ui.save('pending');assert.equal(app.calls.post[1].payload.action,'pending');assert.equal(app.calls.post[1].payload.revision,'r2');assert.match(app.host.outerHTML,/3 页需查看/);
});

test('closing and reopening keeps an unsaved draft without saving it',async()=>{
  const app=setup();await app.open();app.ui.editText('稍后继续的标题');await app.ui.close();await app.open();
  assert.match(app.root.innerHTML,/稍后继续的标题/);assert.equal(app.calls.post.length,0);
});

test('returning from the page modal restores the updated report modal',async()=>{
  const app=setup();app.ui.rememberReport(report());await app.open(true);await app.ui.save('accepted');await app.ui.close();
  assert.match(app.html(),/book-report-content/);assert.match(app.html(),/2 页需查看 · 1 页已处理/);assert.match(app.html(),/第一篇 认识世界/);
});

test('successful save with failed report refresh remains clearly saved',async()=>{
  const app=setup();await app.open();app.context.jget=async()=>{throw Error('report offline');};await app.ui.save('accepted');
  assert.match(app.root.innerHTML,/本页分类与文字已保存/);assert.match(app.root.innerHTML,/报告暂未刷新/);assert.match(app.root.innerHTML,/恢复待查看/);assert.equal(app.calls.post.length,1);
});

test('late load or save cannot redraw a dismissed modal or detached report',async()=>{
  const app=setup(),load=deferred();app.context.jget=()=>load.promise;const opening=app.open();await app.ui.close();const before=app.root.innerHTML;load.resolve({item:pageItem()});await opening;assert.equal(app.root.innerHTML,before);
  const second=setup(),saved=deferred();await second.open();second.context.post=()=>saved.promise;const saving=second.ui.save('accepted');second.detach();saved.resolve({item:pageItem({status:'accepted',role:'title',revision:'r2'})});await saving;assert.equal(second.host.outerHTML,'initial report');
});

test('missing PDF prevents acceptance but still permits an explicit ignore',async()=>{
  const app=setup(pageItem({pdf_url:'',preview_url:''}));await app.open();await app.ui.save('accepted');assert.equal(app.calls.post.length,0);assert.match(app.root.innerHTML,/原始 PDF 暂不可用/);
  await app.ui.save('ignored');assert.equal(app.calls.post[0].payload.action,'ignored');
});

test('book page structure retains accepted title and body text with physical PDF links',()=>{
  const app=setup(),html=app.context.pagesBody({row:{code:'B70'},source_page_reviews:{9:{status:'accepted',role:'title',text:'第一篇 & 认识世界',pdf_url:'/api/book/source?code=B70#page=9'},143:{status:'accepted',role:'body',text:'保留的正文补录',pdf_url:'/api/book/source?code=B70#page=143'},45:{status:'ignored',role:'title',text:'忽略后不当成已确认标题'}}});
  assert.match(html,/已核对的页面文字/);assert.match(html,/第一篇 &amp; 认识世界/);assert.match(html,/#page=143/);assert.match(html,/保留的正文补录/);assert.doesNotMatch(html,/忽略后不当成/);
});

test('table suggestion opens with recognized text at the suggested rotation without saving',async()=>{
  const app=setup(tableItem());await app.open();
  assert.match(app.root.innerHTML,/<option value="table" selected>/);assert.match(app.root.innerHTML,/page=143&amp;rotation=90/);
  assert.match(app.root.innerHTML,/<td rowspan="2" colspan="1">高强度<\/td>/);assert.doesNotMatch(app.root.innerHTML,/<textarea/);
  assert.match(app.root.innerHTML,/旋转仅改变预览，不修改 PDF/);assert.deepEqual(app.calls.preview,[{code:'B70',page:143,revision:'r1',rotation:90}]);assert.equal(app.calls.post.length,0);
  app.ui.rotate(90);assert.match(app.root.innerHTML,/rotation=180/);app.ui.rotate(-90);assert.match(app.root.innerHTML,/rotation=90/);
  app.ui.rotate(0);assert.match(app.root.innerHTML,/rotation=0/);app.ui.rotate(-90);assert.match(app.root.innerHTML,/rotation=270/);
  await app.ui.save('accepted');assert.equal(app.calls.post.length,0);
});

test('recognition preserves six by nine cells, merged rows and notes; only explicit comparison permits save',async()=>{
  const app=setup(tableItem());await app.open();
  assert.deepEqual(app.calls.preview,[{code:'B70',page:143,revision:'r1',rotation:90}]);assert.equal(app.calls.post.length,0);
  assert.match(app.root.innerHTML,/6 行 × 9 列/);assert.match(app.root.innerHTML,/<col style="width:17\.000%">/);
  app.ui.toggleTableEditor();assert.match(app.root.innerHTML,/rowspan="2" colspan="1"/);
  assert.match(app.root.innerHTML,/editCell\(1,0,this.value\)/);assert.doesNotMatch(app.root.innerHTML,/editCell\(2,0,this.value\)/);
  assert.match(app.root.innerHTML,/① 单位说明/);assert.equal(app.saveButton.disabled,true);
  await app.ui.save('accepted');assert.equal(app.calls.post.length,0);app.ui.checkTable(true);assert.equal(app.saveButton.disabled,false);
  await app.ui.save('accepted');assert.deepEqual(app.calls.post[0].payload,{code:'B70',page:143,revision:'r1',action:'accepted',role:'table',text:'',table:tableFixture(),confirmed:true,rotation:90});
  assert.match(app.root.innerHTML,/本页表格与核对记录已保存/);assert.match(app.host.outerHTML,/已保存表格/);assert.match(app.host.outerHTML,/rowspan="2"/);assert.match(app.host.outerHTML,/① 单位说明/);
});

test('ignored table page displays a structured reading reference without altering its saved status',async()=>{
  const app=setup(tableItem({status:'ignored',role:'table'})),table=tableFixture();
  table.rows[1][3]='50%～80%HRmax\n（平均 65%HRmax）';table.notes='① HRmax 是最大心率\n② 单位说明';
  app.context.tablePreview=async()=>({table});await app.open();
  assert.match(app.root.innerHTML,/已忽略提醒/);assert.match(app.root.innerHTML,/恢复待查看/);
  assert.match(app.root.innerHTML,/表格文字参考/);assert.match(app.root.innerHTML,/<caption>表格核对示例<\/caption>/);
  assert.match(app.root.innerHTML,/<td rowspan="2" colspan="1">高强度<\/td>/);
  assert.match(app.root.innerHTML,/<span class="page-review-measurement">50%～80%HR<sub>max<\/sub><\/span>\n（平均 <span class="page-review-measurement">65%HR<sub>max<\/sub><\/span>）/);
  assert.match(app.root.innerHTML,/① HR<sub>max<\/sub> 是最大心率\n② 单位说明/);
  assert.doesNotMatch(app.root.innerHTML,/<textarea|id="pageReviewSave"/);
  assert.deepEqual(app.calls.preview,[{code:'B70',page:143,revision:'r1',rotation:90}]);assert.equal(app.calls.post.length,0);
  await app.ui.save('pending');assert.equal(app.calls.post.length,1);assert.match(app.root.innerHTML,/待核对表格/);assert.match(app.root.innerHTML,/编辑单元格/);
});

test('cell, title, note and rotation changes revoke table assent; merged covered cells cannot be edited',async()=>{
  const app=setup(tableItem());await app.open();app.ui.toggleTableEditor();app.ui.checkTable(true);
  app.ui.editCell(2,0,'不允许写入的覆盖格');assert.equal(app.saveButton.disabled,false);
  app.ui.editCell(1,0,'修正的合并格');assert.equal(app.checkbox.checked,false);assert.equal(app.saveButton.disabled,true);
  app.ui.checkTable(true);app.ui.editTableNotes('核对后的单位说明');assert.equal(app.checkbox.checked,false);
  app.ui.checkTable(true);app.ui.editTableTitle('修正的表名');assert.equal(app.checkbox.checked,false);
  app.ui.checkTable(true);app.ui.rotate(90);assert.equal(app.checkbox.checked,false);
  app.ui.checkTable(true);await app.ui.save('accepted');const table=app.calls.post[0].payload.table;
  assert.equal(table.rows[1][0],'修正的合并格');assert.equal(table.rows[2][0],'');assert.equal(table.notes,'核对后的单位说明');assert.equal(table.title,'修正的表名');assert.equal(app.calls.post[0].payload.rotation,180);
});

test('manual grid needs nonempty cells and assent; resizing never cuts a merged region',async()=>{
  const app=setup(tableItem());app.context.tablePreview=async()=>{throw Error('未取得文字');};await app.open();
  app.ui.toggleTableEditor();app.ui.checkTable(true);await app.ui.save('accepted');assert.equal(app.calls.post.length,0);
  app.ui.editTableTitle('只有标题不够');app.ui.checkTable(true);assert.equal(app.saveButton.disabled,true);
  app.ui.editCell(0,0,'手工表格');app.ui.resizeTable('col',1);app.ui.resizeTable('row',1);assert.match(app.root.innerHTML,/3 行 × 4 列/);
  app.ui.resizeTable('row',-1);app.ui.resizeTable('col',-1);app.ui.checkTable(true);await app.ui.save('accepted');assert.equal(app.calls.preview.length,1);assert.equal(app.calls.post[0].payload.table.rows[0][0],'手工表格');
  const merged=setup(tableItem({table:{title:'合并示例',rows:[['跨行','A'],['','B']],merges:[{row:0,col:0,row_span:2,col_span:1}]}}));await merged.open();merged.ui.toggleTableEditor();
  merged.ui.resizeTable('row',-1);assert.match(merged.root.innerHTML,/末行或末列含合并单元格/);assert.match(merged.root.innerHTML,/2 行 × 2 列/);
  merged.ui.resizeTable('row',1);merged.ui.resizeTable('row',-1);assert.match(merged.root.innerHTML,/2 行 × 2 列/);
  merged.ui.checkTable(true);await merged.ui.save('accepted');assert.deepEqual(merged.calls.post[0].payload.table.merges,[{row:0,col:0,row_span:2,col_span:1}]);
});

test('recognition preserves an existing manual draft and requires explicit replacement with its suggestion',async()=>{
  const app=setup(tableItem());await app.open();app.ui.toggleTableEditor();app.ui.editCell(0,0,'我的手工输入');app.ui.editTableNotes('我的注释');await app.ui.previewTable();
  assert.match(app.root.innerHTML,/当前表格已保留/);assert.match(app.root.innerHTML,/我的手工输入/);assert.match(app.root.innerHTML,/用识别结果替换当前表格/);
  app.ui.checkTable(true);await app.ui.save('accepted');assert.equal(app.calls.post[0].payload.table.rows[0][0],'我的手工输入');assert.equal(app.calls.post[0].payload.table.notes,'我的注释');
  const second=setup(tableItem()),pending=deferred(),started=deferred();second.context.tablePreview=()=>{started.resolve();return pending.promise;};
  const request=second.open();await started.promise;second.ui.toggleTableEditor();second.ui.editCell(0,0,'识别期间输入');pending.resolve({table:tableFixture()});await request;
  assert.match(second.root.innerHTML,/识别期间输入/);second.ui.applyTableSuggestion();assert.match(second.root.innerHTML,/6 行 × 9 列/);assert.equal(second.checkbox.checked,false);assert.equal(second.calls.post.length,0);
});

test('failed recognition preserves manual content and offers retry without enabling unsatisfied assent',async()=>{
  const app=setup(tableItem());app.context.tablePreview=async()=>{throw Error('未找到单一完整表格，请调整方向后重试。');};
  await app.open();assert.match(app.root.innerHTML,/重试表格识别/);assert.match(app.root.innerHTML,/手工填写表格/);assert.doesNotMatch(app.root.innerHTML,/<table/);assert.equal(app.saveButton.disabled,true);assert.equal(app.calls.post.length,0);
  app.ui.toggleTableEditor();
  app.ui.editCell(0,0,'保留的手工文字');app.ui.editTableNotes('保留的注释');await app.ui.previewTable();assert.match(app.root.innerHTML,/保留的手工文字/);assert.match(app.root.innerHTML,/保留的注释/);assert.equal(app.checkbox.checked,false);
});

test('late table suggestions are discarded after rotation, role change, reload, closure or navigation',async()=>{
  for(const change of ['rotation','role','reload','close','detach']){
    const app=setup(tableItem()),pending=deferred();await app.open();app.context.tablePreview=()=>pending.promise;const request=app.ui.previewTable();
    if(change==='rotation')app.ui.rotate(90);else if(change==='role')app.ui.editRole('other');else if(change==='reload')await app.ui.reload();else if(change==='close')await app.ui.close();else app.detach();
    const before=app.root.innerHTML;pending.resolve({table:tableFixture()});await request;
    assert.equal(app.root.innerHTML,before,change);assert.equal(app.calls.post.length,0);
  }
});

test('table draft survives save failure and reload, but requires comparison against the new revision',async()=>{
  const app=setup(tableItem()),save=app.context.post;await app.open();app.ui.toggleTableEditor();app.ui.editCell(0,0,'我的表头');app.ui.checkTable(true);
  app.context.post=async()=>{throw Error('页面已更新，请重新载入');};await app.ui.save('accepted');assert.match(app.root.innerHTML,/我的表头/);assert.match(app.root.innerHTML,/页面已更新/);
  app.setItem(tableItem({revision:'r-latest'}));await app.ui.reload();assert.match(app.root.innerHTML,/我的表头/);assert.equal(app.checkbox.checked,false);
  app.context.post=save;await app.ui.save('accepted');assert.equal(app.calls.post.length,0);app.ui.checkTable(true);await app.ui.save('accepted');assert.equal(app.calls.post[0].payload.revision,'r-latest');
});

test('table validation rejects malformed merges, oversized content and invalid dimensions',()=>{
  const {context}=setup(),valid=tableFixture();assert.ok(context.pageReviewTable(valid));
  for(const invalid of [
    {...valid,rows:[['a'],['a','b']]}, {...valid,rows:Array.from({length:61},()=>['x'])}, {...valid,rows:[Array(21).fill('x')]},
    {...valid,title:'x'.repeat(151)}, {...valid,notes:'x'.repeat(2001)}, {...valid,rows:[['x'.repeat(2001)]]},
    {rows:Array.from({length:60},()=>Array(20).fill('x'.repeat(51)))},
    {...valid,merges:[{row:0,col:0,row_span:2,col_span:1}]},
    {...valid,merges:[...valid.merges,...valid.merges]}, {...valid,merges:[{row:5,col:8,row_span:2,col_span:1}]},
  ])assert.equal(context.pageReviewTable(invalid),null);
});

test('saved table remains structured and escaped in both report and book page structure',()=>{
  const {context}=setup(),table=tableFixture();table.title='<b>名称</b>';table.rows[0][0]='<script>alert(1)</script>';table.notes='单位 < 米';
  const review={status:'accepted',role:'table',table,pdf_url:'/api/book/source?code=B70#page=143'};
  for(const html of [context.reportPageIssues(report({143:review})).html,context.pagesBody({row:{code:'B70'},source_page_reviews:{143:review}})]){
    assert.match(html,/已保存表格/);assert.match(html,/&lt;script&gt;/);assert.doesNotMatch(html,/<script>/);assert.match(html,/rowspan="2"/);assert.match(html,/单位 &lt; 米/);assert.match(html,/#page=143/);
  }
});
