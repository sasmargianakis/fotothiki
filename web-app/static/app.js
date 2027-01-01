"use strict";
const $ = selector => document.querySelector(selector);
const head = $("header"), body = $("section"), modal = $("dialog");
function el(tag, text="", cls="") {
  const node=document.createElement(tag); node.textContent=text; node.className=cls; return node;
}
function say(text) {
  const box=modal.open ? modal.querySelector(".feedback") || $("#notice") : $("#notice");
  box.textContent=text; box.hidden=false;
  clearTimeout(box.timer); box.timer=setTimeout(()=>box.hidden=true,5500);
}
function run(action) {
  return async event => {try {await action(event)} catch(err) {say(err.message)}};
}
function btn(label, action, cls="") {
  const b=el("button",label,cls); b.type="button"; b.onclick=run(action); return b;
}
function signedIn(ok) {
  generation++;visible=[];refs={};folder="";$("#notice").replaceChildren();
  modal.close(); modal.replaceChildren(); body.replaceChildren(); head.replaceChildren();
  $("#shell").hidden=!ok; $("#login").hidden=ok; $("#login").reset();
}
async function api(url, data, binary=false, signal) {
  const r=await fetch(url,{signal,cache:"no-store",...(data===undefined?{}:{
    method:"POST",headers:{"Content-Type":"application/json","X-Fotothiki":"1"},body:JSON.stringify(data)})});
  if(r.status===401||(r.status===403&&url==="/me")){signedIn(false);throw Error("Sign in to continue.")}
  if(!r.ok) throw Error(({409:"Photo changed. Refresh and retry.",429:"Try again in five minutes.",
    403:"Access denied.",503:"Service unavailable. Check configuration."})[r.status] || "Could not finish. Check storage and retry.");
  return binary?r.blob():r.json();
}
const pages={};
let current="",generation=0;
async function go(name) {
  current=name; generation++; modal.close(); body.replaceChildren(); head.replaceChildren(el("h1",name));
  const nav=$("nav"); nav.replaceChildren();
  for(const key of Object.keys(pages)) nav.append(btn(key,()=>go(key),key===name?"active":""));
  await pages[name]();
}
pages.Folders=()=>{};
pages.Account=async()=>{
  const id=generation;
  const {access}=await api("/me");
  if(id!==generation)return;
  async function logout(everywhere=false,edge=false){
    if(everywhere&&!confirm("Sign out of Fotothiki on every device? This does not revoke desktop share keys or Cloudflare Access."))return;
    await api("/logout",{everywhere});
    sessions?.postMessage("logout");
    signedIn(false);
    location.replace(edge?"/cdn-cgi/access/logout":"/");
  }
  body.append(btn("Sign out on this device",()=>logout()),
    btn("Sign out of Fotothiki everywhere",()=>logout(true)));
  if(access)body.append(btn("Sign out of Fotothiki and Cloudflare Access here",()=>logout(false,true)));
};
$("#login").onsubmit=run(async e=>{
  e.preventDefault();
  await api("/login",{password:$("#password").value,code:$("#code").value});
  await enter(await api("/me"));
});
async function enter({version}){
  signedIn(true);$("#version").textContent=version;await go("Folders");
}
const start=run(async()=>{
  let me;
  try {me=await api("/me")} catch {signedIn(false);return}
  await enter(me);
});
// Only a page restored by Back. The first start is the last line: a proxy may run this after pageshow.
window.addEventListener("pageshow",e=>{if(e.persisted)start()});
window.addEventListener("pagehide",()=>signedIn(false));

