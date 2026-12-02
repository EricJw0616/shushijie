import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';
import test from 'node:test';
const source=readFileSync(new URL('../static/app.js',import.meta.url),'utf8');
const functionCode=name=>{const start=source.indexOf('function '+name+'(');return source.slice(start,source.indexOf('\n}\n',start)+2);};
const escape=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function overview(data){
  const host={innerHTML:''},context={state:{detailTab:'overview',book:data},document:{getElementById:()=>host},arr:x=>Array.isArray(x)?x:[],num:x=>String(x??'—'),esc:escape,keNames:()=>[],pubFound:()=>({found:8,all:19}),howToUseHtml:()=>'',mktNormalize:()=>[]};
  runInNewContext(functionCode('mktServerGroups')+'\n'+functionCode('drawDetailTab'),context);
  context.drawDetailTab();return host.innerHTML;
}

test('book preview presents real quotes with source navigation and excludes rejected marketing material',()=>{
  const html=overview({row:{code:'B1',segments:10},understanding:{quotes:[{quote:'真实原句 <待核对>',seg:'B1-01-P01'}]},marketing_rows:[{id:'approved',key:'leads',title:'选题',text:'已确认资料',status:'approved'},{id:'review',key:'leads',title:'选题',text:'待核对资料',status:'review'},{id:'rejected',key:'leads',title:'选题',text:'已剔除的内容不应进入预览',status:'rejected'}]});
  assert.match(html,/真实原句 &lt;待核对&gt;/);
  assert.match(html,/href="#\/book\/B1\/text\/B1-01-P01\?t=/);
  assert.match(html,/营销资料 <b>2<\/b>/);
  assert.match(html,/已确认资料/);assert.match(html,/待核对资料/);
  assert.doesNotMatch(html,/已剔除的内容不应进入预览/);
  assert.match(html,/class="status ok">已确认/);assert.match(html,/class="status wait">待确认/);
  assert.match(html,/data-book-preview-panel="quotes">/);
  assert.match(html,/data-book-preview-panel="marketing" hidden/);
});

test('marketing preview defaults to visible when quotes are absent and unknown status remains unconfirmed',()=>{
  const html=overview({row:{code:'B1'},marketing_rows:[{id:'unknown',key:'leads',title:'选题',text:'只有草稿'}]});
  assert.match(html,/data-book-preview-panel="quotes" hidden/);
  assert.match(html,/data-book-preview-panel="marketing">/);
  assert.match(html,/class="status wait">待确认/);
  assert.doesNotMatch(html,/class="status ok">已确认/);
});

test('an empty book offers read-only navigation and does not pretend preview material exists',()=>{
  const html=overview({row:{code:'B1'},understanding:{processing:{quotes:{status:'done'}}}});
  assert.match(html,/本次未找到摘录/);assert.match(html,/href="#\/book\/B1\/text"/);
  assert.doesNotMatch(html,/book-quote-preview|book-marketing-preview/);
});

test('CSV export uses explicit selected codes rather than silently exporting every filtered book',async()=>{
  let blob,clicks=0;
  const context={Blob,URL:{createObjectURL:value=>(blob=value,'blob:test'),revokeObjectURL(){}},setTimeout:fn=>fn(),toast(){},document:{createElement:()=>({click(){clicks++;},remove(){}}),body:{appendChild(){}}},state:{libFilters:{q:'甲'},books:[{code:'B1',book:'甲书',status:'ready'},{code:'B2',book:'乙书',status:'pending',review_actions:[{label:'待核对'}]}]}};
  runInNewContext(functionCode('bookStatusText')+'\n'+functionCode('exportLibraryCsv'),context);
  context.exportLibraryCsv(['B2']);const selected=await blob.text();
  assert.match(selected,/B2,乙书/);assert.doesNotMatch(selected,/B1,甲书/);assert.equal(clicks,1);
  context.exportLibraryCsv();const filtered=await blob.text();
  assert.match(filtered,/B1,甲书/);assert.doesNotMatch(filtered,/B2,乙书/);
  context.exportLibraryCsv([]);assert.equal((await blob.text()).trim().split('\r\n').length,1,'empty explicit selection never falls back to all books');
});
