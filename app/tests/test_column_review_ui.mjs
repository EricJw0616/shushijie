import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';
import test from 'node:test';

const app=readFileSync(new URL('../static/app.js',import.meta.url),'utf8');
const module=app.slice(app.indexOf('const ColumnReview='),app.indexOf('\n})();',app.indexOf('const ColumnReview='))+6);
const fn=name=>{const start=app.indexOf('function '+name+'(');return app.slice(start,app.indexOf('\n}',start)+2);};
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function row(anchor,status='pending'){
  return {anchor,status,revision:'v1',chapter:'示例章节',text:'左栏甲右栏乙',original_text:'左栏甲右栏乙',can_confirm:true,reason:'本段混入了相邻栏文字。'};
}
function setup(overrides={}){
  const item={code:'T01',page:18,group:'partial',pdf_url:'/api/book/source?code=T01#page=18',preview_url:'/api/book/page-preview?code=T01&page=18',segments:[row('s1'),row('s2')],verified_segments:[{text:'已分开的前一段。'}],...overrides};
  const body={dataset:{},innerHTML:''},view={},confirm={},copy={},draftNote={},incomplete={},editor={focus(){},setSelectionRange(){}};
  const calls={get:[],post:[],report:0,book:[],page:[]};
  let visible=true,connected=true,fail=false;
  const state={curView:{view:'report'},bookCache:{T01:{old:true}},detailTab:'text',book:{row:{code:'T01'},has_original_pdf:true}};
  const ctx={state,URLSearchParams,esc,window:{matchMedia:()=>({matches:false})},arr:value=>value||[],capturePageRequest:()=>()=>connected,
    document:{getElementById:id=>id==='view'?view:!visible?null:({columnReview:body,columnReviewText:editor,columnReviewCopy:copy,columnReviewDraftNote:draftNote,columnReviewIncomplete:incomplete,columnReviewSave:confirm})[id]},
    openModal:html=>{visible=true;body.innerHTML=html;body.dataset.token=html.match(/data-token="(\d+)"/)?.[1];},
    closeModal:()=>{visible=false;},toast(){},PageReview:{open:(...args)=>calls.page.push(args),rememberReport(){}},
    api:async url=>{calls.get.push(url);return {item:structuredClone(item)};},
    post:async(url,payload)=>{
      calls.post.push(structuredClone(payload));
      if(fail){const err=new Error('这段已有新的处理记录');err.status=409;throw err;}
      const s=item.segments.find(r=>r.anchor===payload.anchor);
      s.revision+='x';s.status=payload.action;if(payload.action==='confirmed')s.text=payload.text;
      return {item:structuredClone(item)};
    },renderReport:async()=>{calls.report++;},renderBook:async(...args)=>calls.book.push(args),
  };
  runInNewContext(fn('columnReviewButton')+'\n'+fn('segItemHtml')+'\n'+module+'\nthis.review=ColumnReview;',ctx);
  return {review:ctx.review,body,view,calls,editor,copy,draftNote,incomplete,confirm,state,item,seg:ctx.segItemHtml,
    open:anchor=>ctx.review.open({dataset:{code:'T01',page:18,anchor},closest:()=>null}),fail:value=>{fail=value;},detach:()=>{connected=false;}};
}

