const $=s=>document.querySelector(s),$$=s=>[...document.querySelectorAll(s)];
let items=[],providers=[];
const esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const typ=u=>{const s=String(u).toLowerCase().split("?")[0];return s.includes(".pdf")||s.includes("pdf")?"pdf":(/\.m3u8|\.mp4|\.mpd|\/videos\//.test(s)?"video":"other")};
function resourceOpenUrl(x){try{const u=new URL(x.url);if(x.type==="video"&&u.protocol==="https:"&&u.hostname==="vidyagram-recorded.b-cdn.net"&&/\.m3u8(?:\?|$)/i.test(x.url))return "/watch?url="+encodeURIComponent(x.url)}catch(e){}return x.url}
function resourceOpenLabel(x){return resourceOpenUrl(x)!==x.url?"▶ Open browser player":x.url}
function update(){const tgCount=$("#tgQueueCount");if(tgCount)tgCount.textContent=items.length+" ITEMS";const tgPublish=$("#tgPublish");if(tgPublish)tgPublish.disabled=items.length===0 || ($("#tgConnection") && $("#tgConnection").textContent!=="CHANNEL READY");const v=items.filter(x=>x.type==="video").length,p=items.filter(x=>x.type==="pdf").length;
 $("#total").textContent=items.length;$("#videos").textContent=v;$("#pdfs").textContent=p;$("#others").textContent=items.length-v-p;$("#count").textContent=items.length+" ITEMS";
 const f=$("#filter").value,q=$("#search").value.toLowerCase(),a=items.map((x,i)=>({...x,i})).filter(x=>(f==="all"||x.type===f)&&(x.name+" "+x.url).toLowerCase().includes(q));
 $("#shown").textContent=a.length+" shown / "+items.length+" total";
 $("#rows").innerHTML=a.length?a.map(x=>'<tr><td>'+esc(x.name)+'</td><td><span class="chip '+esc(x.type)+'">'+esc(x.type.toUpperCase())+'</span></td><td class="url" title="'+esc(x.url)+'"><a href="'+esc(resourceOpenUrl(x))+'" data-open-resource="'+x.i+'" target="_blank" rel="noopener noreferrer">'+esc(resourceOpenLabel(x))+'</a></td><td>'+(x.type==="video"?'<button class="preview" data-play="'+x.i+'">▶ Play</button> ':'')+'<button class="del" data-del="'+x.i+'">×</button></td></tr>').join(""):'<tr><td colspan="4" class="empty">No matching resources</td></tr>'}
function parse(){let n=0;$("#source").value.split(/\r?\n/).forEach(line=>{line=line.trim();if(!line)return;const m=line.match(/^(.*?)\s*[:|]\s*(https?:\/\/\S+)$/i),u=m?m[2]:(line.match(/https?:\/\/\S+/i)||[])[0];if(!u)return;items.push({name:m?m[1].trim():(u.split("/").pop().split("?")[0]||"Resource "+(items.length+1)),url:u,type:typ(u)});n++});$("#source").value="";update();alert(n+" link(s) parsed")}
function view(v){Array.from(document.querySelectorAll(".view")).forEach(x=>x.classList.toggle("active",x.id===v));Array.from(document.querySelectorAll("nav button")).forEach(x=>x.classList.toggle("active",x.dataset.view===v));$("#title").textContent=({overview:"Overview",batch:"Batch Extractor",telegram:"Telegram Bot",cipher:"Cipher Lab",providers:"Provider Adapters",export:"Export & Commands"})[v];$("#side").classList.remove("open")}
$$("nav button").forEach(b=>b.onclick=()=>view(b.dataset.view));$$("[data-go]").forEach(b=>b.onclick=()=>view(b.dataset.go));$("#menu").onclick=()=>$("#side").classList.toggle("open");
$("#parse").onclick=parse;$("#clearSource").onclick=()=>$("#source").value="";$("#filter").onchange=update;$("#search").oninput=update;
let activeHls=null, playerAttempt=0, playerCandidates=[], playerSkippedDrm=0;
function closePlayer(){if(activeHls){activeHls.destroy();activeHls=null}const v=$("#mediaPlayer");if(v){v.pause();v.removeAttribute("src");v.load()}playerAttempt=0;playerCandidates=[];playerSkippedDrm=0;$("#playerModal").hidden=true;$("#playerStatus").textContent=""}
function qualityOf(url){const m=String(url||"").match(/\/(240|360|480|720|1080)p\//i);return m?Number(m[1]):0}
function renditionKey(x){
 const name=String(x.name||"").trim().toLowerCase().replace(/\s+/g," ");
 if(!name)return [x.subject||"",x.topic||"",x.url||""].join("|");
 return [String(x.subject||"").trim().toLowerCase(),String(x.topic||"").trim().toLowerCase(),name].join("|");
}
function sourceRank(url){
 const host=(()=>{try{return new URL(url).hostname.toLowerCase()}catch(e){return ""}})();
 // Prefer the direct AppX MP4 when the manifest contains both MP4 and HLS
 // for the same lecture. HLS remains an automatic fallback.
 if(["appxcontent-mcdn.akamai.net.in","appxcontent.kaxa.in","appx-content-v2.classx.co.in","static-db.appx.co.in","static-db-v2.appx.co.in","static-db-v3.appx.co.in"].includes(host))return 0;
 if(host==="appx-transcoded-videos-mcdn.akamai.net.in")return 1;
 if(host==="transcoded-videos-v2.classx.co.in")return 2;
 if(host==="transcoded-videos-legacy.classx.co.in")return 3;
 if(host==="liveclasses-so.classx.co.in")return 4;
 if(host==="appx-recordings-mcdn.akamai.net.in")return 5;
 return 6;
}
function candidatesFor(item){
 const key=renditionKey(item), found=items.filter(x=>x.type==="video"&&renditionKey(x)===key);
 const unique=[...new Map(found.map(x=>[x.url,x])).values()];
 const drmRecording=/^(?:https:\/\/)?(?:appx-recordings-mcdn\.akamai\.net\.in|transcoded-recordings\.classx\.co\.in)\/drm\//i;
 playerSkippedDrm=unique.filter(x=>drmRecording.test(x.url)).length;
 const playable=unique.filter(x=>!drmRecording.test(x.url));
 const rank=q=>q===720?0:q===480?1:q===360?2:q===240?3:q===1080?4:q===0?5:6;
 playable.sort((a,b)=>sourceRank(a.url)-sourceRank(b.url)||rank(qualityOf(a.url))-rank(qualityOf(b.url))||qualityOf(b.url)-qualityOf(a.url));
 return playable.map(x=>x.url);
}
function playItem(index){
 const item=items[index];if(!item||item.type!=="video")return;
 const modal=$("#playerModal"),video=$("#mediaPlayer"),status=$("#playerStatus");
 closePlayer();modal.hidden=false;$("#playerTitle").textContent=item.name||"Video preview";
 playerCandidates=candidatesFor(item);if(!playerCandidates.length){status.textContent=playerSkippedDrm?"Only DRM-protected recording URL(s) found; this player has no configured DRM license.":"No usable video source found.";return}
 playerAttempt=0;loadPlayerCandidate();
}
function hlsProxyUrl(url){return "/api/proxy/hls?url="+encodeURIComponent(url)}
function loadPlayerCandidate(){
 const video=$("#mediaPlayer"),status=$("#playerStatus"),url=playerCandidates[playerAttempt];
 if(!url){status.textContent="Playback failed · no usable rendition found.";return}
 if(activeHls){activeHls.destroy();activeHls=null}
 video.pause();video.removeAttribute("src");video.load();
 const q=qualityOf(url);status.textContent="Trying "+(q?q+"p":"original")+" · "+(playerAttempt+1)+"/"+playerCandidates.length+"…";
 const retry=reason=>{
  if(playerAttempt+1<playerCandidates.length){playerAttempt++;status.textContent=(reason||"Rendition unavailable")+" · trying "+(qualityOf(playerCandidates[playerAttempt])||"original")+"p fallback…";loadPlayerCandidate()}
  else status.textContent="Playback failed: "+(reason||"CDN stream unavailable")+". Tried "+playerCandidates.length+" source(s)."+(playerSkippedDrm?" "+playerSkippedDrm+" DRM-protected recording source(s) were skipped because no license is configured.":"")+" URLs may be missing, expired or blocked by CDN.";
 };
 if(/\.m3u8(?:\?|$)/i.test(url)){
  if(window.Hls&&Hls.isSupported()){
   activeHls=new Hls({enableWorker:true});
   activeHls.loadSource(hlsProxyUrl(url));activeHls.attachMedia(video);
   activeHls.on(Hls.Events.MANIFEST_PARSED,()=>{
    const levels=activeHls.levels||[];
    const eligible=levels.map((l,i)=>({i,h:Number(l.height)||0})).filter(x=>x.h>0&&x.h<=720);
    const target=eligible.length?eligible.reduce((a,b)=>b.h>a.h?b:a):levels.map((l,i)=>({i,h:Number(l.height)||0})).filter(x=>x.h>0).reduce((a,b)=>b.h<a.h?b:a,null);
    if(target){activeHls.autoLevelCapping=target.i;activeHls.startLevel=target.i}
    status.textContent="Stream ready · "+(q?q+"p rendition":"adaptive")+" · max 720p";
    video.play().catch(()=>{status.textContent="Stream ready · press Play"});
   });
   activeHls.on(Hls.Events.ERROR,(_,d)=>{if(d.fatal)retry(d.details||d.type||"HLS error")});
  }else if(video.canPlayType("application/vnd.apple.mpegurl")){
   video.src=hlsProxyUrl(url);
   video.addEventListener("loadedmetadata",()=>{status.textContent="Stream ready · "+(q?q+"p":"original");video.play().catch(()=>{status.textContent="Stream ready · press Play"})},{once:true});
   video.addEventListener("error",()=>retry("Native HLS error"),{once:true});
  }else retry("Native HLS unsupported · switching to alternate source");
 }else{
  video.src=url;
  video.addEventListener("canplay",()=>{status.textContent="Ready · "+(q?q+"p":"original");video.play().catch(()=>{status.textContent="Ready · press Play"})},{once:true});
  video.addEventListener("error",()=>retry("Media URL error"),{once:true});
 }
}

$("#diagnoseHls").onclick=async()=>{
 const out=$("#hlsDiagnostic"),btn=$("#diagnoseHls");
 const all=[...new Set(playerCandidates||[])].slice(0,12);
 const hls=all.filter(u=>/\.m3u8(?:\?|$)/i.test(u)).slice(0,6);
 const direct=all.filter(u=>!/\.m3u8(?:\?|$)/i.test(u)).slice(0,12);
 if(!all.length){out.hidden=false;out.textContent="No media source URLs found for this video.";return}
 btn.disabled=true;out.hidden=false;out.textContent="Checking HLS playlists and direct-media byte ranges…";
 const sections=[];
 try{
  if(hls.length){
   const r=await fetch("/api/diagnostics/hls",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({urls:hls})});
   const d=await r.json();if(!r.ok)throw Error(d.detail||"HLS diagnostic failed");
   sections.push("HLS SOURCES\n"+(d.results||[]).map((x,i)=>"Rendition "+(i+1)+": "+(x.url||"")+"\nMaster: "+(x.http_status??x.error??"unknown")+(x.playlist===undefined?"":" · playlist: "+x.playlist)+(x.child?"\nChild: "+JSON.stringify(x.child):"")+(x.first_segment?"\nFirst segment: "+JSON.stringify(x.first_segment):"")).join("\n\n"));
  }
  if(direct.length){
   const r=await fetch("/api/diagnostics/media",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({urls:direct})});
   const d=await r.json();if(!r.ok)throw Error(d.detail||"Media diagnostic failed");
   sections.push("DIRECT MEDIA SOURCES (byte-range probe)\n"+(d.results||[]).map((x,i)=>"Source "+(i+1)+": "+(x.url||"")+"\nHTTP: "+(x.http_status??x.error??"unknown")+" · "+(x.content_type||"")+(x.content_range?"\nRange: "+x.content_range:"")+(x.note?"\n"+x.note:"")).join("\n\n"));
  }
  out.textContent=sections.join("\n\n");
 }catch(e){out.textContent="Diagnostic failed: "+e.message}
 finally{btn.disabled=false}
};

$("#playerClose").onclick=closePlayer;$("#playerModal").addEventListener("click",e=>{if(e.target===$("#playerModal"))closePlayer()});
$("#rows").onclick=async e=>{const a=e.target.closest("[data-open-resource]");if(a){const index=Number(a.dataset.openResource),item=items[index];if(item?.source_provider==="yodha"&&item.type==="pdf"&&item.source_item_id&&webSessionId){e.preventDefault();const popup=window.open("about:blank","_blank");if(!popup){alert("Allow pop-ups to open refreshed Yodha PDFs.");return}popup.document.write("<title>Refreshing PDF…</title><p style='font:16px sans-serif;padding:24px'>Refreshing secure PDF link…</p>");try{const d=await webRequest("/api/adapters/yodha/refresh-media",{session_id:webSessionId,batch_id:item.source_batch_id||$("#webBatch").value,source_item_id:item.source_item_id,source_parent_id:item.source_parent_id||"-1",source_page_start:Number(item.source_page_start||0),source_kind:item.source_kind||"PDF",media_type:"pdf"});popup.location.replace(d.url)}catch(err){popup.close();alert("Yodha PDF refresh failed: "+err.message+"\nReconnect to Yodha and extract the batch again if the session expired.")}return}}const p=e.target.closest("[data-play]");if(p){playItem(Number(p.dataset.play));return}const b=e.target.closest("[data-del]");if(b){items.splice(+b.dataset.del,1);update()}};
$("#clearBatch").onclick=()=>{if(confirm("Clear all batch items?")){items=[];update()}};
$("#sample").onclick=()=>{items=[{name:"Sample lecture",url:"https://cdn.example.com/lesson/master.m3u8",type:"video"},{name:"Class notes",url:"https://cdn.example.com/notes.pdf",type:"pdf"}];$("#batchName").value="Studio Demo Batch";$("#batchId").value="DEMO-001";update();view("batch")};
$("#import").onclick=()=>$("#file").click();$("#file").onchange=async e=>{try{const d=JSON.parse(await e.target.files[0].text()),a=Array.isArray(d)?d:(d.items||[]);items=a.map((x,i)=>{const u=x.source_url||x.original_url||x.url||x.link||x.download_link||"";return{name:x.name||x.title||"Resource "+(i+1),url:u,type:x.type||typ(u),subject:x.subject||"",topic:x.topic||"",faculty:x.faculty||x.teacher||x.instructor||"",sequence:x.sequence||x.order||i+1,source_provider:x.source_provider||"",source_batch_id:x.source_batch_id||"",source_item_id:x.source_item_id||"",source_parent_id:x.source_parent_id||"",source_page_start:Number(x.source_page_start||0),source_kind:x.source_kind||"",key:String(x.key||x.media_key||"")}}).filter(x=>x.url);if(d.batch){$("#batchName").value=d.batch.name||"Imported Batch";$("#batchId").value=d.batch.id||"";$("#description").value=d.batch.description||""}update();alert("Imported "+items.length+" items")}catch(err){alert("Invalid JSON: "+err.message)}e.target.value=""};
function browserPlayerUrl(raw){
 try{const u=new URL(String(raw||""));if(u.protocol==="https:"&&u.hostname==="vidyagram-recorded.b-cdn.net"&&/\\.m3u8(?:\\?|$)/i.test(String(raw)))return location.origin+"/watch?url="+encodeURIComponent(String(raw));}catch(e){}
 return String(raw||"");
}
function manifest(){
 const exported=items.map(x=>{const player= x.type==="video"?browserPlayerUrl(x.url):x.url;if(player!==x.url)return{...x,url:player,source_url:x.url,player_url:player};return{...x}});
 return{schemaVersion:1,batch:{name:$("#batchName").value,id:$("#batchId").value,description:$("#description").value},items:exported,total:exported.length,generatedAt:new Date().toISOString()}
}
function save(name,data,type){const blob=new Blob([data],{type}),u=URL.createObjectURL(blob),a=document.createElement("a");a.href=u;a.download=name;a.style.display="none";document.body.appendChild(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(u),60000)}
function safeFileName(value){return String(value||"batch").normalize("NFKD").replace(/[^a-zA-Z0-9._-]+/g,"-").replace(/^-+|-+$/g,"").slice(0,80)||"batch"}
function downloadJson(){const m=manifest();save(safeFileName(m.batch.name)+"-manifest.json",JSON.stringify(m,null,2),"application/json;charset=utf-8")}
function downloadTxt(){save(safeFileName($("#batchName").value)+"-links.txt",txtExport(),"text/plain;charset=utf-8")}
$("#batchJson").onclick=downloadJson;$("#batchTxt").onclick=downloadTxt;
$("#json").onclick=downloadJson;
function qualityOf(url){const m=String(url||"").match(/\/(240|360|480|720|1080)p\//i);return m?Number(m[1]):0}
function exportItems(){
 const mode=$("#txtQuality")?.value||"best", sorted=items.map((x,i)=>({...x,_order:Number(x.sequence)||i+1})).sort((a,b)=>a._order-b._order);
 if(mode==="all")return sorted;
 const chosen=new Map();
 for(const x of sorted){
  if(x.type!=="video"){const key=[x.type,x.subject||"",x.topic||"",x.name||"",x.url].join("|");if(!chosen.has(key))chosen.set(key,x);continue}
  const base=x.url.replace(/\/(?:240|360|480|720|1080)p\//i,"/{quality}p/").replace(/[?&]bitrate=[^&]*/ig,"").replace(/[?&]$/,"");
  const key=[x.subject||"",x.topic||"",x.name||"",base].join("|"), prev=chosen.get(key);
  if(!prev||qualityOf(x.url)>qualityOf(prev.url))chosen.set(key,x);
 }
 return [...chosen.values()].sort((a,b)=>a._order-b._order);
}
function txtExport(){
 const selected=exportItems(), out=["COURSE: "+($("#batchName").value.trim()||"Untitled Batch"),"BATCH ID: "+($("#batchId").value.trim()||"N/A")];
 const description=$("#description").value.trim();if(description)out.push("DESCRIPTION: "+description);
 out.push("TOTAL RESOURCES: "+selected.length,"=".repeat(64));
 let currentSubject="",currentFaculty="",currentTopic="",lesson=0;
 for(const x of selected){
  const subject=x.subject||"Uncategorised";
  if(subject!==currentSubject){currentSubject=subject;currentTopic="";out.push("","SUBJECT: "+subject,"-".repeat(64))}
  const faculty=x.faculty||x.teacher||x.instructor||"";
  if(faculty&&faculty!==currentFaculty){currentFaculty=faculty;out.push("FACULTY: "+faculty)}
  const topic=x.topic||"";
  if(topic&&topic!==currentTopic){currentTopic=topic;out.push("","TOPIC: "+topic)}
  if(x.type==="video"){lesson++;out.push(String(lesson)+". "+x.name+(qualityOf(x.url)?" ["+qualityOf(x.url)+"p]":""))}
  else out.push((x.type||"RESOURCE").toUpperCase()+": "+x.name);
  const playable=x.type==="video"?browserPlayerUrl(x.url):x.url;out.push(playable+(x.key?"*"+x.key:""));
 }
 return out.join("\n")+"\n";
}
$("#txt").onclick=downloadTxt;
async function loadProviders(){try{const r=await fetch("/api/providers");if(!r.ok)throw Error("API "+r.status);const d=await r.json();providers=d.providers||[];renderProviders();renderWebProviderOptions();webProviderFields();$("#apiStatus").textContent="Connected · "+providers.length+" institutes"}catch(e){$("#apiStatus").textContent="API offline · run the Studio server to manage institutes";$("#providerList").innerHTML='<div class="notice"><b>Server not connected</b><span>Start with: uvicorn studio_api:app --host 0.0.0.0 --port 8000</span></div>'}}
function renderProviders(){const badge=p=>p.status==="web_api_ready"?"WEB API READY":p.status==="existing_telegram"?"TELEGRAM HANDLER · WEB API NOT WIRED":"CONFIGURATION ONLY";
 $("#providerList").innerHTML=providers.length?providers.map(p=>'<article class="provider"><div class="providerTop"><b>'+esc(p.name)+'</b><span class="providerState">'+esc(badge(p))+'</span></div><p>'+esc(p.notes||p.adapter)+'</p><small>'+esc(p.adapter.toUpperCase())+' · '+esc(p.slug)+'</small><button class="removeProvider" data-remove="'+esc(p.slug)+'">Remove</button></article>').join(""):'<div class="empty">No institutes registered yet.</div>'}
$("#addProvider").onclick=()=>$("#providerForm").hidden=!$("#providerForm").hidden;
$("#cancelProvider").onclick=()=>$("#providerForm").hidden=true;
$("#providerForm").onsubmit=async e=>{e.preventDefault();const token=prompt("Studio admin token (STUDIO_ADMIN_TOKEN):");if(!token)return;
 const payload={name:$("#pName").value.trim(),slug:$("#pSlug").value.trim().toLowerCase().replace(/\s+/g,"-"),adapter:$("#pAdapter").value,base_url:$("#pBase").value.trim(),login_path:$("#pLogin").value.trim(),batches_path:$("#pBatches").value.trim(),contents_path:$("#pContents").value.trim(),auth_mode:$("#pAuth").value,resource_types:$$("[name=pType]:checked").map(x=>x.value),notes:$("#pNotes").value.trim()};
 try{const r=await fetch("/api/providers",{method:"POST",headers:{"Content-Type":"application/json","Authorization":"Bearer "+token},body:JSON.stringify(payload)}),d=await r.json();if(!r.ok)throw Error(d.detail||"Save failed");alert(d.message);$("#providerForm").reset();$("#providerForm").hidden=true;await loadProviders()}catch(err){alert("Institute save failed: "+err.message)}};
$("#providerList").onclick=async e=>{const b=e.target.closest("[data-remove]");if(!b)return;if(!confirm("Remove "+b.dataset.remove+" from registry?"))return;const token=prompt("Studio admin token (STUDIO_ADMIN_TOKEN):");if(!token)return;try{const r=await fetch("/api/providers/"+encodeURIComponent(b.dataset.remove),{method:"DELETE",headers:{"Authorization":"Bearer "+token}}),d=await r.json();if(!r.ok)throw Error(d.detail||"Delete failed");await loadProviders()}catch(err){alert(err.message)}};
$("#clearCipher").onclick=()=>{$("#cipherInput").value="";$("#cipherOutput").value="";$("#cipherStatus").textContent=""};
$("#decode").onclick=async()=>{try{const r=await fetch("/api/decode/mgconcept",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({payload:$("#cipherInput").value.trim()})}),d=await r.json();if(!r.ok)throw Error(d.detail||"Decode failed");$("#cipherOutput").value=d.decoded;$("#cipherStatus").textContent="Decoded successfully (server-side)"}catch(e){$("#cipherOutput").value="";$("#cipherStatus").textContent="Decode failed: "+e.message}};

let mgSessionId="";
async function mgRequest(path,body){
 const r=await fetch(path,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
 const d=await r.json();if(!r.ok)throw Error(d.detail||"Request failed");return d;
}
function mgStatus(message){$("#mgSessionStatus").textContent=message}
$("#mgLogin").onclick=async()=>{
 const email=$("#mgEmail").value.trim(),password=$("#mgPassword").value;
 if(!email||!password){mgStatus("Enter your account email/phone and password.");return}
 $("#mgLogin").disabled=true;mgStatus("Signing in securely…");
 try{
  const d=await mgRequest("/api/adapters/mgconcept/login",{email,password});
  mgSessionId=d.session_id;$("#mgPassword").value="";
  const b=await mgRequest("/api/adapters/mgconcept/batches",{session_id:mgSessionId});
  $("#mgBatch").innerHTML='<option value="">Select a batch…</option>'+b.batches.map(x=>'<option value="'+esc(x.id)+'">'+esc(x.name)+' · '+esc(x.id)+'</option>').join("");
  $("#mgBatch").disabled=false;$("#mgLogout").disabled=false;
  $("#mgExtract").disabled=false;mgStatus("Signed in. "+b.batches.length+" batch(es) loaded. Session expires after 30 minutes of inactivity.");
 }catch(e){if(mgSessionId){try{await mgRequest("/api/adapters/mgconcept/logout",{session_id:mgSessionId})}catch(ignore){}}mgSessionId="";$("#mgBatch").innerHTML='<option value="">Sign in first</option>';$("#mgBatch").disabled=true;$("#mgLogout").disabled=true;$("#mgExtract").disabled=true;mgStatus("Login failed: "+e.message)}
 finally{$("#mgLogin").disabled=false}
};
$("#mgExtract").onclick=async()=>{
 const batchId=$("#mgBatch").value;if(!mgSessionId||!batchId){$("#mgExtractStatus").textContent="Sign in and select a batch first.";return}
 $("#mgExtract").disabled=true;$("#mgExtractStatus").textContent="Reading subjects, topics and resource links…";
 try{
  const d=await mgRequest("/api/adapters/mgconcept/extract",{session_id:mgSessionId,batch_id:batchId});
  const got=(d.items||[]).map(x=>({name:x.name,url:x.url,type:x.type,subject:x.subject,topic:x.topic}));
  items=items.concat(got);$("#batchName").value=d.batch?.name||"MGConcept Batch";$("#batchId").value=batchId;
  update();view("batch");
  const warningList=Array.isArray(d.warnings)?d.warnings.map((w,i)=>(i+1)+". "+String(w)).join("\n"):"";
  $("#mgExtractStatus").style.whiteSpace="pre-wrap";
  $("#mgExtractStatus").textContent="Imported "+got.length+" links. "+(d.warnings?.length?d.warnings.length+" warning(s):\n"+warningList:"No extraction warnings.");
 }catch(e){$("#mgExtractStatus").textContent="Extraction failed: "+e.message}
 finally{$("#mgExtract").disabled=false}
};
$("#mgLogout").onclick=async()=>{
 if(mgSessionId){try{await mgRequest("/api/adapters/mgconcept/logout",{session_id:mgSessionId})}catch(e){}}
 mgSessionId="";$("#mgBatch").innerHTML='<option value="">Sign in first</option>';$("#mgBatch").disabled=true;
 $("#mgLogout").disabled=true;$("#mgExtract").disabled=true;mgStatus("Signed out. Server-side session cleared.");
};


/* Unified web provider adapter workbench */
let webSessionId="", appxValidTokens=[];
const webTokenOnly=new Set(["physics-wallah","khan-gs","classplus"]);
function webStatus(s){$("#webSessionStatus").textContent=s}
function renderWebProviderOptions(){
 const select=$("#webProvider"),known=new Set([...select.options].map(o=>o.value));
 providers.filter(p=>(p.status==="web_api_ready"||(p.status==="needs_live_verification"&&p.adapter==="appx"))&&(p.adapter==="appx"||p.adapter==="custom_rest"||p.adapter==="vidyagram"||p.adapter==="moodle"||p.adapter==="kgs"||p.adapter==="selectionway"||p.adapter==="videocrypt")&&!known.has(p.slug)).forEach(p=>{
  const opt=document.createElement("option");opt.value=p.slug;opt.textContent=p.name+" · "+(p.slug==="periodic-pathshala"?"Website API":p.adapter==="appx"?"AppX":p.adapter==="moodle"?"Moodle":p.adapter==="kgs"?"KGS":p.adapter==="selectionway"?"SelectionWay":p.adapter==="videocrypt"?"VideoCrypt":"Custom REST");select.appendChild(opt);
 });
}
function webProviderFields(){
 const slug=$("#webProvider").value, p=providers.find(x=>x.slug===slug), mode=p?.auth_mode||"login_token";
 const appx=(p?.adapter==="appx"&&slug!=="periodic-pathshala")||slug==="appx-universal"||slug==="parmar-academy"||slug==="yodha";
 const fixedApi=slug==="vidyagram";
 $("#webBaseWrap").hidden=!(appx||fixedApi||slug==="moodle"||slug==="graphy"||slug==="trainercentral"||slug==="utkarsh");
 $("#webBaseUrl").placeholder=fixedApi?"https://backend.vidyagramar.com":slug==="moodle"?"https://your-moodle-domain.com":slug==="graphy"?"https://your-graphy-portal.com":slug==="trainercentral"?"https://your-trainercentral-portal.com":slug==="utkarsh"?"https://e-utkarsh.com":"https://institute-api-origin.com";
 $("#webBaseUrl").readOnly=fixedApi;
 if(fixedApi) $("#webBaseUrl").value="https://backend.vidyagramar.com";
 $("#appxTokenFileWrap").hidden=!appx;
 if(!fixedApi&&(appx||slug==="moodle"||slug==="graphy"||slug==="trainercentral"||slug==="utkarsh")) $("#webBaseUrl").value=(p?.base_url||"").trim()||(slug==="yodha"?"https://yodhaappapi.classx.co.in":"");
 const tokenOnly=webTokenOnly.has(slug)||mode==="bearer"||mode==="header", noAuth=mode==="none";
 $("#webTokenWrap").hidden=!(tokenOnly||appx||slug==="selectionway"||slug==="videocrypt"||slug==="graphy"||slug==="trainercentral");
 $("#webUsernameWrap").hidden=slug==="classplus"||tokenOnly||noAuth;
 $("#webPasswordWrap").hidden=tokenOnly||noAuth;
 $("#webToken").placeholder=appx?"Optional AppX access token":slug==="selectionway"?"Optional existing SelectionWay JWT":slug==="videocrypt"?"Your VideoCrypt/Study LAB JWT":slug==="graphy"?"Optional cookie/JWT or MID|API key":slug==="trainercentral"?"Optional session cookie/JWT":"Existing bearer/access token";
 $("#webUsername").placeholder=slug==="vidyagram"?"Vidyagram registered mobile number or email":"Registered email or mobile";
}
async function webRequest(path,body){
 const r=await fetch(path,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
 const d=await r.json().catch(()=>({}));
 if(!r.ok)throw Error(d.detail||"Provider request failed ("+r.status+")");
 return d;
}
async function webGet(path){
 const r=await fetch(path,{method:"GET",headers:{"Accept":"application/json"}});
 const d=await r.json().catch(()=>({}));
 if(!r.ok)throw Error(d.detail||"Provider request failed ("+r.status+")");
 return d;
}
$("#webProvider").onchange=()=>{
 if(webSessionId){webStatus("Sign out before switching provider.");return}
 webProviderFields();
};
webProviderFields();
$("#webLogin").onclick=async()=>{
 const slug=$("#webProvider").value;let username=$("#webUsername").value.trim(),
       password=$("#webPassword").value;const token=$("#webToken").value.trim();
 if(slug==="vidyagram"&&!password&&username.includes("*")){const parts=username.split("*");username=parts.shift().trim();password=parts.join("*").trim();}
 const cfg=providers.find(x=>x.slug===slug), mode=cfg?.auth_mode||"login_token";
 const needsToken=webTokenOnly.has(slug)||mode==="bearer"||mode==="header";
 const needsCredentials=!needsToken&&mode!=="none";
 const appxLogin=(cfg?.adapter==="appx"&&slug!=="periodic-pathshala")||slug==="appx-universal"||slug==="parmar-academy"||slug==="yodha";
  const combinedIdPassword=appxLogin||slug==="vidyagram";
 if(needsCredentials&&slug!=="selectionway"&&slug!=="videocrypt"&&slug!=="graphy"&&slug!=="trainercentral"&&((!username&&!(combinedIdPassword&&token))||(!password&&!(combinedIdPassword&&(token||username.includes("*")))))){webStatus("Enter ID*Password or an AppX access token.");return}
 if(needsToken&&!token){webStatus("Paste the provider access token.");return}
 $("#webLogin").disabled=true;webStatus("Connecting securely…");
 try{
  const base_url=(cfg?.adapter==="appx"||slug==="appx-universal"||slug==="parmar-academy"||slug==="yodha"||slug==="vidyagram"||slug==="moodle"||slug==="graphy"||slug==="trainercentral"||slug==="utkarsh")?$("#webBaseUrl").value.trim():"";
  const user_id=$("#webUserId").value.trim();
  const d=await webRequest("/api/adapters/"+encodeURIComponent(slug)+"/login",{username,password,token,base_url,user_id});
  webSessionId=d.session_id;$("#webPassword").value="";$("#webToken").value="";
  webStatus("Login accepted. Loading your batches…");
  const b=await webRequest("/api/adapters/"+encodeURIComponent(slug)+"/batches",{session_id:webSessionId});
  $("#webBatch").innerHTML='<option value="">Select a batch…</option>'+(b.batches||[]).map(x=>'<option value="'+esc(x.id)+'">'+esc(x.name)+' · '+esc(x.id)+'</option>').join("");
  $("#webBatch").disabled=false;$("#webLogout").disabled=false;$("#webExtract").disabled=false;
  $("#webProvider").disabled=true;webStatus("Connected · "+(b.batches||[]).length+" batch(es) loaded. Session expires after 30 minutes idle.");
 }catch(e){if(webSessionId){try{await webRequest("/api/adapters/"+encodeURIComponent(slug)+"/logout",{session_id:webSessionId})}catch(ignore){}}
  webSessionId="";$("#webBatch").innerHTML='<option value="">Sign in first</option>';$("#webBatch").disabled=true;
  $("#webLogout").disabled=true;$("#webExtract").disabled=true;webStatus("Connection failed: "+e.message)}
 finally{$("#webLogin").disabled=false}
};
$("#webExtract").onclick=async()=>{
 const slug=$("#webProvider").value,batchId=$("#webBatch").value;
 if(!webSessionId||!batchId){$("#webExtractStatus").textContent="Sign in and select a batch first.";return}
 $("#webExtract").disabled=true;$("#webExtractStatus").textContent="Starting background extraction…";
 try{
  const started=await webRequest("/api/adapters/"+encodeURIComponent(slug)+"/extract/start",{session_id:webSessionId,batch_id:batchId});
  const jobId=started.job_id;
  let d=null;
  while(true){
   await new Promise(resolve=>setTimeout(resolve,2000));
   d=await webGet("/api/adapters/"+encodeURIComponent(slug)+"/extract/jobs/"+encodeURIComponent(jobId)+"?session_id="+encodeURIComponent(webSessionId));
   if(d.state==="completed")break;
   if(d.state==="failed")throw Error(d.error||"Provider extraction failed.");
   $("#webExtractStatus").textContent="Extraction "+(d.state||"running")+" · "+(d.stage||"working")+"… Keep this page open; you can wait while the server processes the batch.";
  }
  const rawItems=Array.isArray(d?.result?.items)?d.result.items:[];
  const rawWarnings=Array.isArray(d?.result?.warnings)?d.result.warnings:[];
  const got=rawItems.filter(x=>x&&typeof x==="object"&&!Array.isArray(x)).map(x=>({
   name:String(x.name||x.title||"Untitled resource"),url:String(x.url||""),type:String(x.type||"other"),
   subject:String(x.subject||""),topic:String(x.topic||""),faculty:String(x.faculty||x.teacher||x.instructor||""),sequence:Number(x.sequence||x.order||rawItems.indexOf(x)+1),
   source_provider:String(x.source_provider||""),source_batch_id:String(x.source_batch_id||""),
   source_item_id:String(x.source_item_id||""),source_parent_id:String(x.source_parent_id||""),
   source_page_start:Number(x.source_page_start||0),source_kind:String(x.source_kind||"")
  })).filter(x=>/^https?:\/\//i.test(x.url));
  if(!Array.isArray(items))items=[];
  items=items.concat(got);$("#batchName").value=d?.result?.batch?.name||"Imported Batch";$("#batchId").value=batchId;
  update();view("batch");
  const shapeNote=(!Array.isArray(d?.result?.items)?" Provider returned items as "+(d?.result?.items===null?"null":typeof d?.result?.items)+".":"");
  $("#webExtractStatus").textContent="Imported "+got.length+" links. "+(rawWarnings.length?rawWarnings.length+" warning(s): "+rawWarnings.slice(0,3).map(String).join(" · "):"No extraction warnings.")+shapeNote;
 }catch(e){$("#webExtractStatus").textContent="Extraction failed: "+(e&&e.message?e.message:String(e))}
 finally{$("#webExtract").disabled=false}
};
$("#webLogout").onclick=async()=>{
 const slug=$("#webProvider").value;
 if(webSessionId){try{await webRequest("/api/adapters/"+encodeURIComponent(slug)+"/logout",{session_id:webSessionId})}catch(e){}}
 webSessionId="";$("#webBatch").innerHTML='<option value="">Sign in first</option>';$("#webBatch").disabled=true;
 $("#webLogout").disabled=true;$("#webExtract").disabled=true;$("#webProvider").disabled=false;
 webStatus("Signed out. Temporary server session cleared.");
};


const appxTokenFile=$("#appxTokenFile");
if(appxTokenFile) appxTokenFile.onchange=async e=>{
 const file=e.target.files?.[0]; if(!file)return;
 const host=$("#webBaseUrl").value.trim(), provider=$("#webProvider").value;
 if(!host){webStatus("Enter the AppX institute API host first.");e.target.value="";return}
 let entries=[];
 try{
  const raw=await file.text();
  if(file.name.toLowerCase().endsWith(".json")){
   const data=JSON.parse(raw), source=Array.isArray(data)?data:(data.tokens||data.items||[]);
   entries=source.map(x=>typeof x==="string"?{token:x,user_id:""}:
    {token:x?.token||x?.auth||x?.access_token||"",user_id:String(x?.user_id||x?.userid||x?.userId||"")}).filter(x=>x.token);
  }else entries=raw.split(/\r?\n/).map(x=>x.trim()).filter(Boolean).map(token=>({token,user_id:""}));
 }catch(err){webStatus("Token file error: "+err.message);e.target.value="";return}
 entries=entries.slice(0,500);
 if(!entries.length){webStatus("No token entries found in this file.");e.target.value="";return}
 appxValidTokens=[];
 $("#appxTokenResults").hidden=true;
 const groups=[];
 for(let i=0;i<entries.length;i+=4)groups.push(entries.slice(i,i+4));
 let valid=0,failed=0,empty=0,checked=0;
 webStatus("Checking "+entries.length+" token(s) · max 4 parallel requests…");
 for(const group of groups){
  const results=await Promise.all(group.map(async candidate=>{
   let sid="";
   try{
    const login=await webRequest("/api/adapters/"+encodeURIComponent(provider)+"/login",{
     token:candidate.token,base_url:host,user_id:candidate.user_id||$("#webUserId").value.trim()
    });
    sid=login.session_id;
    const batchData=await webRequest("/api/adapters/"+encodeURIComponent(provider)+"/batches",{session_id:sid});
    return {ok:true,count:(batchData.batches||[]).length,token:candidate.token,user_id:candidate.user_id};
   }catch(err){return {ok:false,error:err.message}}
   finally{if(sid){try{await webRequest("/api/adapters/"+encodeURIComponent(provider)+"/logout",{session_id:sid})}catch(ignore){}}}
  }));
  for(const result of results){
   checked++;
   if(result.ok&&result.count){valid++;appxValidTokens.push(result)}
   else if(result.ok)empty++;else failed++;
  }
  webStatus("Checked "+checked+"/"+entries.length+" · valid "+valid+" · empty "+empty+" · failed "+failed);
 }
 const select=$("#appxValidTokens");
 select.innerHTML=appxValidTokens.length?appxValidTokens.map((x,i)=>
  '<option value="'+i+'">Token '+(i+1)+' · '+x.count+' batch(es) · …'+esc(x.token.slice(-5))+'</option>'
 ).join(""):'<option value="">No valid token</option>';
 $("#appxTokenResults").hidden=!appxValidTokens.length;
 webStatus("Multi-token check complete · "+valid+" valid with batches · "+empty+" valid but empty · "+failed+" failed. Select a valid token to use it; tokens are not saved.");
 e.target.value="";
};
$("#appxUseToken").onclick=()=>{
 const index=Number($("#appxValidTokens").value), selected=appxValidTokens[index];
 if(!selected){webStatus("Select a valid token first.");return}
 $("#webToken").value=selected.token;
 if(selected.user_id)$("#webUserId").value=selected.user_id;
 webStatus("Validated token selected. Press Sign in & Load Batches to start its session.");
};

const freeTestFile=$("#freeTestFile"), freeTestStatus=$("#freeTestStatus");
$("#freeTestImportBtn").onclick=async()=>{
 const file=freeTestFile?.files?.[0];
 if(!file){freeTestStatus.textContent="Select an HTML or TXT file first.";return}
 freeTestStatus.textContent="Reading "+file.name+"…";
 try{
  const raw=await file.text(), found=[];
  if(/\.html?$/i.test(file.name)){
   const doc=new DOMParser().parseFromString(raw,"text/html");
   doc.querySelectorAll("a[href]").forEach(a=>{
    const href=a.getAttribute("href")||"";
    if(/^https?:\/\//i.test(href)) found.push({name:(a.textContent||"").trim()||"Test resource",url:href});
   });
  }else{
   raw.split(/\r?\n/).forEach((line,index)=>{
    const text=line.trim();if(!text)return;
    const match=text.match(/^(.*?)\s*[:|]\s*(https?:\/\/\S+)$/i);
    const url=match?match[2]:(text.match(/https?:\/\/\S+/i)||[])[0];
    if(url)found.push({name:match?match[1].trim():(url.split("/").pop().split("?")[0]||"Test resource "+(index+1)),url});
   });
  }
  const unique=new Map();
  found.forEach(x=>{if(!unique.has(x.url))unique.set(x.url,{...x,type:typ(x.url),source:"free-test-series"})});
  const imported=[...unique.values()];
  items=items.concat(imported);
  $("#batchName").value=file.name.replace(/\.(html?|txt)$/i,"")||"Free Test Series";
  $("#description").value="Imported without login from "+file.name;
  update();
  freeTestStatus.textContent=imported.length+" unique direct link(s) imported · "+(found.length-imported.length)+" duplicate(s) skipped.";
  if(imported.length)view("batch");
 }catch(err){freeTestStatus.textContent="Import failed: "+err.message}
};

loadProviders();update();


// Telegram channel publishing controls
let tgJobId = "", tgPoll = null, tgChecked = false;
const tgHeaders = () => ({ "Content-Type": "application/json", "Authorization": "Bearer " + $("#tgAdminToken").value.trim() });
async function tgRequest(path, options = {}) {
 const r = await fetch(path, { ...options, headers: { ...tgHeaders(), ...(options.headers || {}) } });
 const d = await r.json().catch(() => ({}));
 if (!r.ok) throw Error(d.detail || "Telegram API request failed (" + r.status + ")");
 return d;
}
function tgSetConnected(ok, message) {
 tgChecked = ok; $("#tgConnection").textContent = ok ? "CHANNEL READY" : "NOT READY";
 $("#tgConnection").className = "pill " + (ok ? "success" : "warn");
 $("#tgCheckResult").textContent = message;
 $("#tgPublish").disabled = !ok || items.length === 0;
}
$("#tgChannel").oninput = () => tgSetConnected(false, "Channel changed. Check bot permissions again before publishing.");
$("#tgCheck").onclick = async () => {
 const channel = $("#tgChannel").value.trim(), token = $("#tgAdminToken").value.trim();
 if (!token || !channel) { tgSetConnected(false, "Enter the Studio admin token and target channel."); return; }
 $("#tgCheck").disabled = true; $("#tgCheckResult").textContent = "Checking bot identity and channel permissions…";
 try {
  const d = await tgRequest("/api/telegram/check", { method: "POST", body: JSON.stringify({ channel }) });
  const ok = !!d.can_post;
  tgSetConnected(ok, "Bot " + d.bot + " · Channel: " + d.channel + " · Permission: " + d.status + (ok ? " · Ready to publish." : " · Make the bot an admin with post permission."));
 } catch (e) { tgSetConnected(false, e.message); }
 finally { $("#tgCheck").disabled = false; }
};
function tgRenderJob(d) {
 const pct = d.total ? Math.round((d.processed / d.total) * 100) : 0;
 $("#tgProgressBar").style.width = pct + "%";
 $("#tgProgressText").textContent = d.state.toUpperCase() + " · " + d.processed + "/" + d.total + " processed · " + d.sent + " sent · " + d.failed + " failed";
 $("#tgPublishSummary").innerHTML = "<b>" + esc(d.channel) + "</b><br>Videos: " + d.video + " · PDFs: " + d.document + " · Link posts: " + d.link_posts + "<br>" + (d.errors || []).slice(0, 12).map(x => esc(x.name) + ": " + esc(x.error)).join("<br>");
 const active = ["queued", "running", "paused", "cancelling"].includes(d.state);
 $("#tgPause").disabled = !active || d.state === "paused"; $("#tgResume").disabled = !active || d.state !== "paused";
 $("#tgCancel").disabled = !active; $("#tgPublish").disabled = active || !tgChecked || items.length === 0;
 if (!active && tgPoll) { clearInterval(tgPoll); tgPoll = null; }
}
async function tgRefresh() {
 if (!tgJobId) return;
 try { tgRenderJob(await tgRequest("/api/telegram/jobs/" + encodeURIComponent(tgJobId))); }
 catch (e) { $("#tgProgressText").textContent = "Status check failed: " + e.message; if (tgPoll) clearInterval(tgPoll); tgPoll = null; }
}
$("#tgPublish").onclick = async () => {
 if (!tgChecked || !items.length) return;
 if (!confirm("Publish " + items.length + " resources to " + $("#tgChannel").value.trim() + "? This will send real channel posts.")) return;
 $("#tgPublish").disabled = true; $("#tgProgressText").textContent = "Creating publishing queue…";
 try {
  const d = await tgRequest("/api/telegram/publish", { method: "POST", body: JSON.stringify({ channel: $("#tgChannel").value.trim(), batch_name: $("#tgBatchCaption").value.trim() || $("#batchName").value.trim() || "Bookpdf Batch", items }) });
  tgJobId = d.job_id; tgRenderJob(d); if (tgPoll) clearInterval(tgPoll); tgPoll = setInterval(tgRefresh, 2000); tgRefresh();
 } catch (e) { $("#tgProgressText").textContent = "Could not start: " + e.message; $("#tgPublish").disabled = false; }
};
async function tgControl(action, body) {
 try { const d = await tgRequest("/api/telegram/jobs/" + encodeURIComponent(tgJobId) + "/" + action, { method: "POST", body: JSON.stringify(body || {}) }); tgRenderJob(d); }
 catch (e) { $("#tgProgressText").textContent = e.message; }
}
$("#tgPause").onclick = () => tgControl("pause", { paused: true });
$("#tgResume").onclick = () => tgControl("pause", { paused: false });
$("#tgCancel").onclick = () => { if (confirm("Cancel remaining items in this queue?")) tgControl("cancel"); };