let refs={},folder="",sort="name",section="Folders",visible=[],revision=0;
function imageUrl(path,kind="thumb"){
  return "/image?"+new URLSearchParams({id:refs[path],kind,v:revision});
}
function leaf(path){return path.split("/").pop()}
pages.Folders=()=>browse("Folders","");
// Tiles or rows for the folders. Each browser remembers its own choice.
function folderViews(albums){
  const box=el("div","","views");
  const set=view=>{
    albums.classList.toggle("list",view==="List");
    for(const b of box.children){
      b.classList.toggle("active",b.name===view);b.setAttribute("aria-pressed",b.name===view);
    }
  };
  for(const [view,shape] of [["Tiles","M1 1h6v6H1zM9 1h6v6H9zM1 9h6v6H1zM9 9h6v6H9z"],
                             ["List","M1 2h14v2H1zM1 7h14v2H1zM1 12h14v2H1z"]]){
    const b=btn("",()=>{localStorage.folders=view;set(view)});
    b.name=view;b.innerHTML='<svg viewBox="0 0 16 16" aria-hidden="true"><path d="'+shape+'"/></svg>'+view;
    box.append(b);
  }
  set(localStorage.folders==="List"?"List":"Tiles");
  return box;
}
async function browse(group,path){
  const id=++generation;
  folder=path;section=group;
  head.replaceChildren();
  if(path) head.append(btn("‹ Back",()=>browse(group,group==="Folders"?path.split("/").slice(0,-1).join("/"):"")));
  head.append(el("h1",path||group),btn("Refresh",async()=>{
    await api("/refresh",{});revision++;if(generation===id)await browse(group,path);
  }));
  body.replaceChildren(el("p","Loading…"));
  const data=await api("/browse",{path,sort,group});
  if(generation!==id)return;
  refs=data.refs;
  const search=el("input","","grow");search.placeholder="Search by name";search.type="search";
  const bar=el("div","","bar"),count=el("small"),albums=el("div","","albums"),grid=el("div","","grid");
  bar.append(search,btn(sort==="name"?"Name ↑":"Date ↓",()=>{
    sort=sort==="name"?"date":"name";return browse(group,path);
  }));
  if(group==="Folders")bar.append(folderViews(albums));
  body.replaceChildren(bar,count,albums,grid);
  const picked=new Set();let selecting=false;
  const publish=btn("Share selected",()=>shareDialog({paths:[...picked]},picked.size+" photos"));
  publish.hidden=true;
  bar.append(btn("Select",e=>{selecting=!selecting;e.target.textContent=selecting?"Cancel":"Select";picked.clear();publish.hidden=true;filter()}),publish);
  if(path&&group!=="People")bar.append(btn("Share entire "+(group==="Tags"?"tag":"folder"),()=>shareDialog(group==="Tags"?{tag:path}:{folder:path},path)));
  function filter(){
    albums.replaceChildren();grid.replaceChildren();visible=[];
    const query=search.value.trim().toLowerCase();
    let matches=0;
    for(const [key,n] of data.items){
      const label=group!=="Folders"&&n>=0?key:leaf(key);
      if(!label.toLowerCase().includes(query)) continue;
      matches++;
      if(n>=0){
        const b=btn("",()=>browse(group,key),"album");
        b.append(el("span",label),el("small",n.toLocaleString("en")+(n===1?" photo":" photos")));albums.append(b);
      }else if(n===-2) grid.append(el("p",label+" · Conflict"));
      else visible.push(key);
    }
    count.textContent=matches?matches+" results":"No matches";
    let offset=0;
    function more(){
      const stop=Math.min(offset+90,visible.length);
      while(offset<stop){
        const key=visible[offset++],b=btn("",()=>{
          if(!selecting)return showPhoto(key);
          if(picked.has(key))picked.delete(key);else picked.add(key);
          b.classList.toggle("picked",picked.has(key));publish.hidden=!picked.size;publish.textContent="Share "+picked.size;
        },"tile"),img=el("img");
        img.loading="lazy";img.alt="";img.src=imageUrl(key);
        img.onerror=()=>{img.alt="Preview unavailable"};
        b.classList.toggle("picked",picked.has(key));b.title=key;b.append(img,el("span",leaf(key)));grid.append(b);
      }
      if(offset<visible.length){
        const next=btn("Load more",()=>{next.remove();more()});grid.append(next);
      }
    }
    more();
  }
  search.oninput=filter;filter();
}

const actions=[];
function showPhoto(path){
  const i=visible.indexOf(path),bar=el("div","","bar"),stage=el("div","","stage");
  const img=el("img"),tools=el("div","","bar");
  const move=n=>{if(visible[i+n]) showPhoto(visible[i+n])};
  const prev=btn("‹ Prev",()=>move(-1)),next=btn("Next ›",()=>move(1));
  prev.disabled=i<=0;next.disabled=i+1>=visible.length;
  bar.append(btn("Close",()=>modal.close()),el("strong",leaf(path),"grow"),prev,next);
  img.src=imageUrl(path,"display");img.alt=path;
  img.onerror=()=>stage.replaceChildren(el("p","Preview missing. Sync on desktop, then refresh."));
  const zoom=()=>stage.classList.toggle("zoom");
  img.onclick=zoom;tools.append(btn("Zoom",zoom));
  for(const [title,handler] of actions)tools.append(btn(title,()=>handler(path)));
  let start;
  stage.ontouchstart=e=>{start=e.touches.length===1?e.touches[0]:null};
  stage.ontouchend=e=>{
    if(!start||stage.classList.contains("zoom"))return;
    const end=e.changedTouches[0], dx=end.clientX-start.clientX;
    if(Math.abs(dx)>Math.max(60,Math.abs(end.clientY-start.clientY)))move(dx<0?1:-1);
  };
  modal.onkeydown=e=>{
    if(e.key==="ArrowLeft")move(-1);
    if(e.key==="ArrowRight")move(1);
  };
  stage.append(img);modal.className="viewer";modal.replaceChildren(bar,stage,tools,el("small","","feedback"));
  if(!modal.open)modal.showModal();
}

