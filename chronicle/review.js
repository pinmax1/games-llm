"use strict";
const $ = id => document.getElementById(id);
const boot = JSON.parse($("boot").textContent);
const storyQuery = "?" + new URLSearchParams({story:boot.story});
const icons = {
  folder:"M3 19V5a1 1 0 0 1 1-1h5l3 3h8a1 1 0 0 1 1 1v11a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1ZM3 10h18",
  arrow:"M4 12h16M14 6l6 6-6 6",
  nodes:"M8 5a3 3 0 1 1-6 0 3 3 0 1 1 6 0M22 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0M9 19a3 3 0 1 1-6 0 3 3 0 1 1 6 0M8 6.5l8 4M9 17.5l7-4M5 8l1 8",
  plus:"M12 5v14M5 12h14", refresh:"M20 5v6h-6M4 19v-6h6M20 11a8 8 0 0 0-14-4M4 13a8 8 0 0 0 14 4",
  flag:"M5 21V4q4-3 8 0t7 0v10q-3 3-7 0t-8 0", tick:"M4 12l5 5L20 6", cross:"M6 6l12 12M6 18L18 6",
  next:"M9 5l7 7-7 7", prev:"M15 5l-7 7 7 7", undo:"M4 4v7h7M4 11a8 8 0 1 1 3 8",
  exchange:"M4 8h16l-4-4M20 16H4l4 4", clock:"M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M12 7v5l4 2",
  page:"M18 5v15H6a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h12v2M4 18q0-2 2-2h12M8 8h6M8 12h4",
  copy:"M9 9h12v12H9zM5 15H3V3h12v2",
  code:"M7 7l-5 5 5 5M17 7l5 5-5 5M14 4l-4 16"
};
function icon(name, size=17){
  const svg=document.createElementNS("http://www.w3.org/2000/svg","svg");
  const path=document.createElementNS(svg.namespaceURI,"path");
  for(const [k,v] of Object.entries({width:size,height:size,viewBox:"0 0 24 24",fill:"none",stroke:"currentColor",
      "stroke-width":1.8,"stroke-linecap":"round","stroke-linejoin":"round","aria-hidden":"true"}))svg.setAttribute(k,v);
  path.setAttribute("d",icons[name]); svg.append(path); return svg;
}
// Generated names and prose always go through textContent.
function el(tag, parent, text="", cls=""){
  const node=document.createElement(tag); node.className=cls; node.textContent=text;
  if(parent)parent.append(node);
  return node;
}
function button(parent, text, glyph, style, onClick){
  const b=el("button",parent,text,"button "+style); b.prepend(icon(glyph)); b.onclick=onClick;
  return b;
}
function showLibrary(){
  $("library").hidden=false;
  $("reload").prepend(icon("refresh"));
  if(boot.error){
    $("issue").textContent=boot.error;
    $("issue").hidden=false;
  }
  if(!boot.stories.length){
    el("p",$("stories"),"В examples пока нет историй.","empty");
    $("how").open=true;
  }
  for(const story of boot.stories){
    const card=el(story.error?"section":"a",$("stories"),"","story");
    const folder=el("span",card,"examples/"+story.id,"folder");
    folder.prepend(icon("folder",18));
    el("h2",card,story.title);
    if(story.error){
      el("p",card,story.error,"error");
      continue;
    }
    card.href="/?"+new URLSearchParams({story:story.id});
    el("p",card,story.description);
    const foot=el("div",card,"","line");
    const status=story.completed===undefined?"Первый запуск":"Пройдено квестов · "+story.completed;
    el("span",foot,status);
    el("b",foot,"Открыть").append(icon("arrow",18));
  }
}
const statusText={ready:"На рассмотрении",invalid:"Ошибка проверки",rejected:"Отклонён",
  planned:"В графе",completed:"Пройден",stale:"Архив мира"};