test('reader keeps a separated picture caption with its original physical page',()=>{
  const f=setup();
  const html=f.seg({id:'s2','文本':'这两行正文现在连在一起。',source_caption_corrections:[{page:18,text:'原书图注'}]});
  assert.match(html,/这两行正文现在连在一起。<details><summary>查看原页图注<\/summary><p>原书图注.*#page=18/s);
});

test('report and reader enter the same paragraph review; editing and comparison enable confirmation',async()=>{
  const f=setup();
  const html=f.seg({id:'s2',source_page:18,source_layout_issue:'mixed_columns','文本':'旧句'});
  assert.match(html,/data-page="18" data-anchor="s2" onclick="ColumnReview.open\(this\)">核对这一段/);
  await f.open('s2');
  assert.match(f.body.innerHTML,/本页可用的正文.*<details class="column-optional-review page-review-saved-body"><summary>需要时核对剩余文字/s);
  assert.match(f.body.innerHTML,/<label for="columnReviewText">修正本段文字<\/label>/);
  assert.doesNotMatch(f.body.innerHTML,/<details class="column-manual"|columnReviewChecked/);
  assert.equal(f.body.innerHTML.match(/<textarea[^>]+>([^<]*)<\/textarea>/)[1].trim(),'');
  assert.match(f.body.innerHTML,/<p class="column-original-lines">左栏甲右栏乙<\/p>/);
  assert.doesNotMatch(f.body.innerHTML,/核对后的段落/);
  assert.match(f.body.innerHTML,/value="1" selected/);
  assert.match(f.body.innerHTML,/已分开的前一段/);
  assert.match(f.body.innerHTML,/打开 PDF 第 18 页/);
  await f.review.save('confirmed');assert.equal(f.calls.post.length,0);
  assert.match(f.body.innerHTML,/填入原识别稿/);
  f.review.copyOriginal();assert.equal(f.editor.value,'左栏甲右栏乙');assert.equal(f.confirm.disabled,true);
  assert.equal(f.copy.hidden,true);assert.equal(f.draftNote.hidden,false);
  f.review.edit('');assert.equal(f.copy.hidden,false);assert.equal(f.draftNote.hidden,true);
  f.review.edit('左栏甲 右栏乙');assert.equal(f.confirm.disabled,true);
  f.review.edit('关节灵活性、身体稳定性、动作控制和高质量的');
  assert.equal(f.confirm.disabled,true);assert.equal(f.incomplete.hidden,false);
  await f.review.save('confirmed');assert.equal(f.calls.post.length,0);
  f.review.edit('已按原页分栏顺序修正的完整段落。');assert.equal(f.confirm.disabled,false);
  assert.equal(f.incomplete.hidden,true);
  f.review.select(0);f.review.select(1);
  assert.match(f.body.innerHTML,/已按原页分栏顺序修正的完整段落/);
  assert.doesNotMatch(f.body.innerHTML,/id="columnReviewSave"[^>]*disabled/);
  await f.review.save('confirmed');
  assert.deepEqual(f.calls.post,[{code:'T01',page:18,action:'confirmed',anchor:'s2',revision:'v1',text:'已按原页分栏顺序修正的完整段落。',confirmed:true}]);
  assert.match(f.body.innerHTML,/已确认的段落/);assert.match(f.body.innerHTML,/重新核对本段/);
  const saved=f.seg({id:'s2',source_page:18,column_review_status:'confirmed','文本':'已按原页分栏顺序修正的完整段落。'});
  assert.match(saved,/本段已对照原页确认。/);assert.match(saved,/data-anchor="s2" onclick="ColumnReview.open\(this\)">查看处理记录/);
  f.review.next();assert.match(f.body.innerHTML,/修正本段文字/);
  f.review.select(1);await f.review.save('pending');
  assert.equal(f.calls.post[1].anchor,'s2');assert.equal(f.calls.post[1].revision,'v1x');
  assert.match(f.body.innerHTML,/<div class="column-manual">/);
  assert.match(f.body.innerHTML,/<textarea[^>]+>\s*已按原页分栏顺序修正的完整段落。<\/textarea>/);
  await f.review.close();assert.equal(f.calls.report,1);assert.equal(f.state.bookCache.T01,undefined);
});

test('a localized formula shows the specific concern and cannot confirm the incomplete text',async()=>{
  const formula={...row('s1'),text:'身高（m）',original_text:'身高（m）',issue_kind:'formula',
    reason:'核对身高和单位的上标。'};
  const f=setup({segments:[formula]});await f.open();
  assert.match(f.body.innerHTML,/核对身高和单位的上标/);
  f.review.copyOriginal();assert.equal(f.confirm.disabled,true);
  f.review.edit('身高²（m²）');assert.equal(f.confirm.disabled,false);
  await f.review.save('confirmed');
  assert.equal(f.calls.post[0].text,'身高²（m²）');
});

test('ignore excludes unsaved text; restoring the same paragraph makes it pending again',async()=>{
  const f=setup();
  f.state.curView.view='book';
  await f.open('s1');f.review.edit('还没有核对的草稿');await f.review.save('ignored');
  assert.deepEqual(f.calls.post[0],{code:'T01',page:18,anchor:'s1',revision:'v1',action:'ignored'});
  assert.match(f.body.innerHTML,/恢复待核对/);assert.doesNotMatch(f.body.innerHTML,/还没有核对的草稿/);
  await f.review.save('pending');assert.equal(f.calls.post[1].revision,'v1x');
  assert.match(f.body.innerHTML,/已恢复本段提醒/);
  await f.review.close();assert.deepEqual(f.calls.book[0].slice(1,4),['T01','text','s1']);
});

test('a revision conflict prevents stale changes or confirmations until the record is reloaded',async()=>{
  const f=setup();await f.open('s1');f.fail(true);await f.review.save('ignored');
  assert.match(f.body.innerHTML,/这段已有新的处理记录/);
  await f.review.save('ignored');assert.equal(f.calls.post.length,1);
  f.fail(false);f.item.segments[0].revision='v2';await f.review.reload();await f.review.save('ignored');
  assert.equal(f.calls.post[1].revision,'v2');
});

test('resolved pages show the source and recovered text only; missing originals allow ignore only',async()=>{
  const read=setup({segments:[],group:'resolved',footnotes:['［1］原书资料'],captions:['图 1 示意'],table_count:1,
    figures_in_original:[{caption:'图 1 示意',box:[.15,.65,.4,.9]}],
    illustration_regions:[{caption:'图 2 流程',box:[.55,.50,.9,.8],labels:['训练准备','计划实施']}],
    adjacent_reading_pages:{previous:17,next:19},
    review_history:[{status:'confirmed',text:'此前人工修订'},{status:'ignored'}],verified_segments:[
    {chapter:'第一章',text:'第一章'},{chapter:'第一章',text:'已分开的前一段。'},{chapter:'篇序待定',text:'下一段。'},
  ]});await read.open();
  assert.match(read.body.innerHTML,/<h3>已按栏整理的正文<\/h3>/);
  assert.match(read.body.innerHTML,/<details class="page-review-saved-body"><summary>本页脚注与参考资料<\/summary><div class="page-review-saved-text">［1］原书资料/);
  assert.match(read.body.innerHTML,/<h4>第一章<\/h4><p>已分开的前一段。<\/p><p>下一段。<\/p>/);
  assert.doesNotMatch(read.body.innerHTML,/篇序待定/);
  assert.match(read.body.innerHTML,/本页图表说明.*图 1 示意.*本页另有 1 个表格/s);
  assert.match(read.body.innerHTML,/data-mark="0"[^>]*原页，图 1 示意/);
  assert.match(read.body.innerHTML,/图 1 示意.*图中文字可在原页阅读.*定位原图/s);
  assert.match(read.body.innerHTML,/查看本页插图（2）.*图 2 流程.*训练准备.*计划实施/s);
  assert.match(read.body.innerHTML,/href="#\/report\/T01\?column=17">接读上一页（PDF 第 17 页）/);
  assert.match(read.body.innerHTML,/href="#\/report\/T01\?column=19">接读下一页（PDF 第 19 页）/);
  assert.match(read.body.innerHTML,/此前的人工核对记录（2 段）.*当时保存的修订.*此前人工修订.*已忽略这段提醒/s);
  assert.match(read.body.innerHTML,/查看 PDF 第 18 页的分栏文字/);assert.match(read.body.innerHTML,/已分开的前一段/);
  assert.doesNotMatch(read.body.innerHTML,/保存修正|忽略本段|恢复待核对|textarea/);
  const only=setup({segments:[{...row('s1'),can_confirm:false,reason:'原页不可用'}],pdf_url:'',preview_url:''});await only.open();
  assert.match(only.body.innerHTML,/原页不可用/);assert.doesNotMatch(only.body.innerHTML,/保存修正/);
  only.review.edit('无法核对');await only.review.save('confirmed');assert.equal(only.calls.post.length,0);
  await only.review.save('ignored');assert.match(only.body.innerHTML,/本页的分栏提醒已全部处理/);
});

test('fresh page-level issues use the page reviewer and preserve their return destination',async()=>{
  const f=setup({segments:[],page_review:true});await f.open();
  assert.match(f.body.innerHTML,/处理这一页/);
  const button={dataset:{code:'T01',page:18}};await f.review.toPage(button);assert.deepEqual(f.calls.page,[[button,false]]);
});

test('shows section titles once when new imports store the printed heading separately from prose',async()=>{
  const section='3.1　康复的重要性';
  const f=setup({group:'resolved',segments:[],verified_segments:[
    {section_heading:section,chapter:section,text:'左栏正文。'},
    {section_heading:section,chapter:section,text:'右栏续文。'},
  ]});
  await f.open();
  assert.match(f.body.innerHTML,/<h4>3\.1　康复的重要性<\/h4><p>左栏正文。<\/p><p>右栏续文。<\/p>/);
});

function markedRow(anchor){
  const original='𠀀右行左行缺';
  return {...row(anchor),text:original,original_text:original,locations:[
    {start:0,end:3,text:'𠀀右行',side:'right',box:[.6,.58,.92,.61]},
    {start:3,end:5,text:'左行',side:'left',box:[.13,.62,.42,.65]},
  ]};
}
test('shows the precise original ranges in both columns and leaves unlocated text unmarked',async()=>{
  const first=markedRow('s1');
  first.locations.push({start:5,end:6,text:'缺',side:'left',box:[-.1,.32,.42,.35]},
    {start:5,end:6,text:'无',side:'left',box:[.13,.32,.42,.35]});
  const f=setup({segments:[first,row('s2')]});await f.open();
  const html=f.body.innerHTML;
  assert.equal((html.match(/class="column-page-mark"/g)||[]).length,2);
  assert.equal((html.match(/class="column-text-mark"/g)||[]).length,2);
  assert.match(html,/data-side="right" data-mark="0" aria-pressed="true"/);
  assert.match(html,/旧文字在这里从右栏接到左栏/);
  assert.match(html,/识别稿把右栏的“𠀀右行”接到了左栏的“左行”/);
  assert.match(html,/其余文字需对照整页/);
  assert.match(html,/<small>左栏<\/small>左行<\/button>缺/);
  f.review.edit('编辑中的段落');f.review.select(1);
  assert.match(f.body.innerHTML,/无法准确定位/);assert.doesNotMatch(f.body.innerHTML,/column-page-mark|column-text-mark|旧文字在这里/);
  f.review.select(0);assert.match(f.body.innerHTML,/编辑中的段落/);
  assert.equal(f.calls.post.length,0);
});

test('clicks on a page line or original phrase select the same mark without changing the editor',async()=>{
  const first=markedRow('s1'),f=setup({segments:[first]});await f.open();
  function button(i){return {dataset:{mark:String(i)},state:'false',setAttribute(key,value){this.state=value;},
    getBoundingClientRect(){return {top:100+i*30};},offsetHeight:8,offsetTop:500+i*20};}
  const boxes=[button(0),button(1)],words=[button(0),button(1)];
  const pick=(list,sel)=>list[Number(sel.match(/data-mark="(\d+)"/)?.[1])];
  const preview={scrollTop:0,clientHeight:150,querySelector:sel=>pick(boxes,sel)};
  const trace={scrollTop:0,clientHeight:40,getBoundingClientRect:()=>({top:85}),querySelector:sel=>pick(words,sel)};
  const miss={hidden:true},img={};
  f.body.querySelector=sel=>({'#columnPagePreview':preview,'.column-original-lines':trace,'.column-unlocated':miss}[sel]);
  f.body.querySelectorAll=sel=>sel==='[data-mark]'?[...boxes,...words]:[...boxes,...words].filter(b=>b.state==='true');
  f.body.contains=node=>node===img;
  f.review.pageLoaded(img);assert.equal(preview.scrollTop,429);
  f.review.locate(1,'page');assert.equal(preview.scrollTop,449);assert(trace.scrollTop>0);
  assert.equal(words[1].state,'true');assert.equal(boxes[0].state,'false');
  f.review.locate(0,'text');assert.equal(preview.scrollTop,429);assert.equal(boxes[0].state,'true');assert.equal(words[1].state,'false');
  f.review.locateCaret({value:first.text,selectionStart:4});assert.equal(boxes[1].state,'true');
  f.review.locateCaret({value:first.text,selectionStart:6});assert(miss.hidden===false&&words.every(b=>b.state==='false'));
  f.review.recenter();assert.equal(boxes[1].state,'true');assert.equal(miss.hidden,true);
  const edited='已经改过的稿件';f.review.edit(edited);
  f.review.locateCaret({value:edited,selectionStart:0});assert.equal(boxes[1].state,'true');
  f.review.locate(0,'text');assert.equal(boxes[0].state,'true');
  await f.review.reload();assert(f.body.innerHTML.includes(edited));assert.equal(f.calls.post.length,0);
});

test('zoom follows the selected column in both axes and fits the page again without resetting the draft',async()=>{
  const f=setup({segments:[markedRow('s1')]});await f.open();
  assert.match(f.body.innerHTML,/column-zoom"[^>]*aria-pressed="false"[^>]*>放大当前栏/);
  const zoom={setAttribute(name,value){this[name]=value;}},css=new Map();
  const preview={clientWidth:400,clientHeight:300,scrollTop:0,scrollLeft:0,
    classList:{toggle(name,enabled){css.set(name,enabled);}},
    querySelector(sel){
      const right=sel.includes('"0"'),scale=css.get('is-zoomed')?2:1;
      return {offsetLeft:(right?235:50)*scale,offsetWidth:110*scale,offsetTop:(right?530:570)*scale,offsetHeight:12*scale};
    }};
  f.body.querySelector=sel=>sel==='#columnPagePreview'?preview:null;f.body.querySelectorAll=()=>[];f.body.contains=node=>node===zoom;
  f.review.edit('这段修改尚未保存');f.review.toggleZoom(zoom);
  assert.equal(zoom.textContent,'显示双栏');assert.equal(zoom['aria-pressed'],'true');assert.equal(preview.scrollLeft,380);assert.equal(preview.scrollTop,922);
  f.review.locate(1,'text');assert.equal(preview.scrollLeft,10);assert.equal(preview.scrollTop,1002);
  f.review.toggleZoom(zoom);assert.equal(preview.scrollLeft,0);assert.equal(preview.scrollTop,426);
  assert.equal(zoom.textContent,'放大当前栏');assert.equal(zoom['aria-pressed'],'false');
  await f.review.reload();assert.match(f.body.innerHTML,/这段修改尚未保存/);assert.equal(f.calls.post.length,0);
});

function reportRoute(group,page=18){
  const events={click:0,open:false,messages:[]};
  const element=tag=>({tag,children:[],setAttribute(name,value){this[name]=value;},appendChild(node){this.children.push(node);}});
  const ctx={document:{createElement:element},URLSearchParams};
  runInNewContext(fn('columnReviewGroups')+'\n'+fn('pageReviewPdf')+'\n'+fn('showReportColumn'),ctx);
  const report={code:'T01',source_pages:45,has_original_pdf:true,column_review:{[group]:[page]}};
  const section={get open(){return events.open;},set open(value){events.open=value;},querySelector:sel=>sel===`button[data-page="${page}"]`?{click(){events.click++;}}:null};
  const host={querySelector:sel=>sel===`[data-column-review="${group}"]`?section:sel==='.page-head'?{after(node){events.messages.push(node);}}:null};
  return {events,open:requested=>ctx.showReportColumn(host,report,requested)};
}
test('report links open the requested page in its current group, including resolved pages',()=>{
  for(const group of ['unresolved','partial','handled','resolved']){
    const r=reportRoute(group);r.open('18');
    assert.equal(r.events.open,true);assert.equal(r.events.click,1);assert.deepEqual(r.events.messages,[]);
  }
});
test('links without a current reminder only show its physical PDF when available; invalid parameters do nothing',()=>{
  const r=reportRoute('resolved');
  for(const invalid of ['',null,'0','18.5','-2','1<script>','9999999'])r.open(invalid);
  assert.equal(r.events.click,0);assert.deepEqual(r.events.messages,[]);
  r.open('33');r.open('66');
  const [inRange,outOfRange]=r.events.messages;
  assert.match(inRange.textContent,/没有 PDF 第 33 页的分栏提醒/);assert.equal(inRange.children.length,1);assert.equal(inRange.children[0].tag,'a');
  assert.match(inRange.children[0].href,/#page=33$/);assert.equal(outOfRange.children.length,0);assert.equal(r.events.click,0);
});

test('returning to an updated report keeps expanded groups and focuses the next review',async()=>{
  for(const removed of [false,true]){
    const f=setup(),focused=[];
    const makeGroup=(key,pages,open=false,scrollTop=0)=>{
      const list={scrollTop},buttons=pages.map(page=>({dataset:{page},focus(){focused.push(page);},scrollIntoView(){}}));
      return {dataset:{columnReview:key},open,list,querySelectorAll:()=>buttons,
        querySelector:sel=>sel==='.rp-page-links'?list:buttons.find(b=>sel.includes('"'+b.dataset.page+'"'))};
    };
    const old=makeGroup('unresolved',[12,18,27],true,37),other=makeGroup('partial',[4,9],true,22);
    const updated=removed?[makeGroup('partial',[4,9]),makeGroup('handled',[18])]:
      [makeGroup('unresolved',[12,27]),makeGroup('partial',[4,9])];
    f.view.querySelector=()=>({dataset:{reportCode:'T01'},querySelectorAll:()=>updated});
    await f.review.open({dataset:{code:'T01',page:18,anchor:'s1'},getBoundingClientRect:()=>({top:200}),
      closest:sel=>sel==='.book-report-content'?{querySelectorAll:()=>[old,other]}:sel==='[data-column-review]'?old:null});
    await f.review.save('ignored');await f.review.close();
    assert.equal(f.calls.report,1);
    assert.deepEqual(focused,[removed?4:27]);
    const partial=updated.find(g=>g.dataset.columnReview==='partial');
    assert.equal(partial.open,true);assert.equal(partial.list.scrollTop,22);
    if(!removed){assert.equal(updated[0].open,true);assert.equal(updated[0].list.scrollTop,37);}
  }
});