for(const group of ["People","Tags"])pages[group]=()=>browse(group,"");

function form(title){
  modal.className="";modal.onkeydown=null;
  const panel=el("div","","stack");
  panel.append(el("h1",title));modal.replaceChildren(panel,el("small","","feedback"));
  if(!modal.open)modal.showModal();
  return panel;
}
function field(parent,title,value="",type="text"){
  const label=el("label",title),input=el("input");
  input.type=type;input.value=value;label.append(input);parent.append(label);return input;
}
actions.push(["Tags",async path=>{
  const {names,version}=await api("/tags",{path});
  const panel=form("Tags"),remove=new Set();
  for(const name of names)panel.append(btn(name, e=>{
    if(remove.has(name))remove.delete(name);else remove.add(name);
    e.target.textContent=(remove.has(name)?"Remove · ":"")+name;
  }));
  const tag=field(panel,"New tag");
  panel.append(btn("Save tags",async()=>{
    await api("/tags",{path,version,add:tag.value.trim()?[tag.value]:[],remove:[...remove]});
    modal.close();await browse(section,folder);
  },"primary"),btn("Cancel",()=>showPhoto(path)));
}]);

const adjustmentTools=[];
actions.push(["Edit",async path=>{
  let state;
  try{state=await api("/edit/start",{path})}
  catch(error){
    if(!/\.(arw|nef|dng|cr2|cr3|orf|raf|rw2)$/i.test(path)||!confirm("Preview unavailable. Try editing the original on the server?"))throw error;
    state=await api("/edit/start",{path,original:true});
  }
  const layout=el("div","","editor"),img=el("img"),controls=el("div","","stack controls");
  const bar=el("div","","bar"),feedback=el("small","","feedback");
  modal.onkeydown=null;
  bar.append(btn("Cancel",()=>showPhoto(path)),el("strong",leaf(path),"grow"));
  layout.append(img,controls);modal.replaceChildren(bar,layout,feedback);
  let timer,controller,url;
  const close=()=>{
    clearTimeout(timer);controller?.abort();
    if(url)URL.revokeObjectURL(url);
    api("/edit/close",{ticket:state.ticket}).catch(()=>{});
  };
  const cancel=bar.firstChild;
  cancel.onclick=()=>{modal.close();showPhoto(path)};
  modal.addEventListener("close",close,{once:true});
  function render(mode="light"){
    clearTimeout(timer);controller?.abort();
    timer=setTimeout(async()=>{
      controller=new AbortController();
      try{
        const blob=await api("/edit/render",{...state,mode},true,controller.signal);
        if(url)URL.revokeObjectURL(url);
        img.src=url=URL.createObjectURL(blob);
      }catch(e){if(e.name!=="AbortError")say(e.message)}
    },80);
  }
  const sliders=[];
  function sync(){
    sliders.forEach((s,i)=>{s.input.value=state.light[i];s.value.textContent=s.name+"  "+state.light[i]});
    render();
  }
  const before=btn("Before",e=>{
    const pressed=e.target.classList.toggle("active");
    e.target.textContent=pressed?"After":"Before";render(pressed?"before":"light");
  });
  bar.append(before);
  controls.append(el("h2",state.preview?"Light · RAW preview":"Light"),
    btn("Auto",async()=>{state.light=(await api("/edit/auto",{ticket:state.ticket})).light;sync()}),
    btn("Reset Light",()=>{state.light.fill(0);sync()}));
  ["Exposure","Contrast","Highlights","Shadows","Whites","Blacks"].forEach((name,i)=>{
    const label=el("label"),value=el("span"),input=el("input");
    Object.assign(input,{type:"range",min:i?-100:-5,max:i?100:5,step:i?1:.05});
    input.oninput=()=>{state.light[i]=Number(input.value);sync()};
    label.append(value,input);controls.append(label);sliders.push({name,value,input});
  });
  const asShot=btn("As shot",()=>{state.wb.fill(0);showBalance();render()});
  const heading=el("div","","bar");heading.append(el("h2","White balance","grow"),asShot);controls.append(heading);
  const shifts=["Temperature","Tint"].map((name,i)=>{
    const label=el("label"),value=el("span"),input=el("input");
    Object.assign(input,{type:"range",min:-state.wb_limit,max:state.wb_limit,step:1});
    input.oninput=()=>{state.wb[i]=Number(input.value);showBalance();render()};
    label.append(value,input);controls.append(label);return{name,value,input};
  });
  function showBalance(){
    shifts.forEach((s,i)=>{s.input.value=state.wb[i];s.value.textContent=s.name+"  "+state.wb[i]});
    asShot.disabled=!state.wb.some(Boolean);
  }
  showBalance();
  for(const tool of adjustmentTools)tool({state,render,controls,img,bar,path});
  sync();
}]);

