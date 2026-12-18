"use strict";

function renderWorld(container, snapshot, initialMode = location.hash.slice(1)) {
  // All world data is rendered through text nodes below. This markup is constant.
  container.innerHTML = `
    <nav aria-label="Графы">
      <button id="graphWorld">Карта мира</button>
      <button id="graphQuests">Граф квестов</button>
      <a href="#history">Хронология ↓</a>
      <span class="graphStats"></span>
    </nav>
    <div class="graphGrid">
      <div class="graphCard">
        <div class="tools">
          <div class="key" id="legend"></div>
          <div class="zoom">
            <button id="smaller" aria-label="Уменьшить">−</button>
            <button id="fit" title="Масштаб по размеру окна">Вписать</button>
            <button id="larger" aria-label="Увеличить">+</button>
          </div>
        </div>
        <div id="view"></div>
      </div>
      <div class="graphCard graphPanel">
        <div class="tools"><select id="picker" aria-label="Выбор объекта графа"></select></div>
        <div id="details" aria-live="polite"></div>
      </div>
    </div>
    <section class="graphCard" id="history">
      <div class="panelHead"><h2>Хронология</h2><div class="note">Только произошедшие события</div></div>
      <div class="tableWrap"><table><thead><tr><th>№</th><th>Квест</th><th>Событие</th><th>Изменения мира</th></tr></thead>
        <tbody id="rows"></tbody></table></div>
    </section>`;
  const data = snapshot;
  const $ = id => container.querySelector("#" + id);
  const view = $("view");
  const byId = list => new Map(list.map(x => [x.id,x]));
  const entities = byId(data.entities), quests = byId(data.quests);
  const timeline = [...data.timeline].sort((a,b) => a.seq - b.seq);
  const key = r => JSON.stringify([r.source,r.target,r.kind]);
  const relations = new Map(data.relations.map(r => [key(r),r]));
  const types = new Map([
    ["character",["Персонаж","#087260"]],["item",["Предмет","#9d6418"]],
    ["place",["Место","#336a9a"]],["faction",["Фракция","#7d568f"]],
    ["completed",["Завершён","#087260"]],["available",["Доступен","#a56719"]],
    ["locked",["Закрыт","#77818e"]]
  ]);
  const relationNames = new Map(Object.entries({
    keeper:"Смотритель",location:"Место",study:"Изучение",trust:"Доверие",owner:"Владение",
    residence:"Живёт в",part_of:"Входит в",
    resonance:"Созвучие",below:"Под",goal:"Цель",respect:"Уважение",friend:"Дружба",
    fear:"Страх",knows:"Знакомство",member:"Членство",ally:"Союз",enemy:"Вражда"
  }));
  const type = x => types.get(x) || [x,"#607373"];
  const relName = r => relationNames.get(r.kind) || r.kind;
  const signed = n => n == null ? "" : n > 0 ? "+"+n : String(n);
  const name = id => entities.get(id)?.name || id;
  const pair = r => name(r.source)+" → "+name(r.target);
  const relTitle = r => pair(r)+" · "+relName(r)+" "+signed(r.score);
  const isRel = x => x && x.source != null;
  const isQuest = x => x && quests.get(x.id) === x;
  const label = x => isQuest(x) ? x.title : isRel(x) ? relTitle(x) : x.name;
  const clamp = (n,low,high) => Math.max(low,Math.min(n,high));
  const short = (s,n) => s.length>n ? s.slice(0,n-1)+"…" : s;
  // Используем текстовые узлы даже в SVG. Ничто из снимка не вставляется в разметку.
  function make(parent,tag,text="",cls=""){
    const el=document.createElement(tag);
    if(cls) el.className=cls;
    el.textContent=text; parent.append(el); return el;
  }
  function link(parent,x,text,cls="chip"){
    if(!x) return make(parent,"span",text,"note");
    const b=make(parent,"button",text || label(x),cls);
    b.onclick=()=>openObject(x,true);
    return b;
  }
  function eventLink(parent,e){
    const q=quests.get(e.quest_id);
    link(parent,q,"№ "+e.seq+" · "+(q?.title || "Начало истории"),"textLink");
  }
  function score(parent,n){
    if(n != null) make(parent,"span",signed(n),n < 0 ? "graphScore minus" : "graphScore");
  }
  function unchanged(before, after){
    return before && key(before) === key(after) &&
      before.score === after.score && before.description === after.description;
  }
  function changeLabel({before,after}){
    const scoreText=before?.score != null && after.score != null && before.score !== after.score ?
      signed(before.score)+" → "+signed(after.score) : signed(after.score);
    const title = relName(after)+" · "+pair(after)+(scoreText ? "  "+scoreText : "");
    return unchanged(before, after) ? title + " · Без изменений" : title;
  }
  function drawTimeline(){
    for(const e of timeline){
      const row=make($("rows"),"tr");
      make(row,"td",e.seq);
      const q=quests.get(e.quest_id);
      link(make(row,"td"),q,q?.title || "Начало истории","textLink");
      make(row,"td",e.description);
      const effects=make(row,"td");
      for(const n of e.entities) link(effects,entities.get(n.id),"+ "+n.name);
      for(const c of e.changes) link(effects,relations.get(key(c.after)),changeLabel(c));
      if(!effects.childElementCount) effects.textContent="—";
    }
  }
  function showRelation(el,r){
    make(el,"div",relName(r)+" "+signed(r.score),"label");
    make(el,"h2",pair(r));
    make(el,"p",r.description);
    link(el,entities.get(r.source)); link(el,entities.get(r.target));
    make(el,"h3","История связи");
    for(const e of [...timeline].reverse()){
      for(const c of e.changes){
        if(key(c.after)!==key(r)) continue;
        const box=make(el,"div","","item");
        eventLink(box,e);
        if(c.delta){make(box,"span","  Δ "); score(box,c.delta)}
        make(box,"p",e.description);
        const states = unchanged(c.before, c.after)
          ? [["Без изменений", c.after]]
          : [["Было", c.before], [c.before ? "Стало" : "Новая связь", c.after]];
        for(const [title,edge] of states){
          if(!edge) continue;
          const sub=make(box,"div","","sub");
          make(sub,"small",title+" "); score(sub,edge.score);
          make(sub,"p",edge.description);
        }
      }
    }
  }
  function showEntity(el,n){
    make(el,"div",type(n.kind)[0],"label");
    make(el,"h2",n.name); make(el,"p",n.description);
    const intro=timeline.find(e => e.entities.some(x => x.id===n.id));
    if(intro) eventLink(make(el,"div","","item"),intro);
    make(el,"h3","Связи и их история");
    for(const r of data.relations){
      if(r.source!==n.id && r.target!==n.id) continue;
      const box=make(el,"div","","item");
      link(box,r,relTitle(r),"textLink");
      make(box,"p",r.description);
    }
  }
  function showQuest(el,q){
    const origin=new Map([["story","Сценарий"],["ollama","Ollama"],["llama","Qwen · llama.cpp"],["manual","Вручную"]]).get(q.origin);
    make(el,"div",[type(q.status)[0],q.id,origin].filter(Boolean).join(" · "),"label");
    make(el,"h2",q.title); make(el,"p",q.description);
    for(const [field,title,more] of [["parents","Предыдущие квесты","Более ранние"],["children","Следующие квесты","Более поздние"]]){
      make(el,"h3",title);
      if(!q[field].length){make(el,"p","Нет","note");continue}
      for(const id of q[field]) link(el,quests.get(id));
      const seen=new Set(q[field]);
      for(const id of seen) for(const next of quests.get(id)[field]) seen.add(next);
      const indirect=[...seen].slice(q[field].length);
      if(indirect.length){
        const d=make(el,"details"); make(d,"summary",more+" ("+indirect.length+")");
        for(const id of indirect) link(d,quests.get(id));
      }
    }
    const done=q.status==="completed";
    make(el,"h3",done ? "Что изменилось" : "Что изменится при выполнении");
    const events=done ? timeline.filter(e=>e.quest_id===q.id) : q.events;
    const futureNames=new Map(data.quests.flatMap(x=>x.events.flatMap(e=>e.entities.map(n=>[n.id,n.name]))));
    const plannedRelations = new Map(relations);
    for(const e of events){
      const box=make(el,"div","","item");
      if(done) make(box,"small","Событие № "+e.seq);
      make(box,"p",e.description);
      for(const n of e.entities){
        if(done) link(box,entities.get(n.id),"+ "+n.name);
        else make(box,"p","+ "+n.name+" · "+n.description,"sub");
      }
      if(done) for(const c of e.changes){
        link(box,relations.get(key(c.after)),changeLabel(c));
        make(box,"p",c.after.description);
      }
      else for(const r of e.relations){
        const who=id=>futureNames.get(id) || name(id);
        const sub=make(box,"div","","sub");
        make(sub,"strong",who(r.source)+" → "+who(r.target)+" · "+relName(r)+" "+signed(r.score));
        if(unchanged(plannedRelations.get(key(r)), r)) make(sub,"small"," · Без изменений");
        plannedRelations.set(key(r), r);
        make(sub,"p",r.description);
      }
    }
  }

  // Детерминированная раскладка. Для небольших графов подбираем соседей на кольце
  // так, чтобы укорачивать рёбра и не вести их через промежуточные вершины.
  function worldLayout(){
    const n=entities.size, pts=[];
    let w=880,h=492;
    if(n>9){
      const cols=Math.ceil(Math.sqrt(n));
      w=cols*290; h=Math.ceil(n/cols)*184;
      for(let i=0;i<n;i++) pts.push({x:(i%cols+.5)*290,y:(Math.floor(i/cols)+.5)*184});
    }else{
      const ring=n>=6 ? n-1 : n;
      if(n===1 || n>ring) pts.push({x:w/2,y:h/2});
      if(n>1) for(let i=0;i<ring;i++){
        const a=i*2*Math.PI/ring+Math.PI;
        pts.push({x:w/2+(n===2?218:332)*Math.cos(a),y:h/2+185*Math.sin(a)});
      }
    }
    const ids=[...entities.keys()];
    const edges=data.relations.map(r=>[ids.indexOf(r.source),ids.indexOf(r.target)]);
    function cost(){
      let c=0;
      const mids=[];
      for(const [i,j] of edges){
        const a=pts[i],b=pts[j],x=b.x-a.x,y=b.y-a.y,d=x*x+y*y;
        if(!d) continue;
        c+=d;
        const mid={x:(a.x+b.x)/2,y:(a.y+b.y)/2};
        if(mids.some(m=>Math.abs(mid.x-m.x)<102 && Math.abs(mid.y-m.y)<34)) c+=1e6;
        mids.push(mid);
        for(const p of pts){
          const t=((p.x-a.x)*x+(p.y-a.y)*y)/d;
          if(t>0 && t<1 && Math.abs(a.x+t*x-p.x)<106 && Math.abs(a.y+t*y-p.y)<63) c+=2e6;
        }
      }
      return c;
    }
    let best=n<=14 ? cost() : Infinity;
    if(n<=14) for(let k=0;k<3;k++) for(let i=0;i<n;i++) for(let j=0;j<i;j++){
      [pts[i],pts[j]]=[pts[j],pts[i]];
      const c=cost();
      if(c+1<best) best=c;
      else [pts[i],pts[j]]=[pts[j],pts[i]];
    }
    return {w,h,pos:new Map(ids.map((id,i)=>[id,pts[i]]))};
  }
  function questLayout(){
    const layers=[],rank=new Map(),remaining=new Map(data.quests.map(q=>[q.id,q.parents.length]));
    const queue=data.quests.filter(q=>!q.parents.length);
    for(const q of queue){
      const level=q.parents.reduce((k,id)=>Math.max(k,rank.get(id)+1),0);
      rank.set(q.id,level); (layers[level]??=[]).push(q);
      for(const id of q.children){
        remaining.set(id,remaining.get(id)-1);
        if(remaining.get(id)===0) queue.push(quests.get(id));
      }
    }
    const pos=new Map(),w=Math.max(880,layers.length*258),h=Math.max(492,...layers.map(l=>l.length*156));
    layers.forEach((list,x)=>list.forEach((q,y)=>pos.set(q.id,{
      x:(x+.5)*w/layers.length,y:40+(y+.5)*(h-40)/list.length,rank:x
    })));
    return {w,h,pos};
  }
  function svg(parent,tag,attrs={},text=""){
    const x=document.createElementNS("http://www.w3.org/2000/svg",tag);
    for(const [k,v] of Object.entries(attrs)) x.setAttribute(k,v);
    x.textContent=text; parent.append(x); return x;
  }
  const groups=[];
  function button(parent,obj,title){
    const g=svg(parent,"g",{tabindex:0,role:"button","aria-label":title});
    svg(g,"title",{},title);
    g.onclick=()=>openObject(obj);
    g.onkeydown=e=>{if(e.key==="Enter" || e.key===" "){e.preventDefault();openObject(obj)}};
    groups.push([g,obj]); return g;
  }
  function wire(g,d){
    svg(g,"path",{d,stroke:"transparent","stroke-width":18,fill:"none"});
    svg(g,"path",{d,class:"wire"});
  }
  function drawRelations(root,pos){
    const pairs=new Map();
    for(const r of data.relations){
      const id=JSON.stringify([r.source,r.target].sort());
      if(!pairs.has(id)) pairs.set(id,[]);
      pairs.get(id).push(r);
    }
    // Разводим встречные и параллельные связи по разным дугам.
    for(const list of pairs.values()) list.forEach((r,i)=>{
      const a=pos.get(r.source),b=pos.get(r.target);
      const dx=b.x-a.x,dy=b.y-a.y,d=Math.hypot(dx,dy);
      const g=button(root,r,relTitle(r)+" · "+r.description);
      let x,y;
      if(d){
        const offset=(i-(list.length-1)/2)*82*(r.source<r.target?1:-1);
        const c={x:(a.x+b.x)/2-offset*dy/d,y:(a.y+b.y)/2+offset*dx/d};
        function clip(p){
          const u=c.x-p.x,v=c.y-p.y,t=1/Math.max(Math.abs(u)/82,Math.abs(v)/34);
          return [p.x+t*u,p.y+t*v];
        }
        const [x0,y0]=clip(a),[x1,y1]=clip(b);
        wire(g,"M"+x0+","+y0+" Q"+c.x+","+c.y+" "+x1+","+y1);
        x=(x0+2*c.x+x1)/4; y=(y0+2*c.y+y1)/4;
      }else{
        const sign=a.y>120?-1:1;
        x=a.x; y=a.y+sign*(76+i*32);
        wire(g,"M"+(x-60)+","+(a.y+sign*34)+" Q"+x+","+(2*y-a.y-sign*34)+" "+(x+60)+","+(a.y+sign*34));
      }
      const text=short(relName(r),12)+(r.score==null?"":" "+signed(r.score));
      const width=Math.min(133,19+text.length*7.5);
      svg(g,"rect",{x:x-width/2,y:y-12,width,height:24,rx:12,class:"badge"});
      svg(g,"text",{x,y:y+4.5,"font-size":13,"font-weight":600},text);
    });
  }
  function drawQuests(root,pos){
    for(const q of data.quests) for(const id of q.parents){
      const a=pos.get(id),b=pos.get(q.id);
      const x=a.x+99,y=b.x-103,m=(x+y)/2;
      const path=b.rank-a.rank===1 ?
        "C"+m+","+a.y+" "+m+","+b.y+" "+y+","+b.y :
        "Q"+(x+20)+",24 "+(x+45)+",24 L"+(y-45)+",24 Q"+(y-20)+",24 "+y+","+b.y;
      const g=button(root,q,quests.get(id).title+" → "+q.title);
      wire(g,"M"+x+","+a.y+" "+path);
    }
  }
  function drawNode(root,x,y,n){
    const quest=isQuest(n),w=quest?196:156,h=quest?96:62;
    const g=button(root,n,label(n)+" · "+n.description);
    const [kind,tone]=type(quest?n.status:n.kind);
    svg(g,"rect",{x:x-w/2,y:y-h/2,width:w,height:h,rx:12,class:"node"});
    svg(g,"text",{x,y:y-h/2+21,"font-size":13,"font-weight":600,style:"fill:"+tone},short(kind,18));
    const s=label(n),parts=[s];
    if(quest && s.length>19){
      const split=s.lastIndexOf(" ",19);
      const at=split>5?split:18;
      parts.splice(0,1,s.slice(0,at),s.slice(at).trim());
    }
    parts.forEach((line,i)=>svg(g,"text",{x,y:y+(quest?13:14)+i*20-(parts.length-1)*9,
      "font-size":quest?16:17,"font-weight":600},short(line,quest?19:14)));
  }
  const initialRelation = data.relations.find(r=>r.score!=null);
  const chosen={world:initialRelation || data.entities[0],quests:data.quests.find(q=>q.status==="available") || data.quests.at(-1)};
  const layouts={world:worldLayout(),quests:questLayout()};
  let mode = initialMode === "quests" ? "quests" : "world";
  let options, scale = 1, graph;
  const tabs = {world: $("graphWorld"), quests: $("graphQuests")};
  function resize(){
    const {w,h}=layouts[mode];
    const ratio=Math.min(view.clientWidth/w,view.clientHeight/h);
    const multiplier=(scale===0?ratio:Math.max(.78,ratio)*scale);
    graph.setAttribute("width",Math.floor(w*multiplier));
    graph.setAttribute("height",Math.floor(h*multiplier));
  }
  function drawGraph(){
    const world=mode==="world",list=world?data.entities:data.quests;
    const {w,h,pos}=layouts[mode];
    for(const [id, tab] of Object.entries(tabs)) tab.setAttribute("aria-pressed",mode===id);
    $("legend").replaceChildren(); $("picker").replaceChildren(); view.replaceChildren(); groups.length=0;
    for(const t of new Set(list.map(n=>world?n.kind:n.status))){
      const el=make($("legend"),"span");
      make(el,"i").style.setProperty("--tone",type(t)[1]); make(el,"span",type(t)[0]);
    }
    options=world?[...list,...data.relations]:list;
    for(const x of options) make($("picker"),"option",label(x));
    $("picker").disabled = options.length === 0;
    if(!options.length) make($("picker"),"option","Нет данных");
    graph=svg(view,"svg",{viewBox:"0 0 "+w+" "+h,"aria-label":tabs[mode].textContent});
    const defs=svg(graph,"defs");
    for(const [id,color] of [["arrow","#8da5a2"],["arrowOn","#086956"]]){
      const marker=svg(defs,"marker",{id,markerWidth:10,markerHeight:10,refX:9,refY:5,orient:"auto",markerUnits:"userSpaceOnUse"});
      svg(marker,"path",{d:"M0 0 L10 5 L0 10 Z",fill:color});
    }
    if(world) drawRelations(graph,pos); else drawQuests(graph,pos);
    for(const x of list) drawNode(graph,pos.get(x.id).x,pos.get(x.id).y,x);
    if(!list.length) svg(graph,"text",{x:w/2,y:h/2,"font-size":18},"Здесь пока нет данных");
    scale=1; resize(); update();
  }
  function update(){
    const obj=chosen[mode],el=$("details");
    el.replaceChildren();
    $("picker").selectedIndex = obj ? options.indexOf(obj) : 0;
    for(const [g,x] of groups){
      g.classList.toggle("active",x===obj); g.setAttribute("aria-pressed",x===obj);
    }
    if(!obj) make(el,"p","Нет объектов","note");
    else if(isRel(obj)) showRelation(el,obj);
    else if(isQuest(obj)) showQuest(el,obj);
    else showEntity(el,obj);
    el.scrollTop=0;
  }
  function openObject(obj,fromLink=false){
    const next=isQuest(obj)?"quests":"world";
    chosen[next]=obj;
    if(next!==mode){ mode=next; drawGraph() }else update();
    if(fromLink){
      const g=groups.find(([g,x])=>x===obj && (!isQuest(x)||g.querySelector(".node")))?.[0];
      if(g) g.scrollIntoView({block:"nearest",inline:"center"});
      container.querySelector(".graphGrid").scrollIntoView({block:"nearest"});
    }
  }
  for(const [id, tab] of Object.entries(tabs)){
    tab.onclick = () => {
      mode = id;
      drawGraph();
    };
  }
  $("picker").onchange=()=>openObject(options[$("picker").selectedIndex],true);
  $("smaller").onclick=()=>{scale=clamp((scale || 1)/1.25,.4,3); resize()};
  $("larger").onclick=()=>{scale=clamp((scale || 1)*1.25,.4,3); resize()};
  $("fit").onclick=()=>{scale=0; resize()};
  container.querySelector(".graphStats").textContent =
    "Сущностей " + entities.size + " · Связей " + relations.size +
    " · Квестов " + quests.size + " · Событий " + timeline.length;
  drawGraph();
  drawTimeline();
  new ResizeObserver(resize).observe(view);
  if (location.hash === "#history") $("history").scrollIntoView();
}
