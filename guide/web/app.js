"use strict";
const $ = id => document.getElementById(id);
const icons = {
 film:'M3 5h18v14H3zM10 9l5 3-5 3z',
 book:'M12 6Q7 3 2 5v15q5-2 10 1 5-3 10-1V5q-5-2-10 1v15',
 route:'M7 6h10a4 4 0 0 1 0 8H7a3 3 0 0 0 0 6h10M7 6a2.4 2.4 0 1 1-4.8 0A2.4 2.4 0 1 1 7 6M22 20a2.4 2.4 0 1 1-4.8 0A2.4 2.4 0 1 1 22 20',
 bookmark:'M6 3h12v18l-6-4-6 4z',
 search:'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0m-2 5 6 6',
 arrow:'M4 12h16m-6-6 6 6-6 6',chev:'M9 5l7 7-7 7',
 tune:'M3 7h8m4 0h6M3 17h3m4 0h11M15 7a2 2 0 1 1-4 0 2 2 0 1 1 4 0M10 17a2 2 0 1 1-4 0 2 2 0 1 1 4 0',
 copy:'M9 9h11v12H9zM5 16H3V3h12v2', close:'M6 6l12 12M6 18 18 6'
};
function el(tag,txt='',cls=''){
 const node=document.createElement(tag);
 node.textContent=txt; if(cls)node.className=cls;
 return node;
}
function svg(tag,attrs,parent,text=''){
 const node=document.createElementNS('http://www.w3.org/2000/svg',tag);
 for(const [key,val] of Object.entries(attrs))node.setAttribute(key,val);
 node.textContent=text;
 if(parent)parent.append(node);
 return node;
}
function icon(name){
 const v=svg('svg',{viewBox:'0 0 24 24',class:'ico','aria-hidden':true});
 svg('path',{d:icons[name],fill:'none',stroke:'currentColor','stroke-width':1.8,'stroke-linecap':'round','stroke-linejoin':'round'},v);
 return v;
}
for(const node of document.querySelectorAll('[data-icon]')){
 const i=icon(node.dataset.icon);
 if(node.tagName==='SPAN')node.replaceWith(i);else node.prepend(i);
}
function terrain(){
 const root=$('terrain');
 for(let i=0;i<37;i++){
  const a=14+i*7.3;
  const points=[];
  for(let k=0;k<=160;k++){
   const t=k*Math.PI/80;
   const r=a*(1+.13*Math.cos(3*t+1)+.07*Math.cos(6*t+.4)+.03*Math.cos(8*t+a*.02));
   points.push((351+1.25*r*Math.cos(t)+.25*r*Math.sin(t)).toFixed(1)+','+(113+r*Math.sin(t)).toFixed(1));
  }
  svg('polyline',{points:points.join(' '),stroke:'#b5dac2',opacity:i%5===0?.26:.16,fill:'none','stroke-width':.9},root);
 }
 const stops=[[234,297],[290,223],[422,184],[394,106],[462,38],[440,-45]];
 svg('polyline',{points:stops.map(p=>p.join(',')).join(' '),stroke:'#f8d08c','stroke-width':2,'stroke-dasharray':'6 6',fill:'none'},root);
 for(const [cx,cy] of stops){
  svg('circle',{cx,cy,r:6,stroke:'#ffdc99','stroke-width':2,fill:'#1b5246'},root);
 }
 const g=svg('g',{transform:'translate(394 106)'},root);
 for(const r of [22,34,43])svg('circle',{r,stroke:'#fed693',fill:'none',opacity:r===34?.8:.45},g);
 svg('path',{d:'M0 -53V-28M0 53V28M-53 0H-28M53 0H28',stroke:'#f9db99'},g);
 svg('path',{d:'M0 -26 12 14 0 6 -12 14Z',fill:'#ffda8c',transform:'rotate(36)'},g);
}
terrain();
const levels=['一','二','三','四','五','六','七'];
levels.forEach((s,i)=>$('floor').add(new Option(s+'层',i+1)));
for(const select of document.querySelectorAll('.endings')){
 ['I','II','III','IV'].forEach((n,i)=>select.add(new Option(levels[i]+'结局',n)));
}
const questions=[
 ['先行一步派谁','先行一步能派走唯一的六星吗？','文明开化分队',2],
 ['小八界怎么用','四节点洞里怎么用小八界？','多边贸易分队',4],
 ['最后一株板藤','最后一株板藤什么时候卖？','多边贸易分队',4],
 ['生逝怎么算','只剩 2 锭，生逝移动 5 次能涨多少估价？','多边贸易分队',3],
 ['二层找黄店','二层怎么找黄店？','文明开化分队',2]
];
const fields=['squad','ending','floor','cash','price','moves','parts','operators','relics'];
const names=id=>$(id).value.split(/[,，、\n]/).map(s=>s.trim()).filter(Boolean);
const readStore=k=>{try{return JSON.parse(localStorage.getItem(k))||[]}catch{return []}};
const store=(k,v)=>{try{localStorage.setItem(k,JSON.stringify(v))}catch{notify("浏览器没有保存记录，请检查隐私设置。")}};
let result,selected,lastReq,seq=0,routeReady=false,notice;
function notify(s){
 clearTimeout(notice);$('toast').textContent=s;$('toast').hidden=false;
 notice=setTimeout(()=>$('toast').hidden=true,2400);
}
async function api(name,body){
 const response=await fetch('/api/'+name,body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{});
 const data=await response.json();
 if(!response.ok)throw Error(data.error||'本地服务没有响应，请重新打开攻略室。');
 return data;
}
function toggleContext(open){
 $('context').hidden=!open;
 $('more').setAttribute('aria-expanded',open);
}
$('more').onclick=()=>toggleContext($('context').hidden);
function data(){
 const request={question:$('q').value.trim()};
 for(const k of fields){
  if(!$(k).value)continue;
  request[k]=['parts','operators','relics'].includes(k)?names(k):['squad','ending'].includes(k)?$(k).value:Number($(k).value);
 }
 return request;
}
function load(req){
 tab('ask');
 $('q').value=req.question;
 for(const k of fields){
  $(k).value=Array.isArray(req[k])?req[k].join('、'):req[k]??(k==='ending'?'I':'');
 }
 toggleContext(fields.slice(3).some(k=>req[k]!==undefined));
 run(true);
}
for(const [s,question,squad,floor] of questions){
 const item=el('button',s);
 item.onclick=()=>load({question,squad,floor});
 $('examples').append(item);
}
function tab(name){
 for(const node of document.querySelectorAll('[data-tab]')){
  const active=node.dataset.tab===name;
  $(node.dataset.tab).hidden=!active;
  node.classList.toggle('on',active);
  node.setAttribute('aria-current',active?'page':'false');
 }
 if(name==='saved')list('saved');
 if(name==='videos'&&!videoReady)searchVideos();
 if(name==='route'&&!routeReady)plan();
 window.scrollTo(0,0);
}
document.querySelectorAll('[data-tab]').forEach(btn=>btn.onclick=()=>tab(btn.dataset.tab));
function modal(title,...children){
 $('dialogTitle').textContent=title;
 $('dialogBody').replaceChildren(...children);
 if(!$('detail').open)$('detail').showModal();
}
$('close').onclick=()=>$('detail').close();
$('detail').addEventListener('click',e=>{if(e.target===$('detail') && (e.clientX<$('detail').getBoundingClientRect().left||e.clientX>$('detail').getBoundingClientRect().right))$('detail').close()});
function refDetails(i){
 const r=result.sources[i];
 if(!r)return;
 const location=r.first?'第 '+r.first+(r.last===r.first?'':'–'+r.last)+' 行':r.section;
 const children=[el('div',r.path+' · '+location,'meta'),el('pre',r.excerpt)];
 if(r.video){
  const a=el('a','在哔哩哔哩打开原视频 ↗');
  a.href=r.video;a.rel='noopener noreferrer';a.target='_blank';children.push(a);
  const bv=r.video.match(/BV[0-9a-z]{10}/i);
  if(bv){
   const view=el('button','查本地笔记','outline');
   view.onclick=()=>{$('detail').close();videoReady=true;tab('videos');searchVideos(bv[0])};
   const links=el('div','','actions');links.append(view,a);children.push(links);
  }
 }
 modal('['+(i+1)+'] '+r.title,...children);
}
function prose(text,cls=''){
 const p=el('p','',cls);
 for(const s of text.split(/(\[\d+\])/g)){
  if(/^\[\d+\]$/.test(s)){
   const n=Number(s.slice(1,-1));
   const ref=el('button',String(n),'ref');
   ref.setAttribute('aria-label','打开出处 '+n);
   ref.onclick=()=>refDetails(n-1);
   p.append(ref);
  }else p.append(s);
 }
 return p;
}
function updateStar(){
 selected=readStore('saved').some(x=>same(x,lastReq));
 $('star').classList.toggle('marked',selected);
 $('star').replaceChildren(icon('bookmark'),selected?'已收藏':'收藏');
}
function same(a,b){return JSON.stringify(a)===JSON.stringify(b)}
function remember(k,req,keep=true){
 const items=readStore(k).filter(x=>!same(x,req));
 if(keep)items.unshift(req);
 store(k,items.slice(0,k==='saved'?80:6));list(k);
}
function list(k){
 const items=readStore(k);
 const box=$(k==='saved'?'bookmarks':'recent');
 box.replaceChildren();
 if(k==='recent')box.parentElement.hidden=!items.length;
 if(!items.length)box.append(el('p','还没有收藏。查完攻略，点回答右上角的「收藏」就能留在这里。'));
 for(const item of items){
  const b=el('button');
  b.append(el('span',item.question),el('small',[item.squad,item.floor?levels[item.floor-1]+'层':'',item.ending?'结局 '+item.ending:''].filter(Boolean).join('  ·  ')+'   ↗'));
  b.onclick=()=>load(item);
  box.append(b);
 }
}
$('clear').onclick=()=>{store('recent',[]);list('recent')};
$('star').onclick=()=>{remember('saved',lastReq,!selected);updateStar()};
$('copyPrompt').onclick=async()=>{
 try{await navigator.clipboard.writeText(result.prompt);notify('已复制问题、局面和出处')}
 catch{$('showPrompt').click()}
};
$('showPrompt').onclick=()=>modal('给 Agent 的提示词',el('pre',result.prompt));
async function run(user){
 const req=data();
 const current=++seq;
 $('go').disabled=true;$('star').disabled=true;
 $('tag').textContent='正在查资料';
 $('refs').replaceChildren();$('count').textContent='';
 document.querySelector('.paperFoot').hidden=true;
 $('answer').replaceChildren(el('h2','正在查找相关段落…'));
 try{
  const d=await api('ask',req);
  if(current!==seq)return;
  lastReq=req;result=d;
  const c=d.context;
  const hint={advice:'决策建议',fact:'物品资料',passages:'资料摘录',insufficient:'证据不足'}[d.status];
  $('tag').textContent=[hint,c.squad,c.floor?levels[c.floor-1]+'层':'',c.ending?'结局 '+c.ending:''].filter(Boolean).join('  ·  ');
  $('answer').replaceChildren(el('h2',d.title),prose(d.answer));
  if(d.reason)$('answer').append(prose(d.reason,'note'));
  if(d.status==='passages'){
   for(const [i,r] of d.sources.entries()){
    if(i>1)break;
    const item=el('div',r.excerpt,'snippet');
    item.prepend(el('b','['+(i+1)+']  '));$('answer').append(item);
   }
  }
  $('count').textContent=d.sources.length+' 条';
  if(!d.sources.length)$('refs').append(el('p','没有找到可靠的出处。','snippet'));
  d.sources.forEach((r,i)=>{
   const btn=el('button','','source');const caption=el('span');
   caption.append(el('b',r.title),el('small',r.kind+' · '+(r.first?'第 '+r.first+' 行 · ':'')+r.section));
   btn.append(el('i',i+1),caption,icon('chev'));btn.onclick=()=>refDetails(i);$('refs').append(btn);
  });
  document.querySelector('.paperFoot').hidden=false;
  $('star').disabled=false;updateStar();
  if(user)remember('recent',req);
 }catch(e){
  $('tag').textContent='查询中断';
  $('answer').replaceChildren(el('p',e.message));
 }finally{if(current===seq)$('go').disabled=false}
}
$('askForm').onsubmit=e=>{e.preventDefault();run(true)};
$('askForm').oninput=()=>{
 if(result&&!same(lastReq,data()))$('tag').textContent='问题或局面已改，点「查攻略」更新下方结果';
};
let videoReady=false,videoSeq=0;
for(const text of ['凉笙 小八界','金乌 文明开化','多边贸易 黄店','板藤 估价','先行一步']){
 const b=el('button',text);b.type='button';b.onclick=()=>searchVideos(text);
 $('videoExamples').append(b);
}
$('videoForm').onsubmit=e=>{e.preventDefault();searchVideos()};
function showVideo(v){
 const intro=el('div','','videoIntro');
 const link=el('a','在哔哩哔哩打开原视频 ↗');
 link.href=v.url;link.rel='noopener noreferrer';link.target='_blank';
 intro.append(el('div',[v.author||'未记作者',v.bv,v.coverage].join(' · '),'meta'),link);
 const files=el('details','','videoFiles');
 files.append(el('summary','全部来源文件（'+v.paths.length+'）'));
 for(const path of v.paths)files.append(el('div',path,'meta'));
 const children=[intro];
 if(v.squads.length)children.push(el('small','提到的分队　'+v.squads.join('、')));
 if(v.topics.length)children.push(el('small','相关主题　'+v.topics.join('、')));
 children.push(files,el('h3','相关摘录','excerptTitle'));
 if(v.refs.length)children.push(el('small','共关联 '+v.reference_count+' 行，展示其中 '+v.refs.length+' 条。时间标记来自原文，多 P 视频请核对分 P。'));
 for(const ref of v.refs){
  const item=el('section','','videoRef');
  item.append(el('b',ref.kind+' · '+ref.section),el('div',ref.path+' · 第 '+ref.first+' 行','meta'));
  if(ref.times.length)item.append(el('small','原文时间　'+ref.times.join('、')));
  item.append(el('pre',ref.excerpt));
  children.push(item);
 }
 modal(v.title||v.bv,...children);
 $('detail').scrollTop=0;
}
function videoRow(v){
 const row=el('button','','videoRow'),body=el('span');
 body.append(el('b',v.title||v.bv),el('small',[v.author||'未记作者',v.bv,...v.squads.slice(0,2)].join(' · ')));
 const ref=v.refs[0];
 if(ref){
  const excerpt=ref.excerpt.replace(/^(?:#+|[-*])\s+/, '').replace(/\*\*|`/g,'');
  body.append(el('span',excerpt,'preview'));
 }
 row.append(body,el('span',v.coverage,v.note_paths.length?'hasNotes':'cited'),icon('chev'));
 row.onclick=()=>showVideo(v);
 return row;
}
async function searchVideos(query=$('videoQuery').value.trim()){
 const seq=++videoSeq,limit=20;
 $('videoQuery').value=query;
 $('findVideos').disabled=true;
 $('videoHeading').textContent=query?'搜索结果':'策略里常引用的视频';
 $('videoCount').textContent='正在查本地资料…';
 const box=$('videoResults');box.replaceChildren();
 try{
  const {videos}=await api('videos',{query,limit});
  if(seq!==videoSeq)return;
  videoReady=true;
  $('videoCount').textContent=videos.length===limit?'显示前 '+limit+' 条，可增加关键词缩小范围':videos.length+' 条';
  if(!videos.length)box.append(el('p','没找到这条记录。可以只搜 BV 号，或去掉一个关键词再查。','snippet'));
  for(const v of videos)box.append(videoRow(v));
 }catch(e){
  if(seq!==videoSeq)return;
  videoReady=false;$('videoCount').textContent='查询中断';
  box.append(el('p',e.message,'snippet'));
 }finally{if(seq===videoSeq)$('findVideos').disabled=false}
}
$('map').onchange=()=>{$('pasteLabel').hidden=$('map').value!=='paste'};
$('planForm').onsubmit=e=>{e.preventDefault();plan()};
function renderMap(d,parent=$('diagram')){
 const g=d.graph;
 const cell=x=>x.join('-');
 const label=n=>n.label==='○'?'空节点':n.label;
 const name=new Map(g.nodes.map(n=>[cell(n.cell),label(n)]));
 const pos=([x,y])=>[54+x*85,42+y*75];
 const [w,h]=[0,1].map(i=>Math.max(...g.nodes.map(n=>pos(n.cell)[i]))+(i===0?54:45));
 const root=svg('svg',{class:'map',viewBox:'0 0 '+w+' '+h,role:'img','aria-label':'整层连线，金色为建议路线'});
 const line=(a,b,active=false,jump=false)=>svg('line',{x1:pos(a)[0],y1:pos(a)[1],x2:pos(b)[0],y2:pos(b)[1],
 stroke:active?'#f5c673':'#54776c','stroke-width':active?4:2,'stroke-dasharray':jump?'6 4':'none'},root);
 for(const [a,b] of g.edges)line(a,b);
 const stops=new Map([[cell(g.player),'起']]);
 d.route.legs.forEach((leg,i)=>{
  stops.set(cell(leg.dst),i+1);
  let last=leg.src;
  for(const p of leg.path.length?leg.path:[leg.dst]){line(last,p,true,leg.mode!=='walk');last=p}
 });
 for(const node of g.nodes){
  const [cx,cy]=pos(node.cell);
  const hit=stops.get(cell(node.cell));const g1=svg('g',{},root);
  svg('title',{},g1,label(node)+' ('+node.cell+')');
  svg('circle',{cx,cy,r:hit?14:9,fill:hit?'#fad086':'#1c5043',stroke:hit?'#fddb9e':'#86a498','stroke-width':1.4},g1);
  const t={'text-anchor':'middle',x:cx,fill:hit?'#183c2e':'#c1d9cc','font-size':13};
  svg('text',{...t,y:cy+4,'font-weight':700},g1,hit||(!node.known?'?':''));
  if(hit||(node.known&&node.label!=='○')){
   const caption=hit==='起'?'当前位置':label(node);
   const attrs={...t,y:cy+31,fill:hit?'#ffd68b':'#d1e5db','font-size':13,
    'font-weight':550,'paint-order':'stroke','stroke-linejoin':'round',stroke:'#113e34','stroke-width':6};
   if(caption.length>6)Object.assign(attrs,{textLength:78,lengthAdjust:'spacingAndGlyphs'});
   svg('text',attrs,g1,caption);
  }
 }
 parent.append(root);
 for(const [i,leg] of d.route.legs.entries()){
  const row=el('div','','routeStep');
  row.append(el('i',String(i+1).padStart(2,'0')),el('strong',name.get(cell(leg.dst))||leg.dst),
     el('span',(leg.mode==='walk'?'步行':leg.mode)+' · 消耗 '+leg.ap+' 点'));
  parent.append(row);
 }
}
function routeInput(){
 return {map:$('map').value,squad:$('planSquad').value,ending:$('planEnding').value,operators:names('planOps'),
  parts:names('planParts'),relics:names('planRelics'),observation:$('map').value==='paste'?$('observation').value:''};
}
function compareRoutes(d,state){
 const pane=el('section','','compare'), tabs=el('div','','routeTabs'), body=el('div');
 const header=el('small',state.map.nodes.length+' 个节点 · '+state.map.edges.length+' 条连线 · '+state.evidence.length+' 段参考资料');
 pane.append(header,tabs,body);
 for(const c of state.choices){
  const btn=el('button',c.id);btn.dataset.route=c.id;
  btn.onclick=()=>{
   for(const item of tabs.children)item.setAttribute('aria-pressed',String(item===btn));
   const row=state.comparison.routes.find(r=>r.id===c.id);
   body.replaceChildren(el('h3',c.legs.map(l=>l.label).join(' → ')));
   const summary=['剩 '+c.ap_left+' 点行动力',row.battles+' 战',row.events+' 次事件机会',
    row.hidden+' 个隐藏点',row.empty+' 格空地',row.revisits+' 次重复经过'];
   body.append(el('p',summary.join(' · '),'costs'));
   const diff=row.vs_baseline;
   const metrics={battles:'战斗',ap_left:'剩余行动力',spent:'生逝扣款',appraisal_gain:'估价',revisits:'重复经过'};
   const changes=Object.entries(metrics).filter(([k])=>diff[k]).map(([k,label])=>label+(diff[k]>0?' +':' ')+diff[k]);
   if(changes.length)body.append(el('p','与 '+state.comparison.baseline+' 相比，'+changes.join('，')+'。'));
   const growth=c.legs.map(l=>l.growth).filter(Boolean);
   if(growth.length){
    const sum=k=>growth.reduce((v,g)=>v+g[k],0);
    body.append(el('p','生逝共扣 '+sum('spent')+' 锭，估价增加 '+sum('appraisal_gain')+'。只计算已知移动效果。'));
   }
   if(state.blocking.length)body.append(el('div','仅供推演。'+state.blocking.join(''),'gaps'));
   renderMap({...d,route:c},body);
   const risks=[...row.risks,...row.steps.filter(l=>l.checks?.length).map(l=>'第 '+l.step+' 步 · '+l.checks.join('、'))];
   if(risks.length)body.append(el('h3','这条路要留意什么'),el('p',risks.join(' ')));
   const todo=state.mission.stage.checklist.filter(t=>t.status!=='met');
   if(todo.length){
    body.append(el('h3','这一层还要留意'));
    for(const t of todo.slice(0,4))body.append(el('p',(t.status==='unknown'?'待核实 · ':'未完成 · ')+t.task));
   }
   const inventory=state.state;
   if(inventory.parts.length+inventory.relics.length){
    body.append(el('h3','这局手里有什么'));
    for(const x of [...inventory.parts,...inventory.relics]){
     let text=x.name+(x.uses_left!=null?' · 剩 '+x.uses_left+' 次':'')+(x.value!=null?' · 估价 '+x.value:'');
     body.append(el('strong',text),el('p',x.effect||'效果未核实'));
    }
   }
   body.append(el('h3','模型能查到的依据'));
   for(const e of state.evidence){
    const entry=el('details');
    entry.append(el('summary','['+e.id+'] '+e.title),el('pre',e.excerpt),el('small',e.path+(e.first?' · 第 '+e.first+' 行':'')));
    body.append(entry);
   }
  };
  tabs.append(btn);
 }
 if(tabs.firstChild)tabs.firstChild.click();
 else body.append(el('p','暂时没有能走通的路线。'));
 modal('比较本层路线',pane);
 $('detail').scrollTop=0;
}
function routeActions(box,req,d){
 const controls=el('div','','actions planActions');
 const context=el('button','复制本局给 Agent','primary');
 context.id='copyContext';context.prepend(icon('copy'));
 const route=el('button','仅复制路线','outline');
 const compare=el('button','比较每条路','outline');
 compare.id='compareRoutes';
 let snapshot;
 async function analyze(){
  if(!snapshot)snapshot=await api('context',req);
  return snapshot;
 }
 compare.onclick=async()=>{
  if(busy||refresh())return;
  busy=true;refresh();status.textContent='正在对照这层的攻略和可走路线…';
  try{
   const state=await analyze();
   if(!refresh()){compareRoutes(d,state);status.textContent=hint}
  }catch(e){if(!stale())status.textContent='没能读出对比结果。'+e.message}
  finally{busy=false;refresh()}
 };
 const status=el('small');status.setAttribute('role','status');
 let busy=false;
 const hint='本局包含地图、已填的阵容与资源，以及交给 Agent 的说明。复制前会检查缺少哪些信息。';
 const stale=()=>!controls.isConnected||!same(req,routeInput());
 const refresh=()=>{
  const dirty=stale();
  context.disabled=dirty||busy;route.disabled=dirty||busy;compare.disabled=dirty||busy;
  if(dirty)status.textContent='地图或阵容等输入已改。请重新规划后再复制。';
  return dirty;
 };
 $('planForm').oninput=$('planForm').onchange=()=>{status.textContent=hint;refresh()};
 const copy=async(text,message,title)=>{
  if(refresh())return;
  try{await navigator.clipboard.writeText(text);notify(message)}
  catch{if(!stale())modal(title,el('pre',text))}
 };
 route.onclick=()=>{
  const text='请帮我复核这条路线。只做分析，不操作游戏。先说第一步，再比较备选，别猜问号里的内容。\n'+
   JSON.stringify({...req,observation:undefined,route:d.route,explanation:d.explanation},null,2);
  copy(text,'已复制路线和依据','复制路线');
 };
 context.onclick=async()=>{
  if(busy||refresh())return;
  busy=true;refresh();status.textContent='正在核对这局的资料…';
  try{
   const state=await analyze();
   if(refresh())return;
   const missing=state.blocking?.length||0;
   const warning=missing?'缺少 '+missing+' 项关键信息，仅供推演，不能照走。':
    state.preview_only?'这是推演用的地图，不能照走。':'请先核对当前游戏画面，再判断下一步。';
   status.textContent=warning;
   const text='请根据以下局面和 instructions 复核路线。'+warning+'\n'+JSON.stringify(state,null,2);
   await copy(text,missing||state.preview_only?'已复制本局，仅供推演':'已复制本局和说明','复制本局给 Agent');
  }catch(e){if(!stale())status.textContent='未能复制本局。'+e.message}
  finally{busy=false;refresh()}
 };
 controls.append(context,compare,route);box.append(controls,status);
 status.textContent=hint;refresh();
}
async function plan(){
 const box=$('diagram');
 $('calc').disabled=true; box.replaceChildren(el('h3','正在比较路线…'));
 const req=routeInput();
 try{
  const d=await api('route',req);
  if(!d.route||!d.graph.nodes?.length||d.route.end==='none')throw Error('暂时没找到可行路线。请核对地图连线、队伍和移动件。');
  routeReady=true;
  const top=el('div','','stats');
  for(const [v,k] of [[d.floor,'层'],[d.ap,'点行动力'],[d.route.ap_used,'点消耗'],[d.route.ap_left,'点剩余']]){
   const child=el('span');child.append(el('strong',v),k);top.append(child);
  }
  box.replaceChildren(top,el('small',d.squad+' · 结局 '+d.ending+' · 金色连线是建议路线，虚线表示用零件移动。'));
  if(!d.roster_provided)box.append(el('small','还没填阵容，战斗风险只能估算。'));
  renderMap(d);
  box.append(el('p',d.explanation[2]||''));
  const details=el('details');details.append(el('summary','查看备选路线和评分依据'),el('pre',d.explanation.join('\n')));
  box.append(details);
  routeActions(box,req,d);
 }catch(e){box.replaceChildren(el('p',e.message))}
 finally{$('calc').disabled=false}
}
async function init(){
 try{
  const info=await api('info');
  $('info').textContent='本机资料库 · '+info.notes+' 篇笔记';
  $('videoStats').textContent='本地资料提到 '+info.videos+' 个视频。'+info.videos_with_notes+' 个有专篇，'+info.videos_referenced_only+' 个仅有引用。有些笔记只记了几个片段。';
  $('foot').textContent=info.documents+' 份本地资料 · '+info.passages.toLocaleString()+' 个片段';
  for(const target of document.querySelectorAll('.squads')){
   target.replaceChildren();
   if(target.id==='squad')target.add(new Option('不限分队',''));
   for(const s of info.squads)target.add(new Option(s,s));
   target.value='文明开化分队';
  }
  list('recent');
  await run(false);
 }catch(e){$('info').textContent='索引未就绪';$('answer').textContent=e.message}
}
init();