const cropTools=[];
adjustmentTools.push(({state,render,controls,img})=>{
  const angle=field(controls,"Straighten","0","range");
  Object.assign(angle,{min:-45,max:45,step:0.1,value:state.crop.angle});
  let pending=Promise.resolve();
  const saveButton=()=>modal.querySelector(".primary");
  function change(op,value="",dx=0,dy=0){
    saveButton().disabled=true;
    pending=pending.then(async()=>{
      state.crop=(await api("/edit/geometry",{ticket:state.ticket,crop:state.crop,op,value,dx,dy})).crop;
      angle.value=state.crop.angle;render();
    }).catch(e=>say(e.message));
    const last=pending;
    pending.then(()=>{if(last===pending&&saveButton())saveButton().disabled=false});
    return pending;
  }
  angle.onchange=()=>change("angle",angle.value);
  const controlsRow=el("div","","bar");
  controlsRow.append(btn("↶ 90°",()=>change("turn",-1)),btn("↷ 90°",()=>change("turn",1)));
  controls.append(controlsRow);
  for(const tool of cropTools)tool({state,change,controls,img});
});

function choices(parent,title,entries,selected){
  const label=el("label",title),select=el("select");
  for(const [key,text] of entries)select.add(new Option(text,key));
  select.value=selected;label.append(select);parent.append(label);return select;
}
cropTools.push(({state,change,controls,img})=>{
  const aspect=choices(controls,"Crop shape",Object.entries(state.aspects),state.crop.aspect);
  aspect.onchange=()=>change("aspect",aspect.value);
  const handle=choices(controls,"Drag preview to",[
    ["move","Move crop"],["tl","Resize top left"],["br","Resize bottom right"],
    ["r","Adjust width"],["b","Adjust height"]
  ],"move");
  let down;
  img.onpointerdown=e=>{
    e.preventDefault();img.setPointerCapture(e.pointerId);down=[e.clientX,e.clientY];
  };
  img.onpointerup=e=>{
    if(!down)return;
    const scale=Math.min(img.clientWidth/img.naturalWidth,img.clientHeight/img.naturalHeight);
    change(handle.value,"",(e.clientX-down[0])*state.crop.w/(scale*img.naturalWidth),
      (e.clientY-down[1])*state.crop.h/(scale*img.naturalHeight));down=null;
  };
  img.onpointercancel=()=>{down=null};
  controls.append(btn("Reset crop",()=>{aspect.value="original";return change("reset")}));
});

adjustmentTools.push(({state,bar})=>{
  bar.append(btn("Save",async e=>{
    e.target.disabled=true;
    try{
      await api("/edit/save",state);
      revision++;modal.close();await browse(section,folder);say("Edits saved");
    }finally{e.target.disabled=false}
  },"primary"));
});

const account=pages.Account;
pages.Account=async()=>{
  const id=generation;
  await account();
  if(id!==generation)return;
  const {paths}=await api("/pending");
  if(generation!==id)return;
  body.append(el("h2","Pending changes"));
  if(!paths.length)body.append(el("p","Everything is saved."));
  for(const path of paths)body.append(btn("Retry · "+path,async()=>{
    await api("/retry",{path});revision++;await go("Account");
  }),btn("Discard local change",async()=>{
    if(!confirm("Discard the pending local change to "+path+"? Published changes stay on storage."))return;
    await api("/discard",{path});revision++;await go("Account");
  }));
};

actions.push(["Export", async path=>{
  const {presets}=await api("/presets");
  const box=form("Export");
  const preset=choices(box,"Size",[["original","Full size"],...presets],"original");
  const format=choices(box,"Format",[["jpg","JPEG"],["webp","WebP"]],"jpg");
  const fit=choices(box,"Fixed shapes",[["crop","Crop to fill"],["border","Black border"]],"crop");
  box.append(btn("Download",async e=>{
    e.target.disabled=true;
    try{
      const data=await api("/export",{path,preset:preset.value,format:format.value,border:fit.value==="border"},true);
      const a=el("a");a.href=URL.createObjectURL(data);
      a.download=leaf(path).replace(/\.[^.]*$/,"")+"."+format.value;
      a.click();setTimeout(()=>URL.revokeObjectURL(a.href),60000);
    }finally{e.target.disabled=false}
  },"primary"),btn("Back",()=>showPhoto(path)));
}]);

