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
