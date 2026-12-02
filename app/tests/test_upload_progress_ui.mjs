import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';
import test from 'node:test';

const source = readFileSync(new URL('../static/app.js', import.meta.url), 'utf8');
const context = {arr: value => Array.isArray(value) ? value : [], esc: String, num: String};
runInNewContext(source.slice(source.indexOf('const JobQualityReview='),source.indexOf('\nasync function delJob(')),context);
for (const name of ['probeLine', 'stepIcon', 'renderJob']) {
  const start = source.indexOf(`function ${name}(`);
  runInNewContext(source.slice(start, source.indexOf('\n}\n', start) + 2), context);
}

test('preflight reports page count and when scanning starts without showing sampled characters', () => {
  const message = context.probeLine({format: 'pdf', pages: 244, text: {han: 941},
    title: '我情愿做老儿童', title_source: '封面页'});
  assert.match(message, /文件共 244 页/);
  assert.match(message, /开始入库.*读取全文.*扫描页/);
  assert.match(message, /书名取自封面页/);
  assert.doesNotMatch(message, /941|汉字/);
});

test('OCR page progress is visible separately from overall import progress', () => {
  const view = {};
  const detail = '正在识别扫描页（OCR），已处理 5/13 页。';
  context.renderJob(view, {kind: 'upload', status: 'running', progress: 8,
    steps: [{key: 'parse', status: 'running', detail}]});
  assert.ok(view.innerHTML.includes(`<b>${detail}</b>`));
  assert.equal(view.innerHTML.split(detail).length, 2);
  assert.match(view.innerHTML, /总进度 8%/);
});

test('completed upload reports the current page count and keeps the original reading note in history', () => {
  const view = {};
  const detail = '已检查 PDF 292 页。5 页未读到可用文字。';
  const job = {kind: 'upload', status: 'done', book_code: 'B70', result: {status: 'pending'},
    steps: [{key: 'parse', status: 'done', detail}, {key: 'store', status: 'done', detail: '已保存，部分内容待核对。'}]};
  const main = pending => {
    context.renderJob(view, {...job, page_review_status: {total: 6, pending, review_pending: pending > 0}});
    return view.innerHTML.split('<details class="job-step-details"')[0];
  };
  const open = main(1);
  assert.match(open, /1 页需要查看/);
  assert.match(open, /href="#\/report\/B70"/);
  assert.doesNotMatch(open, /5 页未读到/);
  const handled = main(0);
  assert.doesNotMatch(handled, /页需要查看|部分内容待核对/);
  assert.ok(view.innerHTML.includes(detail));
});

test('a partial import offers the extracted book and keeps its separate review link', () => {
  const view = {};
  context.renderJob(view, {
    kind: 'upload', status: 'partial', book_code: 'B70',
    source_book: {code: 'B70', segments: 8},
    review_actions: [{kind: 'pages', label: '1 页待查看'}],
    page_review_status: {total: 1, pending: 1}, steps: [],
  });
  assert.match(view.innerHTML, /当前图书保留 8 段正文/);
  assert.match(view.innerHTML, /href="#\/report\/B70">处理页面检查/);
  for (const href of ['#/book/B70/text','#/content/B70','#/qa/book/B70','#/campaigns?book=B70']) {
    assert.ok(view.innerHTML.includes('href="'+href+'"'));
  }
  context.renderJob(view, {kind: 'upload', status: 'failed', book_code: 'B70', steps: []});
  assert.doesNotMatch(view.innerHTML, /用这本书工作|用这本书创作/);
});
