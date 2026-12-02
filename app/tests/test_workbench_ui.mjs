import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';
import test from 'node:test';
const source=readFileSync(new URL('../static/workspace.js',import.meta.url),'utf8');
const extract=(a,b)=>source.slice(source.indexOf(a),source.indexOf(b,source.indexOf(a)));
function materialRail(){
  const ctx={e:value=>String(value).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;'),
    attrs:data=>' data-id="'+data.id+'"',btn:label=>'<button>'+label+'</button>',projectMaterialTitle:asset=>asset.title};
  runInNewContext(extract('  function explicitDraftScope(', '  function sceneWorkflow(')+extract('  function materialPending(', '  function projectMaterialTitle(')+extract('  function deliverySourceState(', '  function renderMarketingReview(')+extract('  function workbenchMaterials(', '  function workbenchSupport(')+'\nthis.render=workbenchMaterials;',ctx);
  return ctx.render;
}
const item=(id,status='adopted')=>({asset_id:id,status,current_status:'approved',evidence_valid:true,snapshot:{title:id,book:'来源书'}});
test('the manuscript rail follows its citation scope rather than inflating the count with all collected material',()=>{
  const render=materialRail(),project={draft_refs_confirmed:true,draft_asset_ids:['cited'],items:[item('cited'),item('unused'),item('candidate','selected')]};
  const before=JSON.stringify(project),html=render(project);
  assert.match(html,/本稿素材 <span>1<\/span>/);assert.match(html,/data-id="cited"/);
  assert.doesNotMatch(html,/data-id="unused"|data-id="candidate"/);assert.equal(JSON.stringify(project),before);
});
test('withdrawn or stale cited material stays visible with a warning and the existing source-detail action',()=>{
  const render=materialRail(),withdrawn=item('withdrawn','not_fit'),stale={...item('stale'),stale:true};
  const html=render({draft_refs_confirmed:true,draft_asset_ids:['withdrawn','stale'],items:[withdrawn,stale]});
  assert.match(html,/引用需调整/);assert.match(html,/需更新引用/);assert.equal((html.match(/Studio.openMaterialDetail/g)||[]).length,2);
});
test('unscoped manuscripts show adopted material only and escape content in the compact rail',()=>{
  const render=materialRail(),used=item('used');used.snapshot.title='<img src=x onerror=alert(1)>';
  const html=render({items:[used,item('candidate','selected')]});
  assert.match(html,/&lt;img/);assert.doesNotMatch(html,/<img|data-id="candidate"/);assert.match(html,/出处已核对/);
});