const kinds=new Map(Object.entries({trust:"Доверие",goal:"Цель",owner:"Владение",keeper:"Забота",
  location:"Расположение",study:"Изучение",resonance:"Резонанс",below:"Расположение",
  residence:"Живёт в",part_of:"Входит в",
  character:"Персонаж",place:"Место",item:"Предмет",faction:"Фракция"}));
const titleFor=k=>kinds.get(k)||k;
const signed=x=>x>0?"+"+x:String(x);
const categories={ready:"На выбор",planned:"В графе",rejected:"Отклонены",archive:"Архив",invalid:"Ошибки"};
const category=i=>["completed","stale"].includes(i.status)?"archive":i.status;
const historyLabel=i=>i.history===true?"С историей":i.history===false?"Без истории":"Текущий план";
const route=()=>new URLSearchParams(location.hash.slice(1));
let data, runs, run, tab, selected, busy=false, timer;
const models = new Map((boot.models || []).map(({id, label}) => [id, label]));
function recordedModel(item){
  return models.get(item.model) || item.model || "Модель не указана";
}
function setupModels(){
  const picker = $("model");
  if(!models.size){
    picker.add(new Option("Нет моделей", ""));
    $("noModels").hidden = false;
    return;
  }
  for(const [id, label] of models) picker.add(new Option(label, id));
  const preference = "chronicle.model";
  let saved;
  try { saved = localStorage.getItem(preference); } catch {}
  const preferred = models.has(saved) ? saved : boot.defaultModel;
  if(models.has(preferred)) picker.value = preferred;
  picker.onchange = () => {
    try { localStorage.setItem(preference, picker.value); } catch {}
  };
}
function setBusy(value){
  busy = value;
  $("refresh").disabled = busy;
  $("model").disabled = $("generate").disabled = busy || !models.size;
  for(const b of document.querySelectorAll(".footer button")) b.disabled = busy;
}
const itemId=item=>item?.ref??item?.id;
function loadCatalog(catalog){
  data=catalog;
  runs=data.runs;
  if(runs.length<2)return;
  // A decision applies to all copies of a quest. Failed records have no decision key.
  const unique=new Map();
  for(const series of runs){
    for(const item of series.items){
      const ref=item.key||series.id+"/"+item.id;
      if(!unique.has(ref))unique.set(ref,{...item,ref,series:series.label});
    }
  }
  runs=[{id:"all",label:"Все серии",items:[...unique.values()]},...runs];
}
function textOf(item){
  if(item.quest)return item.quest;
  let draft={};
  try{draft=JSON.parse(item.attempts.at(-1)?.answer)||{}}catch{}
  return {title:draft.title||"Ответ без названия",description:draft.description||"",
          events:draft.event?[{description:draft.event,relations:[],entities:[]}]:[]};
}
function rows(){return (run?.items||[]).filter(i=>category(i)===tab)}
function chooseRun(id, recordId, wanted){
  run=runs.find(r=>r.id===id)||runs[0];
  const item=run?.items.find(i=>itemId(i)===recordId);
  const firstTab=Object.keys(categories).find(t=>run?.items.some(i=>category(i)===t));
  tab=item?category(item):Object.hasOwn(categories,wanted)?wanted:firstTab||"ready";
  selected=item||rows()[0];
  if(!run)selected=data.pending;
  if(recordId==="plan" && data.pending)selected=data.pending;
  draw();
}
function choose(item){
  selected=item;
  draw();
  const active=$("list").querySelector(".active");
  if(active)active.scrollIntoView({block:"nearest",inline:"nearest"});
  if($("detail").getBoundingClientRect().top<0)$("detail").scrollIntoView({block:"start"});
}
function address(){
  const p=new URLSearchParams();
  if(run)p.set("run",run.id);
  if(selected)p.set("id",selected===data.pending?"plan":itemId(selected));
  else p.set("tab",tab);
  return "#"+p.toString();
}
function draw(){
  $("title").textContent=data.title;
  $("warnings").hidden=!data.warnings.length;
  $("warnings").textContent=data.warnings.join(" · ");
  history.replaceState(null,"",address());
  const pinned=$("pending");
  pinned.hidden=!data.pending;
  if(data.pending){
    const q=data.pending.quest;
    pinned.replaceChildren();
    pinned.classList.toggle("active",selected===data.pending);
    el("span",pinned,"В графе · "+q.id+" · "+recordedModel(data.pending),"eyebrow").prepend(icon("flag",15));
    const title=el("div",pinned,"","line");
    el("b",title,q.title);title.append(icon("next"));
    pinned.onclick=()=>choose(data.pending);
  }
  $("runs").replaceChildren();
  $("runs").disabled=!run;
  if(!run)el("option",$("runs"),"Пока нет серий");
  for(const r of runs){
    const opt=el("option",$("runs"),r.label);opt.value=r.id;opt.selected=r===run;
  }
  $("tabs").replaceChildren();
  for(const [key,name] of Object.entries(categories)){
    const count=(run?.items||[]).filter(i=>category(i)===key).length;
    const b=el("button",$("tabs"),name);el("span",b,count);
    b.setAttribute("aria-pressed",String(key===tab));
    b.onclick=()=>{tab=key;selected=rows()[0];draw();$("list").scrollTop=0};
  }
  const list=$("list");
  list.replaceChildren();
  for(const item of rows()){
    const q=textOf(item);
    const b=el("button",list,"","entry "+item.status+(selected===item?" active":""));
    b.setAttribute("aria-pressed",String(selected===item));
    const head=el("div",b,"","rowhead");
    el("strong",head,item.series?item.series+" · "+item.id:item.id);
    el("span",head,["planned","completed","stale"].includes(item.status)?statusText[item.status]:historyLabel(item));
    el("b",b,q.title);
    el("p",b,item.status==="invalid"?item.attempts.at(-1)?.error:q.description);
    el("span",b,recordedModel(item),"recordedModel");
    b.onclick=()=>choose(item);
  }
  if(!rows().length)el("p",list,!run?"Нет сохранённых предложений":tab==="invalid"?"Ошибок нет":
    tab==="rejected"?"Здесь появятся отклонённые варианты":"Нет вариантов для просмотра","empty");
  renderDetail();
}
function section(body,label,glyph){
  const block=el("section",body,"","block");
  el("h3",block,label).prepend(icon(glyph,18));
  return block;
}
function fold(body,label,glyph){
  const box=el("details",body);
  el("summary",box,label).prepend(icon(glyph));
  return el("div",box,"","extra");
}
function showPrompt(body,item){
  const panel=fold(body,"Промпт Qwen · "+item.id+" · "+historyLabel(item).toLowerCase(),"page");
  panel.classList.add("prompt");
  if(!item.system && !item.request){
    el("p",panel,"В этой записи текст промпта не сохранился.","subtle");
    return;
  }
  const tools=el("div",panel,"","line promptTools");
  let index=Math.max(0,item.attempts.length-1);
  if(item.attempts.length>1){
    const picker=el("select",tools);
    picker.setAttribute("aria-label","Попытка генерации");
    item.attempts.forEach((a,i)=>picker.add(new Option("Попытка "+(i+1)+" из "+item.attempts.length,i)));
    picker.selectedIndex=index;
    picker.onchange=()=>{index=picker.selectedIndex;render()};
  }else el("span",tools,recordedModel(item),"subtle");
  let plain;
  button(tools,"Скопировать","copy","secondary",async()=>{
    try{
      await navigator.clipboard.writeText(plain);
      message("Текст промпта скопирован");
    }catch{
      message("Браузер запретил копирование. Выдели текст в блоке промпта.");
    }
  });
  const content=el("div",panel);
  function render(){
    content.replaceChildren();
    const attempt=item.attempts[index];
    const messages=[];
    function part(role,title,text){
      if(typeof text!=="string" || !text)return;
      messages.push("["+role+"]\n"+text);
      const heading=el("div",content,"","promptHeading");
      el("b",heading,title);
      el("code",heading,role);
      el("pre",content,text);
    }
    part("system","Системная инструкция",item.system);
    part("user","Задание и данные мира",item.request);
    if(Array.isArray(attempt?.correction)){
      for(const m of attempt.correction){
        if(m?.role==="assistant")part(m.role,"Предыдущий ответ",m.content);
        if(m?.role==="user")part(m.role,"Уточнение для этой попытки",m.content);
      }
    }else if(index>0){
      el("p",content,"Уточнение для этой попытки не сохранилось. Показан исходный промпт.","subtle");
    }
    plain=messages.join("\n\n");
    if(attempt?.format){
      const schema=fold(content,"JSON-схема ответа","code");
      el("pre",schema,JSON.stringify(attempt.format,null,2));
    }
  }
  render();
}
const relationKey = r => JSON.stringify([r.source, r.target, r.kind]);
function relation(parent,r,old,names){
  const row=el("div",parent,"","effect");
  const head=el("div",row,"","relhead");
  el("b",head,(names.get(r.source)||r.source)+" → "+(names.get(r.target)||r.target)+" · "+titleFor(r.kind));
  if(old && old.score === r.score && old.description === r.description){
    const status = el("div", head, "", "score");
    if(Number.isFinite(r.score)) el("span", status, signed(r.score));
    el("span", status, "Без изменений", "subtle");
    el("p", row, r.description);
    return;
  }
  if(Number.isFinite(r.score)){
    const score=el("div",head,"","score");
    if(Number.isFinite(old?.score) && old.score !== r.score){
      const change=r.score-old.score;
      el("span",score,signed(old.score)+" → "+signed(r.score));
      el("span",score,signed(change),"diff"+(change<0?" down":""));
    }else el("span",score,signed(r.score),"diff");
  }
  if(old){
    const was=el("div",row,"","was");
    el("strong",was,"Было");el("span",was,old.description);
  }
  const now=el("div",row,"","now");
  el("strong",now,old?"Стало":"Новое");el("span",now,r.description);
}
function renderDetail(){
  const detail=$("detail");
  detail.replaceChildren();
  if(!selected){
    const empty=el("div",detail,"","empty");
    el("h3",empty,tab==="ready"?"Предложений на выбор пока нет":"Здесь пока нет квестов");
    if(run)el("p",empty,"Выбери другую вкладку или серию.");
    else if(models.size)el("p",empty,"Нажми «Новый вариант», чтобы получить продолжение.");
    return;
  }
  const item=selected, q=textOf(item), list=rows(), index=list.indexOf(item);
  const body=el("div",detail,"","content");
  const top=el("div",body,"","line");
  const info=el("div",top,"","meta");
  el("span",info,statusText[item.status],"pill "+item.status);
  if(q.id)el("span",info,q.id.toUpperCase()+(q.parents.length?" · после "+q.parents.join(", "):""));
  el("span",info,recordedModel(item),"recordedModel");
  if(index>=0 && list.length>1){
    const nav=el("div",top,"","line nav");
    for(const n of [-1,1]){
      const b=el("button",nav);
      b.append(icon(n===-1?"prev":"next",16));
      b.setAttribute("aria-label",n===-1?"Предыдущий вариант":"Следующий вариант");
      b.disabled=!list[index+n];b.onclick=()=>choose(list[index+n]);
      if(n===-1)el("span",nav,(index+1)+" / "+list.length);
    }
  }
  el("h2",body,q.title);
  if(q.description)el("p",body,q.description,"lead");
  if(item.status==="invalid")el("p",body,item.attempts.at(-1)?.error||"Ответ не прошёл проверку","error");
  const names=new Map(Object.entries(item.names));
  const previous = new Map(item.before.map(r => [relationKey(r), r]));
  for(const e of q.events){
    const event=section(body,item.status==="completed"?"Итог квеста":"Если пройти квест","flag");
    el("p",event,e.description);
    if(e.entities.length){
      const nodes=section(body,"Новые участники и объекты","plus");
      for(const n of e.entities){
        names.set(n.id,n.name);
        const box=el("div",nodes,"","entity");
        el("b",box,n.name+" · "+titleFor(n.kind));el("p",box,n.description);
      }
    }
    if(e.relations.length){
      const edges=section(body,"Связи после события","nodes");
      for(const r of e.relations){
        const key = relationKey(r);
        relation(edges, r, previous.get(key), names);
        previous.set(key, r);
      }
    }
  }
  const earlier=fold(body,"Что произошло раньше","clock");
  for(const p of item.parents){
    el("b",earlier,p.id+" · "+p.title);
    for(const outcome of p.results)el("p",earlier,outcome);
  }
  el("a",earlier,"Вся история мира","timelineLink").href=$("world").href+"#history";
  showPrompt(body,item);
  if(item.attempts.length){
    const debug=fold(body,"Ответы Qwen · "+item.id+" · "+historyLabel(item).toLowerCase(),"code");
    el("p",debug,(item.model || "Модель не указана")+" · seed "+item.seed+" · попыток "+item.attempts.length,"subtle");
    item.attempts.forEach((a,i)=>{
      el("b",debug,"Попытка "+(i+1)+" · "+a.seconds+" с");
      el("p",debug,a.error||(a.rechecked?"Повторная проверка пройдена":"Проверка пройдена"),a.error?"error":"subtle");
      let text=a.answer;
      try{text=JSON.stringify(JSON.parse(text),null,2)}catch{}
      el("pre",debug,text);
    });
  }
  footer(detail,item);
}
function footer(detail,item){
  const foot=el("div",detail,"","footer line");
  const note=el("span",foot,"","note");
  const actions=el("div",foot,"","line");
  function add(text,action,glyph,style="primary"){
    const b=button(actions,text,glyph,style,()=>ask(action,item));b.disabled=busy;
  }
  if(item.status==="ready"){
    note.textContent=data.pending?"В графе уже есть "+data.pending.quest.id+". Заменится только план.":"События произойдут после прохождения.";
    add("Отклонить","reject","cross","danger");
    if(data.pending)add("Заменить "+data.pending.quest.id,"replace","exchange");
    else add("Добавить в граф","accept","plus");
  }else if(item.status==="planned"){
    note.textContent="Квест добавлен. Его последствия ещё не применены.";
    add("Отклонить","reject","cross","danger");add("Пройти квест","finish","tick");
  }else if(item.status==="rejected"){
    note.textContent="Вариант сохранён в отклонённых.";
    add("Вернуть","restore","undo");
  }else note.textContent={invalid:"Этот вариант нельзя добавить. В «Ответах Qwen» видны все попытки.",
    completed:"События уже записаны в хронологию.",stale:"Этот вариант относится к прошлому состоянию мира."}[item.status];
}
let confirmation;
function ask(action,item){
  if(busy)return;
  if(action==="replace"||action==="finish"||(action==="reject"&&item.status==="planned")){
    const existing=data.pending.quest;
    const text={
      replace:["Заменить "+existing.id+" в графе?",
        "Вместо «"+existing.title+"» появится «"+item.quest.title+"». События мира останутся прежними.","Заменить"],
      reject:["Убрать "+existing.id+" из графа?",
        "«"+existing.title+"» перейдёт в отклонённые. Пройденные задания сохранятся.","Убрать из графа"],
      finish:["Пройти "+existing.id+"?",
        "События «"+existing.title+"» будут записаны в хронологию. Изменения вступят в силу, заменить квест после этого нельзя.","Пройти и применить"]
    }[action];
    [$("question").textContent,$("explanation").textContent,$("confirm").textContent]=text;
    confirmation=()=>act(action,item);
    $("dialog").showModal();$("cancel").focus();
  }else act(action,item);
}
function message(text, undo){
  clearTimeout(timer);
  const box=$("toast");
  box.hidden=false;box.textContent=text;
  if(undo)el("button",box,"Отменить").onclick=()=>{box.hidden=true;act("restore",undo)};
  timer=setTimeout(()=>{box.hidden=true},undo?6500:3800);
}
async function request(path,options){
  let r;
  try{r=await fetch(path+storyQuery,{cache:"no-store",...options})}
  catch{throw Error("Нет связи с приложением. Запусти start.cmd и открой страницу заново.")}
  const result=await r.json();
  if(!r.ok)throw Error(result.error||"Ошибка локального приложения.");
  return result;
}
async function act(action,item){
  if(busy)return;
  const model = action === "generate" ? $("model").value : undefined;
  if(action === "generate" && !models.has(model)) return;
  const oldRun=run?.id, oldId=selected===data.pending?"plan":itemId(selected), oldTab=tab;
  const oldIndex=rows().indexOf(item);
  setBusy(true);
  $("toast").hidden=true;
  if(action==="generate")$("generate").textContent=models.get(model)+" пишет квест…";
  try{
    if(action==="refresh"){
      loadCatalog(await request("/api/state"));
      chooseRun(oldRun,oldId,oldTab);message("Список обновлён");return;
    }
    const result=await request("/api/action",{method:"POST",
      headers:{"Content-Type":"application/json","X-Quest-Token":boot.token},
      body:JSON.stringify({action,version:data.version,key:item?.key,model})});
    loadCatalog(result.data);
    if(action==="generate"){
      chooseRun(result.run);
      message(selected?.status==="invalid"?"Qwen ответила, но проверка не пройдена":"Новый вариант готов");
    }else{
      const containsItem=r=>r.items.some(i=>i.key===item.key);
      const found=runs.find(r=>r.id===oldRun && containsItem(r))||runs.find(containsItem);
      let target=found?.items.find(i=>i.key===item.key);
      if(action==="reject"){
        const remaining=found?.items.filter(i=>i.status==="ready")||[];
        target=remaining[Math.max(0,Math.min(oldIndex,remaining.length-1))]||target;
      }
      chooseRun(found?.id,itemId(target));
      message({reject:"Вариант отклонён",restore:"Вариант возвращён",finish:"События записаны в мир",
        accept:"Квест добавлен в граф",replace:"План заменён"}[action],action==="reject"?item:null);
    }
  }catch(error){
    $("warnings").textContent=error.message;$("warnings").hidden=false;
    $("warnings").scrollIntoView({block:"nearest"});
  }finally{
    setBusy(false);
    $("generate").textContent="Новый вариант";$("generate").prepend(icon("plus"));
  }
}
function openStory(){
  const title=(boot.snapshot||boot.data).title;
  $("title").hidden=false;
  $("title").textContent=title;
  document.title=title+" · Летопись";
  $("home").hidden=false;
  $("home").prepend(icon("folder"));
  if(boot.snapshot){
    $("proposals").hidden=false;
    $("proposals").href=storyQuery;
    $("graphs").hidden=false;
    renderWorld($("graphs"),boot.snapshot);
    return;
  }
  $("review").hidden=false;
  $("world").hidden=false;
  $("world").href=storyQuery+"&view=world";
  $("world").prepend(icon("nodes"));
  setupModels();
  setBusy(false);
  $("cancel").onclick=()=>$("dialog").close();
  $("confirm").onclick=()=>{$("dialog").close();confirmation()};
  $("generate").prepend(icon("plus"));
  $("refresh").append(icon("refresh"));
  $("refresh").onclick=()=>act("refresh");
  $("generate").onclick=()=>act("generate");
  $("runs").onchange=()=>{chooseRun($("runs").value);$("list").scrollTop=0};
  loadCatalog(boot.data);
  chooseRun(route().get("run"),route().get("id"),route().get("tab"));
}
if(boot.stories)showLibrary();
else openStory();
