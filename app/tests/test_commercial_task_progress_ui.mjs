import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';
import test from 'node:test';

const source=readFileSync(new URL('../static/app.js',import.meta.url),'utf8');
const context={arr:value=>Array.isArray(value)?value:[],esc:String,num:String};
runInNewContext(source.slice(source.indexOf('const JobQualityReview='),source.indexOf('\nasync function delJob(')),context);
for(const name of ['stepIcon','renderJob']){
  const start=source.indexOf(`function ${name}(`);
  runInNewContext(source.slice(start,source.indexOf('\n}\n',start)+2),context);
}
const draw=(job,open=false)=>{
  const view={querySelector:()=>({open})};
  context.renderJob(view,{kind:'upload',status:'running',progress:42,...job});
  return view.innerHTML;
};

test('real batch counts describe the active stage, independently from overall progress',()=>{
  const html=draw({steps:[{key:'entities',status:'running',detail:'正在检查第 3 批，共 8 批。'}]});
  assert.match(html,/整理名称 · 第 3 \/ 共 8 批/);
  assert.match(html,/总进度 42%/);
  assert.match(html,/批次为当前阶段的处理进度/);
  assert.match(html,/aria-valuemin="0" aria-valuemax="100" aria-valuenow="42"/);
});

test('unknown or invalid batch totals never become a fabricated batch counter',()=>{
  for(const detail of ['', '正在准备请求。', '正在检查第 4 批，共 0 批。']){
    const html=draw({steps:[{key:'entities',status:'running',detail}]}).split('<details class="job-step-details"')[0];
    assert.match(html,/<b>整理名称<\/b>/);
    assert.doesNotMatch(html,/第 \d|共 \d|批次/);
  }
});

test('saving replaces the batch counter without pretending there is another batch',()=>{
  const html=draw({steps:[{key:'entities',status:'running',detail:'正在核对并保存结果。'}]}).split('<details class="job-step-details"')[0];
  assert.match(html,/整理名称 · 正在核对并保存结果/);
  assert.doesNotMatch(html,/第 \d|共 \d/);
});

test('step detail is collapsed initially and a reader choice survives progress refresh',()=>{
  const job={steps:[{key:'entities',status:'running',detail:'正在检查第 1 批，共 2 批。'}]};
  assert.match(draw(job),/data-job-steps><summary>处理步骤/);
  assert.match(draw(job,true),/data-job-steps open><summary>处理步骤/);
});

test('optional marketing omission is explained as on-demand work rather than failure',()=>{
  const html=draw({status:'done',outputs:{marketing:'not_requested'},steps:[{key:'marketing',status:'skipped',detail:'本次未安排。'}]});
  assert.match(html,/营销资料为按需生成项，本次任务未启用；可在营销资料页生成/);
  assert.doesNotMatch(html,/banner red job-notice|role="progressbar"/);
});

test('a specific marketing skip reason remains visible',()=>{
  const html=draw({status:'done',steps:[{key:'marketing',status:'skipped',detail:'缺少可用正文，请先检查来源文件。'}]});
  assert.match(html,/缺少可用正文，请先检查来源文件/);
  assert.doesNotMatch(html,/本次任务未启用/);
});

test('partial project tasks show a terminal summary instead of promising continued background work',()=>{
  const html=draw({kind:'project_assist',status:'partial',steps:[]});
  assert.match(html,/本次只完成了部分内容/);
  assert.doesNotMatch(html,/任务在后台处理|role="progressbar"/);
});


test('source-book snapshot is not claimed as the output of a marketing or partial task',()=>{
  const marketing=draw({kind:'marketing',status:'done',book_code:'B1',source_book:{code:'B1',segments:77}});
  assert.match(marketing,/<h2>营销资料已更新<\/h2>/);
  assert.match(marketing,/当前图书保留 77 段正文/);
  assert.doesNotMatch(marketing,/已提取 77/);
  const partial=draw({status:'partial',book_code:'B1',source_book:{code:'B1',segments:77}});
  assert.match(partial,/<h2>已保留部分处理结果<\/h2>/);
  assert.doesNotMatch(partial,/已提取 77|<h2>图书已入库/);
});

test('historical evidence failures point to system generation and leave PDF review separate',()=>{
  const warning='可回查原文：7 条主题、0 条核心概念、7 条关键事实。未完成：核心概念。';
  const html=draw({kind:'upload_supplement',status:'partial',book_code:'B1',source_book:{code:'B1',segments:411},
    retryable:true,retry_label:'重新生成核心概念',retry_parts:['understanding'],page_review_status:{total:9,pending:9},
    warnings:['⚠ '+warning],steps:[{key:'themes',status:'partial',detail:warning}],
    reading_outcomes:[{key:'themes',label:'主题',count:7,complete:true},
      {key:'concepts',label:'核心概念',count:0,complete:false,reason:'候选内容未通过原文核验'},
      {key:'facts',label:'关键事实',count:7,complete:true}]});
  const summary=html.split('<details class="job-step-details"')[0];
  assert.match(summary,/核心概念 · 候选内容未通过原文核验/);
  assert.match(summary,/重新生成核心概念/);
  assert.match(summary,/可由系统用已入库正文/);
  assert.match(summary,/#\/report\/B1/);
  assert.doesNotMatch(summary,/banner red|未完成：核心概念/);
  assert.match(html,/原始处理记录/);
});

test('an empty result after completed evidence checks needs no retry',()=>{
  const html=draw({status:'done',book_code:'B1',source_book:{code:'B1',segments:36},
    reading_outcomes:[{key:'concepts',label:'核心概念',count:0,complete:true}]});
  assert.match(html,/核心概念 · 暂未找到可回查原文的条目/);
  assert.match(html,/本次未找到条目的项目已完成检查/);
  assert.doesNotMatch(html,/retryJob|banner red/);
});

test('a resolved historical content warning is shown only in the original record',()=>{
  const warning='可回查原文：7 条主题、0 条核心概念、7 条关键事实。未完成：核心概念。';
  const html=draw({kind:'upload_supplement',status:'partial',book_code:'B1',
    warnings:['⚠ '+warning],steps:[{key:'themes',status:'partial',detail:warning}],
    reading_outcomes:[{key:'concepts',label:'核心概念',count:0,complete:true}]});
  const summary=html.split('<details class="job-step-details"')[0];
  assert.match(summary,/当前内容已完成检查/);
  assert.match(summary,/核心概念 · 暂未找到可回查原文的条目/);
  assert.doesNotMatch(summary,/未完成：核心概念|banner red|retryJob/);
  assert.match(html,/未完成：核心概念/);
});

test('upload result sends concrete decisions to one checklist and leaves machine diagnostics in the report',()=>{
  const html=draw({status:'partial',book_code:'B1',source_book:{code:'B1',segments:411},
    review_queue:{items:[{id:'page:52'}],diagnostics_count:3},
    warnings:['存在普通分栏识别问题'],review_actions:[{kind:'columns',label:'4 页分栏待核对'}],
    page_review_status:{total:9,pending:9}});
  const summary=html.split('<details class="job-step-details"')[0];
  assert.match(summary,/href="#\/report\/B1\?review=1">开始核对 1 项/);
  assert.match(summary,/查看内容成果/);
  assert.match(summary,/部分内容仍待识别/);
  assert.doesNotMatch(summary,/4 页分栏待核对|处理页面检查|普通分栏识别问题/);
  assert.match(html,/普通分栏识别问题|原始处理记录/);
});