function shareDialog(source,name){
  const panel=form("Publish gallery");
  panel.append(el("p",source.folder?"All photos including subfolders. Filters do not apply.":source.tag?"All photos with this tag. Filters do not apply.":name),
    el("p","Anyone with the link can view and download these JPEGs."));
  const title=field(panel,"Public title",source.folder?leaf(name):name),days=field(panel,"Days before expiry","30","number");
  const size=choices(panel,"Download size",[["large","Large"],["full","Full resolution"]],"large");
  panel.append(btn("Cancel",()=>modal.close()),btn("Publish",async e=>{
    e.target.disabled=true;
    try{
      await api("/share",{...source,title:title.value,days:days.value,size:size.value});
      await go("Shared");
    }finally{e.target.disabled=false}
  },"primary"));
}
actions.push(["Share",path=>shareDialog({paths:[path]},leaf(path))]);
pages.Shared=async()=>{
  const id=generation;
  head.append(btn("Refresh",()=>go("Shared")));
  const data=await api("/shared");
  if(id!==generation)return;
  for(const job of data.jobs){
    const row=el("div","","bar");
    row.append(el("strong",job.title),el("span",job.state+" · "+job.done+"/"+job.total));
    if(job.skipped.length)row.append(el("small","Skipped · "+job.skipped.join(", ")));
    if(job.state!=="check cancellation")row.append(btn("Cancel publication",()=>revoke([],[job])));
    if(job.state==="failed")row.append(btn("Retry",async()=>{
      let result=await api("/resume",{id:job.id});
      if(result.changed){
        if(!confirm("Changed since publication: "+result.changed.join(", ")+
          ". Retry with the old edits and skip replaced originals? Cancel to publish a fresh gallery instead."))return;
        result=await api("/resume",{id:job.id,confirm:result.changed});
        if(result.changed)throw Error("Photos changed again. Review before retrying.");
      }
      await go("Shared");
    }));
    body.append(row);
  }
  function revoke(items,jobs=[]){
    const panel=form("Revoke "+items.length+" link(s) and cancel "+jobs.length+" publication(s)?");
    panel.append(el("p","Published copies will be removed. Your library stays intact."),
      el("p",items.concat(jobs).map(g=>g.title).join(", ")),btn("Cancel",()=>modal.close()),
      btn("Revoke permanently",async()=>{
        const {failed,unresolved}=await api("/revoke",{jobs:jobs.map(j=>j.id),slugs:items.map(g=>g.slug)});
        await go("Shared");
        if(unresolved.length)say("Cancellation pending. Refresh and check galleries.");
        if(failed.length)say("Could not revoke "+items.filter(g=>failed.includes(g.slug)).map(g=>g.title).join(", "));
      }));
  }
  const list=data.galleries;
  if(list.length||data.jobs.length)body.append(btn("Revoke all",()=>revoke(list,data.jobs)));
  else body.append(el("p","No published galleries"));
  for(const g of list){
    const row=el("div","","bar"),a=el("a",g.title);
    a.href=g.url;a.target="_blank";a.rel="noreferrer";
    row.append(a,el("small",g.photos_count+" photos · expires "+g.expires_on+" · "+g.views+" views · "+
      (g.zip_downloads+g.photo_downloads)+" downloads"),btn("Copy link",async()=>{
      await navigator.clipboard.writeText(g.url);say("Link copied");
    }),btn("Revoke",()=>revoke([g])));
    row.append(btn("Extend 30 days",async()=>{await api("/renew",{slug:g.slug});await go("Shared")}));
    if(navigator.share)row.append(btn("Share",()=>navigator.share({title:g.title,url:g.url})));
    body.append(row);
  }
  if(data.jobs.some(j=>["running","queued"].includes(j.state)))
    setTimeout(()=>{if(id===generation&&!modal.open)run(()=>go("Shared"))()},4000);
};

const sessions=window.BroadcastChannel?new BroadcastChannel("fotothiki-session"):null;
if(sessions)sessions.onmessage=()=>{signedIn(false);location.replace("/")};
// api() clears the page when the server refuses the session. A dropped connection or a
// busy server says nothing about the session, so it never discards unsaved adjustments.
function checkSession(){
  if(!document.hidden&&!$("#shell").hidden)api("/me").catch(()=>{});
}
document.addEventListener("visibilitychange",checkSession);
setInterval(checkSession,30000);
start();
