/* One compact record per project; full content lives in the project workspace. */
'use strict';
window.ProjectRecords=(function(){
  const R={q:'',kind:'',scene:'',offset:0,limit:20,total:0,request:0,host:null,initialized:false,views:{},density:'comfortable',items:[],positions:{},selectedId:'',previewRequest:0,previewOpen:false,previewData:null,previewError:'',previewLoading:false,previewTrigger:null,inertNodes:[]};
  const STORAGE='bookworld.work-projects';
  const FUNCTIONS={
    editorial:{title:'选题策划',eyebrow:'EDITORIAL PLANNING',description:'继续选材、修改稿件与查看版本。',history:'选题项目记录'},
    marketing:{title:'营销策划',eyebrow:'MARKETING PROJECTS',description:'继续制作，或查看已有内容。',history:'全部项目'}
  };
  function viewKey(kind){return kind||'all';}
  function normalizedKind(kind){return kind==='editorial'||kind==='marketing'?kind:'';}
  function filterState(value){return {q:value&&typeof value.q==='string'?value.q:'',scene:value&&typeof value.scene==='string'?value.scene:'',offset:Math.max(0,Math.floor(Number(value&&value.offset)||0))};}
  function saved(){try{const v=JSON.parse(sessionStorage.getItem(STORAGE)||'null');return v&&typeof v==='object'?v:null;}catch(_){return null;}}
  function restoreViews(){const previous=saved();if(!previous)return;R.density=previous.density==='compact'?'compact':'comfortable';R.positions=previous.positions&&typeof previous.positions==='object'?previous.positions:{};['all','editorial','marketing'].forEach(function(key){if(previous.views&&previous.views[key])R.views[key]=filterState(previous.views[key]);});const key=viewKey(normalizedKind(previous.kind));if(!R.views[key])R.views[key]=filterState(previous);}
  function remember(){R.views[viewKey(R.kind)]={q:R.q,scene:R.scene,offset:R.offset};try{sessionStorage.setItem(STORAGE,JSON.stringify({density:R.density,kind:R.kind,q:R.q,scene:R.scene,offset:R.offset,views:R.views,positions:R.positions}));}catch(_){}}
  function listUrl(kind){return '#/records'+(kind?'/'+kind:'');}
  function returnUrl(kind){const previous=R.initialized?R:saved();return listUrl(kind===undefined?normalizedKind(previous&&previous.kind):normalizedKind(kind));}
  function returnToList(kind){const url=returnUrl(kind);go('records',url.split('/')[2]||'');}
  function syncLocation(){const hash=listUrl(R.kind);if(location.hash!==hash){history.replaceState(null,'',hash);if(typeof state!=='undefined'){state.lastHash=hash;state.curView={view:'records',arg:R.kind};}}remember();if(window.ProjectNav&&typeof ProjectNav.sync==='function')ProjectNav.sync();}
  const e=esc;
  function count(value){return Math.max(0,Number(value)||0);}
  function label(kind){return kind==='marketing'?'营销策划':'选题策划';}
  function sceneLabel(scene){return scene==='planning'?'营销整体方案':MarketingScenes.label(scene);}
  function date(value){return String(value||'').replace('T',' ').slice(0,16)||'尚无记录';}
  function active(host,request){return request===R.request&&R.host===host&&document.getElementById('projectRecords')===host;}
  function widePreview(){return typeof window.matchMedia==='function'&&window.matchMedia('(min-width:1200px)').matches;}
  function positionKey(){return [viewKey(R.kind),R.scene,R.q,R.offset].join('|');}
  function rememberPosition(){
    if(!R.host||document.getElementById('projectRecords')!==R.host)return;
    const list=R.host?.querySelector('#recordResults');if(!list)return;
    R.positions[positionKey()]={id:R.selectedId,scrollTop:list.scrollTop};
  }
  function highlightSelection(){
    R.host?.querySelectorAll('[data-record-id]').forEach(row=>row.classList.toggle('is-selected',row.dataset.recordId===R.selectedId));
    R.host?.querySelectorAll('[data-preview-id]').forEach(button=>button.setAttribute('aria-pressed',String(button.dataset.previewId===R.selectedId)));
  }
  function restorePreviewBackground(){
    R.inertNodes.forEach(([node,value])=>{node.inert=value;});R.inertNodes=[];
    if(R.previewBodyOverflow!==undefined){document.body.style.overflow=R.previewBodyOverflow;delete R.previewBodyOverflow;}
  }
  function syncPreviewMode(){
    const panel=R.host?.querySelector('#recordPreview');if(!panel)return;
    const drawer=R.previewOpen&&!widePreview();
    R.host.dataset.previewOpen=String(drawer);panel.hidden=!widePreview()&&!drawer;
    panel.setAttribute('role',drawer?'dialog':'complementary');
    if(drawer)panel.setAttribute('aria-modal','true');else panel.removeAttribute('aria-modal');
    R.host.querySelector('.record-preview-backdrop').hidden=!drawer;
    if(drawer&&!R.inertNodes.length){
      [R.host.querySelector('.records-main'),R.host.querySelector('.page-head'),document.querySelector('.sidebar'),document.querySelector('.topbar'),document.querySelector('.skip-link')].filter(Boolean).forEach(node=>{R.inertNodes.push([node,node.inert]);node.inert=true;});
      R.previewBodyOverflow=document.body.style.overflow;document.body.style.overflow='hidden';
    }else if(!drawer)restorePreviewBackground();
  }
  function previewStatus(p){
    if(!String(p.draft||'').trim())return {label:'尚无工作稿',tone:'empty'};
    if(p.draft_outdated||(p.draft_reference_issues||[]).length)return {label:'引用待核对',tone:'review'};
    return p.draft_review?{label:'已审核',tone:'ready'}:{label:'待审核',tone:'review'};
  }
  function previewContent(p){
    const status=previewStatus(p),brief=p.brief||{},items=p.items||[],adopted=items.filter(x=>x.status==='adopted').length;
    const draft=String(p.draft||'').trim(),plainDraft=draft.replace(/^[ \t]*(?:>[ \t]*)+/gm,'').replace(/^#{1,6}[ \t]+/gm,''),excerpt=plainDraft.slice(0,1200),issues=(p.draft_reference_issues||[]).length;
    const goal='<p>'+e(brief.goal||brief.topic||'尚未填写')+'</p>'+(brief.audience?'<p class="record-preview-audience">目标读者：'+e(brief.audience)+'</p>':'');
    const goalSection=draft?'<details class="record-preview-goal record-preview-goal-details"><summary>工作目标与读者</summary>'+goal+'</details>':'<section class="record-preview-goal"><h3>工作目标</h3>'+goal+'</section>';
    const draftSection='<section class="record-preview-draft"><h3>稿件节选 <small>已保存内容</small></h3>'+(draft?'<p>'+e(excerpt)+(plainDraft.length>1200?'…':'')+'</p>':'<p class="record-preview-empty">还没有保存的工作稿，可进入项目继续选材和制作。</p>')+'</section>';
    return '<div class="record-preview-meta"><span class="record-stage-label record-tone-'+status.tone+'"><i aria-hidden="true"></i>'+e(status.label)+'</span><span>更新于 '+e(date(p.updated_at))+'</span></div>'+
      '<h2 id="recordPreviewTitle">'+e(p.title||'未命名项目')+'</h2><div class="record-preview-counts"><span>素材 <b>'+items.length+'</b></span><span>已选 <b>'+adopted+'</b></span><span>稿件引用 <b>'+(p.draft_asset_ids||[]).length+'</b></span></div>'+
      '<div class="record-preview-body">'+
      (issues?'<p class="record-preview-warning">有 '+issues+' 处引用需要核对，当前稿件不可视为已审核。</p>':'')+
      (draft?draftSection+goalSection:goalSection+draftSection)+'</div>'+
      '<footer class="record-preview-actions"><a class="btn primary" href="'+e(projectUrl(p,draft?'results':items.length?'materials':'task'))+'" data-id="'+e(p.id)+'" data-kind="'+e(p.kind)+'" data-section="'+(draft?'results':items.length?'materials':'task')+'" data-edit="'+!!draft+'" onclick="return ProjectRecords.openPreviewProject(event,this)">'+(draft?'继续编辑':'继续制作')+'</a><a class="btn ghost" href="'+e(projectUrl(p,p.kind==='marketing'?'sources':'materials'))+'" data-id="'+e(p.id)+'" data-kind="'+e(p.kind)+'" data-section="'+(p.kind==='marketing'?'sources':'materials')+'" onclick="return ProjectRecords.openPreviewProject(event,this)">查看素材</a></footer>';
  }
  function renderPreview(){
    const panel=R.host?.querySelector('#recordPreview');if(!panel)return;
    const focused=panel.contains(document.activeElement)?document.activeElement.getAttribute('aria-label'):null;
    const index=R.items.findIndex(p=>p.id===R.selectedId),item=R.items[index];
    panel.setAttribute('aria-busy',String(R.previewLoading));
    panel.innerHTML='<header class="record-preview-heading"><span>项目预览'+(index>=0?' · '+(index+1)+' / '+R.items.length:'')+'</span><div><button type="button" class="record-preview-arrow" aria-label="预览上一项目" onclick="ProjectRecords.stepPreview(-1)"'+(index<=0?' disabled':'')+'>↑</button><button type="button" class="record-preview-arrow" aria-label="预览下一项目" onclick="ProjectRecords.stepPreview(1)"'+(index<0||index>=R.items.length-1?' disabled':'')+'>↓</button><button type="button" class="record-preview-close" aria-label="关闭项目预览" onclick="ProjectRecords.closePreview()">×</button></div></header>'+
      (R.previewLoading?'<p class="record-preview-message" role="status">正在读取'+e(item?.title||'项目')+'…</p>':R.previewError?'<div class="record-preview-message" role="alert"><p>'+e(R.previewError)+'</p><button type="button" class="btn sm" onclick="ProjectRecords.retryPreview()">重新加载预览</button></div>':R.previewData?previewContent(R.previewData):'<div class="record-preview-message"><p>'+(R.items.length?'选择一个项目，预览稿件和素材。':'暂无可预览的项目。')+'</p></div>');
    syncPreviewMode();
    if(focused)Array.from(panel.querySelectorAll('button[aria-label]')).find(button=>button.getAttribute('aria-label')===focused&&!button.disabled)?.focus({preventScroll:true});
  }
  async function selectPreview(id,trigger){
    if(!R.items.some(p=>p.id===id)||!/^prj-[a-f0-9]{16}$/.test(id))return;
    const host=R.host,request=++R.previewRequest;
    R.selectedId=id;R.previewData=null;R.previewError='';R.previewLoading=true;
    if(trigger)R.previewTrigger=trigger;
    const drawer=!widePreview();R.previewOpen=drawer;
    highlightSelection();rememberPosition();remember();renderPreview();
    if(drawer)host.querySelector('#recordPreview').focus({preventScroll:true});
    try{
      const response=await jget('/api/projects/'+encodeURIComponent(id));
      if(R.host!==host||document.getElementById('projectRecords')!==host||R.selectedId!==id||request!==R.previewRequest)return;
      if(response.ok===false||!response.project||response.project.id!==id)throw new Error(response.error||'项目预览暂时不可用');
      R.previewData=response.project;
    }catch(err){if(R.host!==host||document.getElementById('projectRecords')!==host||R.selectedId!==id||request!==R.previewRequest)return;R.previewError=err.message||'项目预览暂时不可用';}
    if(R.host===host&&document.getElementById('projectRecords')===host&&request===R.previewRequest){R.previewLoading=false;renderPreview();}
  }
  function preview(button){return selectPreview(button.dataset.previewId,button);}
  function selectRow(event,row){if(event.target.closest('a,button,input,summary'))return;return selectPreview(row.dataset.id,row.parentElement.querySelector('[data-preview-id]'));}
  function retryPreview(){return selectPreview(R.selectedId);}
  function stepPreview(step){const index=R.items.findIndex(p=>p.id===R.selectedId),next=R.items[index+step];if(next)return selectPreview(next.id);}
  function closePreview(restore=true){
    const trigger=R.previewTrigger;R.previewOpen=false;++R.previewRequest;R.previewLoading=false;restorePreviewBackground();
    if(R.host&&document.getElementById('projectRecords')===R.host)syncPreviewMode();
    if(restore&&trigger?.isConnected)trigger.focus({preventScroll:true});
  }
  function previewKeydown(event){
    if(!R.previewOpen||widePreview())return;
    if(event.key==='Escape'){event.preventDefault();event.stopPropagation();closePreview();return;}
    if(event.key!=='Tab')return;
    const panel=R.host.querySelector('#recordPreview'),controls=Array.from(panel.querySelectorAll('a[href],button:not(:disabled),[tabindex="0"]')).filter(x=>x.getClientRects().length);
    const first=controls[0],last=controls[controls.length-1];
    if(event.shiftKey&&(document.activeElement===first||document.activeElement===panel)){event.preventDefault();last?.focus();}
    else if(!event.shiftKey&&(document.activeElement===last||document.activeElement===panel)){event.preventDefault();first?.focus();}
  }
  function openPreviewProject(event,el){
    if(event.ctrlKey||event.metaKey||event.shiftKey||event.altKey||event.button>0)return true;
    if(el.dataset.edit==='true'&&window.Studio?.openDraftForEdit){event.preventDefault();rememberPosition();remember();closePreview(false);Studio.openDraftForEdit(el.dataset.id,el.dataset.kind);return false;}
    return open(event,el);
  }
  window.addEventListener?.('hashchange',()=>closePreview(false));
  window.addEventListener?.('resize',()=>{
    if(!R.host||document.getElementById('projectRecords')!==R.host)return;
    if(widePreview()){R.previewOpen=false;syncPreviewMode();if(!R.previewData&&!R.previewLoading&&R.items.length)selectPreview(R.selectedId||R.items[0].id);}
    else syncPreviewMode();
  });
  function stage(p){
    const r=p.latest_run;
    if(R.kind==='marketing'){
      if(r&&['queued','running'].includes(r.status))return {tone:'running',text:r.capability==='recommend'?'正在查找素材':r.capability==='video_prompts'?'正在生成提示词':'正在生成内容',detail:''};
      if(r&&r.status==='failed')return {tone:'error',text:'需要重试',detail:''};
      if(r&&r.result_status==='insufficient_materials')return {tone:'review',text:'需要补充素材',detail:''};
      if(p.has_draft)return {tone:'ready',text:'已有内容',detail:''};
      if(count(p.adopted_count))return {tone:'review',text:'可以生成内容',detail:''};
      return {tone:'empty',text:'待选素材',detail:''};
    }
    if(r&&r.status==='failed')return {tone:'error',text:'最近生成失败',detail:p.has_draft?'已有稿件保留':'进入项目查看原因'};
    if(r&&['queued','running'].includes(r.status))return {tone:'running',text:r.status==='queued'?'生成任务排队中':'正在生成',detail:r.capability==='recommend'?'发现可用材料':r.capability==='video_prompts'?'生成提示词':'形成讨论稿'};
    if(r&&r.status==='done'&&r.result_status==='insufficient_materials')return {tone:'review',text:'未找到匹配材料',detail:'调整主题或图书范围'};
    if(r&&r.status==='done')return {tone:'ready',text:r.capability==='recommend'?'材料推荐已完成':r.capability==='video_prompts'?'已有提示词记录':'讨论稿已生成',detail:''};
    if(r&&r.status==='partial')return {tone:'review',text:'生成部分完成',detail:'进入项目查看结果'};
    if(p.has_draft)return {tone:'ready',text:'已有项目稿件',detail:'查看内容与审核状态'};
    if(count(p.export_count))return {tone:'ready',text:'已有导出记录',detail:'查看历史交付版本'};
    if(count(p.adopted_count))return {tone:'review',text:'已选用材料',detail:count(p.adopted_count)+' 条材料已采用'};
    if(count(p.item_count))return {tone:'review',text:'材料待选择',detail:count(p.item_count)+' 条材料待继续处理'};
    return {tone:'empty',text:'尚未产出',detail:'填写任务，开始选择材料'};
  }
  function projectUrl(p,section='') {return '#/'+(p.kind==='marketing'?'campaigns':'projects')+'/'+encodeURIComponent(p.id)+(section?'/'+section:'');}
  function row(p){
    const s=stage(p),b=p.brief||{};
    const scene=R.kind==='marketing'?R.scene:'',section=scene&&scene!=='planning'&&p.has_draft?'results':'',url=projectUrl(p,section),goal=b.goal||b.topic||'尚未填写工作目标';
    const feedback={used:'已记录使用',not_used:'本次未使用',needs_revision:'反馈待修改'}[p.last_outcome]||'';
    const scenes=(p.marketing_scenes||[]).map(sceneLabel).join('、'),fullDate=date(p.last_activity_at),shortDate=fullDate.length===16?fullDate.slice(5):fullDate;
    return '<div class="record-entry" data-record-id="'+e(p.id)+'"><div class="project-record-row" data-id="'+e(p.id)+'" onclick="ProjectRecords.selectRow(event,this)">'+
      '<span class="record-project"><a class="record-project-title" href="'+e(url)+'" data-id="'+e(p.id)+'" data-kind="'+e(p.kind)+'" data-scene="'+e(scene)+'" data-section="'+section+'" onclick="return ProjectRecords.open(event,this)" title="'+e(p.title||'未命名项目')+'">'+e(p.title||'未命名项目')+'</a><span class="record-project-goal">'+e(goal)+'</span></span>'+
      '<span class="record-category" title="'+e(scenes||label(p.kind))+'">'+e(scenes||label(p.kind))+'</span>'+
      '<span class="record-stage"><span class="record-stage-label record-tone-'+s.tone+'"><i aria-hidden="true"></i>'+e(feedback||s.text)+'</span></span>'+
      '<time class="record-date" datetime="'+e(p.last_activity_at||'')+'" title="'+e(fullDate)+'">'+e(shortDate)+'</time></div>'+
      '<button type="button" class="record-preview-trigger" data-preview-id="'+e(p.id)+'" aria-label="预览：'+e(p.title||'未命名项目')+'" aria-controls="recordPreview" aria-pressed="false" onclick="ProjectRecords.preview(this)">预览</button></div>';
  }
  function createButton(kind,style){return kind==='marketing'?'<a class="btn '+(style||'primary')+'" href="#/campaigns">＋ 新建营销项目</a>':'<button class="btn '+(style||'primary')+'" type="button" data-kind="'+kind+'" onclick="Studio.create(this)">＋ 新建'+label(kind)+'</button>';}
  function empty(filtered){
    const feature=FUNCTIONS[R.kind],scene=R.kind==='marketing'?R.scene:'',sceneTitle=scene?sceneLabel(scene):'';
    const title=filtered?'没有符合搜索条件的项目':scene?'还没有'+sceneTitle+'项目':feature?'还没有'+(R.kind==='marketing'?'营销':feature.title)+'项目':'还没有工作项目';
    const message=filtered?'调整项目名称或主题，继续查找记录。':scene==='planning'?'选择图书和推广目标，梳理卖点、受众与内容安排。':scene?'从这个场景开始，选择图书和材料，制作对应内容。':feature?(R.kind==='marketing'?'可以先做营销整体方案，也可以直接制作公众号、短视频等内容。':'新建选题策划，从多本图书中收集材料，形成选题方向与目录讨论稿。'):'创建选题策划或营销策划，材料、稿件、交付与反馈会保存在同一个项目中。';
    const action=filtered?'<button class="btn ghost" type="button" onclick="ProjectRecords.clear()">清除搜索</button>':scene?'<a class="btn primary" href="#/campaigns/new/'+encodeURIComponent(scene)+'">＋ '+(scene==='planning'?'创建营销整体方案':'制作'+e(sceneTitle))+'</a>':createButton(R.kind||'editorial');
    return '<div class="records-empty"><span class="records-empty-mark" aria-hidden="true">◇</span><h2>'+e(title)+'</h2><p>'+e(message)+'</p>'+action+'</div>';
  }

  function filterTabs(){return ['','editorial','marketing'].map(function(kind){return '<button type="button" class="'+(R.kind===kind?'on':'')+'" data-kind="'+kind+'" aria-pressed="'+(R.kind===kind)+'" onclick="ProjectRecords.filter(this)">'+(kind?label(kind):'全部项目')+'<span data-record-count="'+(kind||'total')+'"></span></button>';}).join('');}
  function sceneFilters(){
    return '<div class="marketing-scene-filters studio-tabs" role="group" aria-label="按方案或场景查看项目">'+[['','全部'],['planning',sceneLabel('planning')],...Object.entries(MarketingScenes.scenes).map(([k,v])=>[k,v.title])].map(([key,title])=>'<button type="button" class="'+(R.scene===key?'on':'')+'" data-scene="'+e(key)+'" aria-pressed="'+(R.scene===key)+'" onclick="ProjectRecords.scene(this)">'+e(title)+'</button>').join('')+'</div>';
  }
  function shell(v){
    const feature=FUNCTIONS[R.kind];
    R.items=[];R.selectedId='';R.previewData=null;R.previewError='';R.previewLoading=false;
    crumb(feature?'<a href="#/records">工作项目</a><span>/</span><b>'+feature.title+'</b>':'<span>工作项目</span>');v.classList.add('studio-view');
    v.innerHTML='<section id="projectRecords" data-density="'+R.density+'" class="project-records'+(feature?' records-function':'')+(R.kind==='marketing'?' marketing-project-records':'')+'"><div class="page-head"><div><h1>'+(feature?feature.title:'工作项目')+'</h1></div><div class="head-actions">'+(feature?createButton(R.kind):createButton('editorial')+createButton('marketing','ghost'))+'</div></div>'+
      '<div class="records-layout"><div class="records-main"><div class="records-panel"><div class="records-toolbar">'+(!feature?'<div class="records-filters" role="group" aria-label="项目类型">'+filterTabs()+'</div>':'<p id="recordTotal" aria-live="polite">正在读取项目…</p>')+'<form class="records-search" onsubmit="event.preventDefault();ProjectRecords.search(this)"><label class="records-search-field"><svg class="icon" aria-hidden="true"><use href="#i-search"></use></svg><input type="search" name="q" value="'+e(R.q)+'" placeholder="搜索项目名称或主题" aria-label="搜索项目名称或主题"></label><button class="btn sm" type="submit">搜索</button></form><button class="btn sm ghost records-density" type="button" aria-pressed="'+(R.density==='compact')+'" onclick="ProjectRecords.density(this)">单行速览</button><button class="btn sm ghost" type="button" aria-label="刷新项目列表" onclick="ProjectRecords.refresh()">刷新</button></div>'+(R.kind==='marketing'?sceneFilters():'')+
      (!feature?'<div class="records-caption"><p id="recordTotal" aria-live="polite">正在读取项目…</p><span>最近更新在前</span></div>':'')+'<div id="recordResults" aria-busy="true">'+loading('正在加载项目记录')+'</div></div></div><button type="button" class="record-preview-backdrop" tabindex="-1" aria-hidden="true" aria-label="关闭项目预览" onclick="ProjectRecords.closePreview()" hidden></button><aside id="recordPreview" class="records-preview" aria-label="项目预览" tabindex="-1"></aside></div></section>';
    R.host=document.getElementById('projectRecords');R.host.addEventListener('keydown',previewKeydown);R.host.querySelector('#recordResults').addEventListener('scroll',rememberPosition,{passive:true});renderPreview();return R.host;
  }
  async function load(host){
    const request=++R.request,results=host.querySelector('#recordResults');results.setAttribute('aria-busy','true');
    try{
      const params=new URLSearchParams({q:R.q,kind:R.kind,scene:R.kind==='marketing'?R.scene:'',limit:R.limit,offset:R.offset});
      const d=await jget('/api/project-records?'+params);
      if(!active(host,request))return;
      if(d.ok===false)throw new Error(d.error||'工作项目暂时不可用');
      const items=Array.isArray(d.items)?d.items:[];R.items=items;R.total=count(d.total);R.limit=count(d.limit)||20;R.offset=R.total?count(d.offset):0;remember();
      if(!items.length&&R.offset>0&&R.total>0){R.offset=Math.floor((R.total-1)/R.limit)*R.limit;return load(host);}
      host.querySelector('#recordTotal').textContent=R.total+' 个'+(R.kind==='marketing'?'营销':R.kind?label(R.kind):'')+'项目'+(R.q?'符合当前搜索':'');
      if(d.counts)host.querySelectorAll('[data-record-count]').forEach(function(n){n.textContent=count(d.counts[n.dataset.recordCount]);});
      results.innerHTML=items.length?'<div class="records-column-head" aria-hidden="true"><span>项目 / 工作目标</span><span>类型 · 场景</span><span>最近产出</span><span>最近更新</span></div><div class="records-list" aria-label="项目列表">'+items.map(row).join('')+'</div>'+(R.kind==='marketing'&&R.total<=R.limit?'':'<div class="records-pagination"><span>第 '+(Math.floor(R.offset/R.limit)+1)+' / '+Math.max(1,Math.ceil(R.total/R.limit))+' 页 · 共 '+R.total+' 个项目</span><div><button class="btn sm ghost" type="button" data-step="-1" onclick="ProjectRecords.page(this)"'+(R.offset===0?' disabled':'')+'>上一页</button><button class="btn sm ghost" type="button" data-step="1" onclick="ProjectRecords.page(this)"'+(R.offset+R.limit>=R.total?' disabled':'')+'>下一页</button></div></div>'):empty(!!R.q);
      results.setAttribute('aria-busy','false');
      const position=R.positions[positionKey()]||{},selected=items.find(p=>p.id===position.id)||items[0];
      results.scrollTop=Number(position.scrollTop)||0;R.selectedId=selected?.id||'';R.previewData=null;R.previewError='';R.previewLoading=false;highlightSelection();
      if(selected&&widePreview())selectPreview(selected.id);else renderPreview();
    }catch(err){
      if(!active(host,request))return;
      host.querySelector('#recordTotal').textContent='工作项目加载失败';
      results.innerHTML='<div class="records-empty" role="alert"><h2>暂时无法加载记录</h2><p>'+e(err.message)+'</p><button class="btn primary" type="button" onclick="ProjectRecords.refresh()">重新加载</button>'+(R.q?'<button class="btn ghost" type="button" onclick="ProjectRecords.clear()">清除搜索</button>':'')+'</div>';
      results.setAttribute('aria-busy','false');
    }
  }
  async function render(v,arg){
    if(R.initialized){rememberPosition();remember();}else restoreViews();closePreview(false);++R.previewRequest;
    const kind=normalizedKind(arg),previous=filterState(R.views[viewKey(kind)]);
    R.q=previous.q;R.scene=kind==='marketing'?previous.scene:'';R.offset=previous.offset;
    R.kind=kind;R.initialized=true;remember();const host=shell(v);await load(host);
  }
  function rebuild(){closePreview(false);++R.previewRequest;const host=R.host;if(!host||document.getElementById('projectRecords')!==host)return;const v=host.parentNode;syncLocation();load(shell(v));}
  function search(form){R.q=String(new FormData(form).get('q')||'').trim();R.offset=0;rebuild();}
  function filter(el){const input=R.host&&R.host.querySelector('[name=q]');if(input)R.q=input.value.trim();remember();R.kind=normalizedKind(el.dataset.kind);R.scene='';R.offset=0;rebuild();}
  function scene(el){R.scene=el.dataset.scene||'';R.offset=0;rebuild();}
  function clear(){R.q='';R.offset=0;rebuild();}
  function page(el){const next=R.offset+Number(el.dataset.step)*R.limit;if(next<0||next>=R.total)return;R.offset=next;rebuild();R.host?.scrollIntoView({behavior:'instant',block:'start'});}
  function density(button){R.density=R.density==='compact'?'comfortable':'compact';R.host.dataset.density=R.density;button.setAttribute('aria-pressed',String(R.density==='compact'));remember();}
  function refresh(){if(R.host&&document.getElementById('projectRecords')===R.host)load(R.host);}
  function open(event,el){if(event.ctrlKey||event.metaKey||event.shiftKey||event.altKey||event.button>0)return true;event.preventDefault();rememberPosition();remember();closePreview(false);const scene=el.dataset.scene;if(scene&&scene!=='planning')try{sessionStorage.setItem('bookworld.draft-scene:'+el.dataset.id,scene);}catch(_){}go(el.dataset.kind==='marketing'?'campaigns':'projects',el.dataset.id,el.dataset.section||'');return false;}
  return {render,search,filter,scene,clear,page,refresh,density,open,preview,selectRow,closePreview,stepPreview,retryPreview,openPreviewProject,returnUrl,returnToList};
})();
