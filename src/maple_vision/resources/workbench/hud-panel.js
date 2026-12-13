// Standalone local measurements. This view has no network or task/dispatch interface.
"use strict";
(() => {
  const el = id => document.getElementById("hud-" + id);
  const meter = window.MapleHudMeter;
  const follow = window.MapleVisualFollow;
  function breakAnchor(reason) { follow?.interrupt(reason); }
  if (!el("display") || !meter || !follow) return;
  const active = () => location.hash === "#hud";
  const screen = el("display"), ctx = screen.getContext("2d");
  const raw = document.createElement("canvas"), buffer = raw.getContext("2d", {willReadFrequently:true});
  const channels = ["hp","mp"], labels = {hp:"生命",mp:"魔法"};
  const colors = {hp:"#eb5367",mp:"#3788e6"};
  const key = "maple.hud.rectangles.v1";
  const MAX_ROWS = 3600, MAX_PIXELS = 4096 * 2304;
  let current = null, profiles = {}, rows = [], selected = "hp", drag = null, pixels = null;
  let audio = null, previousLow = {}, zoom = false;
  const text = (id, value) => { el(id).textContent = value; };
  const visible = (id, value) => el(id).classList.toggle("hidden", !value);
  const message = (value, issue = false) => {
    text("message", value);
    el("message").classList.toggle("problem", issue);
  };
  const present = source => current === source && active();
  const live = s => s?.kind === "window";
  const count = s => s?.files?.length || (s?.kind === "demo" ? 4 : s?.kind==="follow-demo" ? 6 : 1);
  const example = s => ["demo","follow-demo"].includes(s?.kind);
  const sample = s => ({kind:s.kind,pos:s.frameTime??s.position,presented:s.frameTime!=null});
  const stopTracks = stream => stream?.getTracks().forEach(track => track.stop());
  const sizeOK = (w,h) => w >= 20 && h >= 3 && w <= 8192 && h <= 8192 && w*h <= MAX_PIXELS;
  const clock = t => Math.floor(t/60) + ":" + String(Math.floor(t%60)).padStart(2,"0") +
    "." + Math.floor(t*10)%10;
  function saved() {
    try {
      const obj = JSON.parse(localStorage.getItem(key));
      if (!obj || obj.version !== 1 || !Number.isSafeInteger(obj.w) || !Number.isSafeInteger(obj.h) ||
          !sizeOK(obj.w,obj.h) || !channels.some(k => obj[k])) return null;
      return obj;
    } catch { return null; }
  }
  function controls() {
    const s = current, ready = !!pixels && !s?.loading, player = s?.kind === "video";
    const playing = s?.playing, multiple = count(s)>1, has = !!(profiles.hp || profiles.mp);
    el("close").disabled = !s;
    el("beep").disabled = !s;
    el("zoom").disabled = !ready;
    text("zoom", zoom ? "适应宽度" : "放大选区");
    visible("pan",zoom);
    const panning = screen.classList.contains("panning");
    text("pan",panning ? "返回框选" : "拖动画面");
    el("pan").setAttribute("aria-pressed",String(panning));
    el("play").disabled = !ready || (!player && !multiple && !live(s)) || !!drag;
    text("play", live(s) ? (playing ? "暂停读数" : "开始读数") : (playing ? "暂停" : "播放"));
    text("prev",player ? "退 1 秒" : "上一张");
    text("next",player ? "进 1 秒" : "下一张");
    for (const name of ["prev","next","seek"]) {
      visible(name,!live(s));
      el(name).disabled = !ready || (!player && !multiple);
    }
    const position = player ? (s.video?.currentTime ?? 0) : s?.index || 0;
    const end = player ? (s.video?.duration ?? NaN) : count(s)-1;
    if (!player || Number.isFinite(end)) {
      el("seek").max = String(end || 1);
      el("seek").step = player ? "0.1" : "1";
      el("seek").value = String(position);
      el("prev").disabled ||= position<=0;
      el("next").disabled ||= position>=end;
    }
    text("position", !s ? "未载入" : s.loading ? "载入中" : live(s) ? "只读共享" :
      player ? clock(position)+" / "+clock(end) : (position+1)+" / "+count(s));
    text("mode", !s ? "等待画面" : s.loading ? "载入中" : s.stale ? "未收到新帧" : playing ? "正在读取" :
      live(s) ? "共享中 · 定格预览" : example(s) ? "示例" : "当前帧");
    if(follow.pairing() && (s?.stale || s?.loading))message("画面正在更新，请在同一帧重新选择两个框。");
    follow.controls(ready && !s?.stale && !drag,selected,!!(s?.stale || s?.loading));
    for (const id of channels) {
      el(id).disabled = !ready || !!s?.stale;
      el(id).setAttribute("aria-pressed",String(id === selected));
    }
    const m = saved();
    text("memory",m ? "已记住 "+m.w+" × "+m.h+" 的血蓝位置" : "只记血蓝位置与分辨率");
    el("forget").disabled = !m;
    el("save").disabled = !ready || !has || example(s);
    el("apply").disabled = !ready || !m || s.stale || example(s) || m.w!==raw.width || m.h!==raw.height;
    el("reset").disabled = !ready || !has || !!s?.stale;
    el("jump-loss").disabled = !ready || live(s) || follow.firstLoss()===null;
    el("minimum").disabled = !ready || live(s) || !rows.some(r=>Number.isFinite(r.hp));
  }
  function draw() {
    if (!pixels) return;
    ctx.clearRect(0,0,screen.width,screen.height);
    ctx.drawImage(raw,0,0);
    const scale = Math.max(1,raw.width / Math.max(1,screen.clientWidth));
    follow.draw(ctx,scale,drag,selected);
    for (const id of channels) {
      const r = drag && selected===id ? drag.rect : profiles[id]?.rect;
      if (!r) continue;
      ctx.strokeStyle = colors[id]; ctx.lineWidth = 1.5 * scale;
      ctx.strokeRect(r.x-scale,r.y-scale,r.width+2*scale,r.height+2*scale);
    }
  }
  function graph() {
    const plot = el("plot"), pen = plot.getContext("2d"), w = plot.width;
    const last = rows.slice(-120);
    pen.clearRect(0,0,w,plot.height);
    pen.lineWidth = 1; pen.strokeStyle = "#e2eae5";
    pen.fillStyle = "#647d73"; pen.font = "15px sans-serif";
    for (const tick of [0,50,100]) {
      const y=121-tick;
      pen.fillText(tick+"%",12,y+5);
      pen.beginPath(); pen.moveTo(64,y); pen.lineTo(w-15,y); pen.stroke();
    }
    for (const id of channels) {
      pen.lineWidth=2.5;
      pen.strokeStyle=pen.fillStyle=colors[id];
      let prev=null;
      last.forEach((row,i)=>{
        if (row[id]===null) {prev=null;return;}
        const x=65+i*(w-85)/Math.max(1,last.length-1),y=121-row[id];
        if (prev) { pen.beginPath(); pen.moveTo(...prev); pen.lineTo(x,y); pen.stroke(); }
        pen.beginPath(); pen.arc(x,y,3,0,Math.PI*2); pen.fill();
        prev=[x,y];
      });
    }
    const stats = channels.filter(k=>profiles[k]).map(k=>{
      const a=rows.map(r=>r[k]).filter(Number.isFinite);
      return k.toUpperCase()+" 最低 "+(a.length? Math.min(...a)+"%":"未知");
    });
    text("stats",rows.length ? [rows.length+" 个样本",...stats].join(" · ") : "暂无读数");
    el("export").disabled=!rows.length;
  }
  function silence() {
    if (audio && audio.state !== "closed") audio.close().catch(()=>{});
    audio=null; el("beep").checked=false;
  }
  function playBeep() {
    if (!audio || audio.state !== "running") return;
    const tone=audio.createOscillator(), volume=audio.createGain(), t=audio.currentTime;
    tone.frequency.value=640; volume.gain.setValueAtTime(0.075,t);
    volume.gain.exponentialRampToValueAtTime(0.001,t+0.24);
    tone.connect(volume).connect(audio.destination);
    tone.start(t); tone.stop(t+0.25);
  }
  function assess(record = false, missing = "") {
    const s=current;
    if (s?.stale && !missing) missing="未收到新帧，请检查画面是否还在更新。";
    const entry={position:s?.position??0,hp:null,mp:null};
    const low=[];
    let sound=false;
    for (const id of channels) {
      const p=profiles[id], result=missing ? {reason:missing} : p && pixels && meter.measure(pixels,p);
      const valid = !!p && !!result?.ok;
      const limit = el("limit-"+id);
      if (valid) entry[id]=result.percent;
      text(id+"-value",valid ? result.percent+"%" : p ? "未知" : "—");
      el(id+"-fill").value=valid? result.percent:0;
      text(id+"-note",!p ? "点此选择，再框住色槽" : !valid ? result?.reason||"等待清晰画面" :
        "已选 "+p.rect.width+" × "+p.rect.height+" 像素");
      if (valid && limit.validity.valid && result.percent<=limit.valueAsNumber) {
        low.push(labels[id]+"偏低");
        if (!previousLow[id] && record) sound=true;
        previousLow[id]=true;
      } else if (valid) previousLow[id]=false;
    }
    if (sound) playBeep();
    const unknown = channels.some(k=>profiles[k] && entry[k]===null);
    if (unknown) low.push("有未知读数，未按零值处理");
    const audioNote=!audio?"未开启声音，低值将在此显示。":
      audio.state==="running"?"提示音已开启，进入低值时提醒一次。":"提示音正在启动，暂时仅显示文字。";
    text("notice",low.join(" · ") || audioNote);
    el("notice").classList.toggle("problem",low.length>0);
    if (record && (profiles.hp || profiles.mp)) {
      if (rows.at(-1)?.position===entry.position) rows.pop();
      rows.push(entry);
      if (rows.length>MAX_ROWS) rows.shift();
    }
    graph();
  }
  function halt(s=current) {
    if (!s) return;
    if(s.playing && live(s) && current===s) {
      breakAnchor("窗口预览已定格，请在当前画面重新框选目标。");
      draw();
    }
    s.playSession=null;
    clearTimeout(s.timer); clearInterval(s.watch);
    if (s.callback!=null) s.video?.cancelVideoFrameCallback?.(s.callback);
    s.callback=null; s.playing=false;
    if (s.kind==="video") s.video.pause();
    controls();
  }
  function clear(messageText="本次画面与读数已清空。",error=false) {
    const s=current;
    follow.reset();
    current=null; drag=null; pixels=null; profiles={}; rows=[]; previousLow={}; selected="hp";
    if (s) {
      halt(s); clearTimeout(s.deadline); clearTimeout(s.loadTimer);
      stopTracks(s.stream);
      if(s.video) {
        s.video.pause(); s.video.srcObject=null; s.video.removeAttribute("src"); s.video.load();
      }
      if (s.url) URL.revokeObjectURL(s.url);
    }
    zoom=false; screen.classList.remove("zoomed","panning");
    raw.width=screen.width=1; raw.height=screen.height=1;
    visible("empty",true);visible("display",false);silence();
    text("size",""); text("source-name","也可粘贴截图或拖入文件");
    assess();controls();message(messageText,error);
  }
  function begin(kind,name) {
    clear("");
    current={kind,index:0,position:0,playing:false,loading:true};
    text("source-name",name); controls();
    return current;
  }
  function frame(s, image, w, h, position) {
    if (!present(s)) return;
    if (!sizeOK(w,h)) return clear("画面尺寸不支持，请使用不超过 4096 × 2304 像素总量的画面。",true);
    if (s.size && (s.size.w!==w || s.size.h!==h)) {
      clear("画面尺寸变化，已停止读取并清空选区。请重新选择同一分辨率的画面。",true); return;
    }
    if (!s.size) {
      s.size={w,h}; raw.width=screen.width=w; raw.height=screen.height=h;
      text("size",w+" × "+h);
    }
    buffer.clearRect(0,0,w,h); buffer.drawImage(image,0,0,w,h);
    pixels=buffer.getImageData(0,0,w,h);
    visible("empty",false);visible("display",true);
    s.loading=false; s.position=position; s.lastFrame=performance.now(); s.stale=false;
    clearTimeout(s.loadTimer);
    if(follow.pairing())message("画面已更新，请在同一帧重新选择两个框。");
    follow.update(pixels,sample(s));
    draw();assess(true);controls();
  }
  function pauseForSelection() {
    halt();drag=null;
    screen.classList.remove("panning");
    if(selected==="pair")return message(follow.pairing()?
      "再框一处会跟着角色移动的细节，如名字。两框不能重叠。":
      "先框目标，再框同一角色的另一处细节。第一框选好后会清空上一段跟随记录。");
    if(selected==="target")return message("在预览上框住独特的小图案，如姓名或稳定的角色细节。");
    if(selected==="map")return message("框住固定的地图标题或图标，包括有辨识度的轮廓。框外变化无法识别。");
    message("在预览画面中拖动，框住整条"+labels[selected]+"色槽的内部。");
  }
  function replaceProfiles(next) {
    profiles=next; previousLow={};rows=[];
    selected=profiles.hp && !profiles.mp ? "mp" : "hp";
    draw();assess(true);controls();
  }
  function calibrate(rect) {
    if(["target","pair","map"].includes(selected)){
      const issue=follow.select(selected,pixels,rect,sample(current));
      if(issue)return message(issue,true);
      if(follow.pairing())return message("第一框已选。请直接拖出第二框，选同一角色的另一处细节。");
      message(({target:"已选目标。",pair:"双框已选。",map:"已选地图参照。"})[selected]+
        (live(current)?"点「开始读数」观察后续画面。":"可播放或逐张查看，跳转会停止目标跟随。"));
      return;
    }
    const other = selected==="hp"?"mp":"hp";
    const b=profiles[other]?.rect;
    if (b && rect.x < b.x+b.width && b.x < rect.x+rect.width &&
        rect.y < b.y+b.height && b.y < rect.y+rect.height) {
      return message("生命与魔法选区不能重叠，请重新框选。",true);
    }
    const out=meter.calibrate(pixels,rect);
    if (!out.ok) return message(out.reason,true);
    const label=labels[selected];
    replaceProfiles({...profiles,[selected]:out.profile});
    const prompt=!profiles[other] ? "请继续框选"+labels[other]+"条，或直接观察已选区域。" :
      "两条选区都已就绪。";
    message(label+"条已选取。"+prompt+(live(current)?" 点击“开始读数”可跟随共享画面。":""));
  }
  function point(e) {
    const box=screen.getBoundingClientRect();
    const axis=(n,span,size)=>Math.max(0,Math.min(size,Math.round(n*size/span)));
    return {x:axis(e.clientX-box.left,box.width,raw.width),y:axis(e.clientY-box.top,box.height,raw.height)};
  }
  let pan=null;
  screen.addEventListener("pointerdown",e=>{
    if(screen.classList.contains("panning")) {
      if(e.isPrimary && e.button===0) {
        screen.setPointerCapture(e.pointerId);
        pan={id:e.pointerId,x:e.clientX+el("stage").scrollLeft,y:e.clientY+el("stage").scrollTop};
      }
      return;
    }
    if (!pixels || !e.isPrimary || e.button!==0 || current.loading || current.stale) return;
    pauseForSelection();
    screen.setPointerCapture(e.pointerId);
    drag={pointer:e.pointerId,from:point(e)}; controls();
  });
  function resize(e) {
    if(pan?.id===e.pointerId) {
      el("stage").scrollTo(pan.x-e.clientX,pan.y-e.clientY);
      return;
    }
    if (!drag || drag.pointer!==e.pointerId) return;
    const a=drag.from,b=point(e);
    drag.rect={x:Math.min(a.x,b.x),y:Math.min(a.y,b.y),width:Math.abs(a.x-b.x),height:Math.abs(a.y-b.y)};
    draw();
  }
  screen.addEventListener("pointermove",resize);
  screen.addEventListener("pointerup",e=>{
    if(!drag || drag.pointer!==e.pointerId) return;
    resize(e);
    const {rect}=drag;drag=null;
    calibrate(rect); draw();controls();
  });
  function cancelDrag(){pan=null;if(drag){drag=null;draw();controls();}}
  screen.addEventListener("lostpointercapture",cancelDrag);
  screen.addEventListener("pointercancel",cancelDrag);
  for (const k of ["target","pair","map",...channels]) {
    el(k).onclick=()=>{selected=k;pauseForSelection();controls();draw();};
    if(channels.includes(k))el("limit-"+k).onchange=()=>assess();
  }
  el("follow-reset").onclick=()=>{
    halt();cancelDrag();follow.reset();selected="target";draw();controls();
    message("已清空目标、参照和跟随记录，血蓝选区仍保留。");
  };
  el("zoom").onclick=()=>{
    screen.classList.remove("panning");
    zoom=!zoom;screen.classList.toggle("zoomed",zoom);draw();controls();
  };
  el("pan").onclick=()=>{
    cancelDrag();screen.classList.toggle("panning");controls();
    message(screen.classList.contains("panning") ?
      "拖动画面查看其他区域，点“返回框选”继续选择状态条。" : "可以在画面中框选状态条了。");
  };
  el("save").onclick=()=>{
    const rects={version:1,w:raw.width,h:raw.height};
    for (const k of channels) if(profiles[k]) rects[k]=profiles[k].rect;
    try {
      localStorage.setItem(key,JSON.stringify(rects));controls();
      message("已在此浏览器记住选区。下次打开同尺寸画面后，点“套用选区”重新取色。");
    } catch {message("浏览器不允许记住选区，本次仍可使用。",true);}
  };
  el("forget").onclick=()=>{
    try {localStorage.removeItem(key); controls();message("已忘记保存在此浏览器里的选区。");}
    catch {message("浏览器无法清除保存的选区。",true);}
  };
  el("apply").onclick=()=>{
    const m=saved(), next={};
    if(!m || m.w!==raw.width || m.h!==raw.height) return message("选区与当前尺寸不符。",true);
    halt();
    for(const k of channels) if(m[k]) {
      const result=meter.calibrate(pixels,m[k]);
      if(!result.ok) return message(labels[k]+"选区无法套用。"+result.reason,true);
      next[k]=result.profile;
    }
    replaceProfiles(next); message("已按当前画面重新取色，请核对框线是否与色槽对齐。");
  };
  el("reset").onclick=()=>{halt();replaceProfiles({});pauseForSelection();};
  const audioError="当前无法播放提示音，仍可使用页面提示。";
  el("beep").onchange=async()=>{
    if (!el("beep").checked) {silence();assess();return;}
    let device;
    try {
      device=new AudioContext(); audio=device; assess();
      await device.resume();
      if(audio===device){
        playBeep();assess();
        if(el("message").textContent===audioError)message("");
      }
    } catch {
      // A rejected resume from an earlier toggle or source is obsolete.
      if(device && audio!==device)return;
      silence();assess();message(audioError,true);
    }
  };

  function demo(s) {
    const card=document.createElement("canvas");
    card.width=640;card.height=320;
    const c=card.getContext("2d"), pair=[[100,100],[100,97],[24,77],[74,90]][s.index];
    c.fillStyle="#162b2a";c.fillRect(0,0,640,320);
    c.fillStyle="#bdd6cc";c.font="16px sans-serif";
    c.fillText("状态条示例   /   "+(s.index+1)+"  ·  4",52,57);
    channels.forEach((id,i)=>{
      const y=109+i*83;
      c.fillStyle="#ffffff";c.font="bold 21px sans-serif";c.fillText(id.toUpperCase(),52,y+21);
      c.fillStyle="#334448";c.fillRect(120,y,380,26);
      c.fillStyle=colors[id];c.fillRect(120,y,Math.round(380*pair[i]/100),26);
      c.fillStyle="#ffffff";c.fillText(pair[i]+"%",520,y+21);
    });
    c.fillStyle="#b9d5c9";c.font="15px sans-serif";
    c.fillText("本地演示画面    ·    可播放或逐张切换",52,279);
    frame(s,card,640,320,s.index+1);
    if (!s.initialized) {
      s.initialized=true;
      const next={};
      channels.forEach((id,i)=>{
        const item=meter.calibrate(pixels,{x:120,y:109+83*i,width:380,height:26});
        if(item.ok) next[id]=item.profile;
      });
      replaceProfiles(next);
    }
  }
  function scheduleSlide(s) {
    clearTimeout(s.timer);
    if(!s.playing) return;
    if(s.index===count(s)-1) {halt(s);return;}
    s.timer=setTimeout(()=>{ if(present(s) && s.playing) slide(s,s.index+1); },1250);
  }
  function followDemo(s) {
    const card=document.createElement("canvas");
    card.width=640;card.height=340;
    const c=card.getContext("2d"), i=s.index, x=188+23*i, y=180;
    const box=(color,a,b,w,h)=>{c.fillStyle=color;c.fillRect(a,b,w,h);};
    const caption=(value,a,b,size=17,color="#d2e4e0")=>{
      c.fillStyle=color;c.font="bold "+size+"px sans-serif";c.fillText(value,a,b);
    };
    box(i===5?"#402e4c":"#162b38",0,0,640,340);
    for(let n=1;n<46;n++)box("#5d7881",(n*73)%640,72+(n*29)%140,2,2);
    for(let n=0;n<8;n++){
      const left=84*n;
      for(let j=0;j<6;j++)box(i===5?"#554160":"#234551",left+6*j,224-j*13,80-12*j,13);
    }
    box("#253a3b",0,236,640,104);
    box("#74ac92",0,236,640,4);
    box("#0e2029",30,24,166,38);
    // Keep the reference change visible even without Chinese system fonts.
    if(i===5) {
      box("#ef9187",40,35,6,16);
      box("#ef9187",50,35,6,16);
    } else box("#eac36c",40,35,16,16);
    caption(i===5?"晚霞港 · 南":"松林站 · 北",68,50);
    caption("跟随示例    "+(i+1)+" / 6",470,48,17);
    // Same body, different badge. On frames 2 and 3 both bodies fall
    // inside the search radius around the preceding target position.
    const robot=(left,gold)=>{
      box("#26bcb0",left+4,y,32,4);
      box("#44e0c4",left,y+4,40,36);
      box("#042b36",left+4,y+8,32,16);
      box("#fff7be",left+10,y+12,5,7);
      box("#fff7be",left+23,y+12,7,7);
      box("#296f73",left+9,y+29,21,6);
      box("#ecd078",left+4,y+40,10,5);
      box("#ecd078",left+26,y+40,10,5);
      box("#102432",left+7,y-35,26,26);
      box(gold?"#ffcb54":"#cd8efa",left+10,y-32,20,20);
      box("#102432",left+14,y-24,12,4);
      if(gold)box("#102432",left+18,y-28,4,12);
    };
    robot(x-56,false);
    robot(x,true);
    if(i===3){
      box("#53696c",x-7,y-42,54,41);
      box("#778e8e",x-7,y-42,54,6);
      caption("遮挡",x+3,y-13,16);
    }
    caption(["双框选中金色标记和下方的目标","两个外观相同的目标同时移动","两处细节仍相符",
      "金色标记被挡住，停止跟随","图案再次出现，仍需手动重选","地图参照发生变化"][i],32,293,20);
    frame(s,card,640,340,i+1);
    if(!s.initialized){
      s.initialized=true;
      follow.reset();
      const problem=follow.select("map",pixels,{x:30,y:24,width:166,height:38},sample(s)) ||
        follow.select("pair",pixels,{x,y,width:40,height:45},sample(s)) ||
        follow.select("pair",pixels,{x:x+7,y:y-35,width:26,height:26},sample(s));
      selected="pair";draw();controls();
      message(problem || "点「播放」观察金色标记下的目标。第 4 张标记会被遮挡，第 6 张会切换地图参照。",!!problem);
    }
  }
  async function slide(s,index) {
    if(!present(s)) return;
    const ticket=++s.ticket;
    s.index=index;
    if(s.kind==="follow-demo") { followDemo(s); scheduleSlide(s); return; }
    if(s.kind==="demo") { demo(s); scheduleSlide(s); return; }
    const file=s.files[index];
    text("source-name",file.name);
    s.loading=true;controls();draw();
    let bmp;
    try {
      bmp=await createImageBitmap(file);
      if(!present(s) || ticket!==s.ticket) return;
      frame(s,bmp,bmp.width,bmp.height,index+1);
      if(present(s))scheduleSlide(s);
    } catch {
      if(present(s) && ticket===s.ticket) clear("图片解码失败。请选择可正常打开的 PNG、JPEG 或 WebP。",true);
    } finally { bmp?.close(); }
  }
  function takeVideo(s,mediaTime=null) {
    if(!present(s) || s.video.readyState<2 || s.video.seeking || drag) return;
    const v=s.video;
    if(live(s) && !permitted(s.stream)) return clear("共享已结束或来源发生变化。",true);
    if(!live(s) && (!Number.isFinite(v.duration) || v.duration<=0)) {
      clear("录像缺少有效时长，请选择可定位时间的 MP4 或 WebM。",true);
      return;
    }
    // A playback clock can lag the presented frame. Follow observations use
    // its presentation timestamp. Keep the existing HUD sampling clock.
    s.frameTime=!live(s) && Number.isFinite(mediaTime) && mediaTime>=0 ? mediaTime : null;
    const t=live(s)? (performance.now()-s.started)/1000 : v.currentTime;
    try {
      frame(s,v,v.videoWidth,v.videoHeight,Math.round(t*1000)/1000);
    } catch { clear("浏览器无法读取当前视频画面，已停止。",true); }
  }
  // A paused decoder may notify seeked before or after the new frame is
  // presented. Do not label a pre-seek canvas with the new playback time.
  function seekVideo(s,target,replay=false,exactTime=null) {
    const v=s.video, ticket=s.seekTicket={};
    let sought=false, presented=null;
    const waiting=()=>present(s) && s.seekTicket===ticket;
    s.loading=true; s.stale="waiting";
    breakAnchor("已跳转录像时间，请重新框选目标。");
    pixels=null;
    ctx.clearRect(0,0,screen.width,screen.height);
    buffer.clearRect(0,0,raw.width,raw.height);
    assess(false,"正在等待跳转后的新画面。"); controls();
    function finish() {
      if(!waiting() || !sought || presented===null || v.seeking || v.readyState<2) return;
      if(Math.abs(v.currentTime-target)>0.05) return;
      v.onseeked=null; s.seekTicket=null;
      takeVideo(s,presented);
      if(replay && present(s) && !s.loading) playVideo(s);
    }
    const issued=performance.now();
    function onFrame(_,metadata) {
      if(!waiting()) return;
      const stamp=metadata.mediaTime;
      // A frame covers a time interval. Allow the preceding frame at the
      // very end, but never use a callback for a distant playback position.
      const wrongFrame=exactTime!==null ? stamp!==exactTime : stamp<target-0.5 || stamp>target+0.05;
      if(!Number.isFinite(stamp) || wrongFrame || metadata.presentationTime+1<issued) {
        s.callback=v.requestVideoFrameCallback(onFrame);
        return;
      }
      s.callback=null; presented=stamp; finish();
    }
    v.onseeked=()=>{ sought=true; finish(); };
    s.loadTimer=setTimeout(()=>{
      if(waiting())clear("跳转后未收到对应画面，已停止读取。请重新打开录像或导入截图。",true);
    },5000);
    try {
      v.currentTime=target;
      s.callback=v.requestVideoFrameCallback(onFrame);
    } catch {clear("这段录像无法定位到指定时间，已停止读取。",true);}
  }
  function watchFrames(s,session) {
    const v=s.video;
    const running=()=>present(s) && s.playing && s.playSession===session;
    function next() {
      if(!running()) return;
      s.callback=v.requestVideoFrameCallback((_,metadata)=>{
        if (!running()) return;
        s.callback=null;
        if (performance.now()-s.lastFrame>=220) takeVideo(s,metadata?.mediaTime);
        next();
      });
    }
    next();
    s.watch=setInterval(()=>{
      if(!running() || performance.now()-s.lastFrame<2000 || s.stale===true) return;
      s.stale=true;
      breakAnchor("画面中断，请重新框选目标。");
      s.position=live(s)? Math.round(performance.now()-s.started)/1000:v.currentTime;
      assess(true,"未收到新帧，请检查画面是否还在更新。");
      controls();draw();
    },500);
  }
  function media(s) {
    const v=s.video=document.createElement("video");
    v.playsInline=true;v.muted=true;v.preload="auto";
    if (typeof v.requestVideoFrameCallback!=="function") {
      clear("当前浏览器无法逐帧读取视频，请改用新版 Edge、Chrome 或打开静态截图。",true);
      return;
    }
    s.loadTimer=setTimeout(()=>{if(present(s))clear("等待第一帧超时，已停止读取。",true);},15000);
    v.onerror=()=>{if(present(s))clear("当前浏览器无法解码这段录像，请换用其他编码或导入截图。",true);};
    v.onloadeddata=()=>{
      if(!present(s) || s.size) return;
      takeVideo(s);
      if(present(s)) message(live(s)?"请核对定格预览并框选色槽。点击“开始读数”后才会连续分析，点“停止并清空”可结束共享。":
        "请暂停在状态条清晰时框选。点播放可查看估算随画面变化。");
    };
    v.onended=()=>{
      if(!present(s))return;
      if(live(s))clear("窗口共享已结束。");
      else if(s.playing && !s.seekTicket && v.ended) {
        halt(s);takeVideo(s);
        if(present(s))message("录像播放完毕，可拖动进度条或导出读数。");
      }
    };
    if(live(s)) {
      v.srcObject=s.stream;
      v.play().catch(()=>{if(present(s))clear("无法打开共享预览，已停止共享。",true);});
    } else v.src=s.url;
  }
  function openFiles(list) {
    if (!active())return;
    const files=Array.from(list || []);
    if(!files.length) return;
    const movie=files.length===1 && ["video/webm","video/mp4"].includes(files[0].type);
    if(movie) {
      if(files[0].size>2*1024**3) return message("请选取不超过 2 GB 的录像。",true);
      const s=begin("video",files[0].name);
      s.url=URL.createObjectURL(files[0]);media(s);
      return;
    }
    if(files.length>120 || files.some(f=>!["image/jpeg","image/png","image/webp"].includes(f.type) || f.size>24*1024**2)) {
      message("请选择一段 MP4 或 WebM，或最多 120 张 PNG、JPEG、WebP，每张不超过 24 MB。",true);
      return;
    }
    const s=begin("images","正在打开截图…");
    s.ticket=0;
    s.files=files.sort((a,b)=>a.name.localeCompare(b.name,"zh-CN",{numeric:true}));
    message("点「框选目标」或「地图参照」再拖动选框。也可直接框选生命条，包含空白段。");
    slide(s,0);
  }
  function permitted(stream) {
    const track=stream?.getVideoTracks()[0];
    return track?.readyState==="live" && stream.getTracks().length===1 &&
      track.getSettings?.()?.displaySurface==="window";
  }
  el("share").onclick=async()=>{
    if(!active())return;
    if(!navigator.mediaDevices?.getDisplayMedia) {
      message("当前浏览器不提供窗口共享。可在电脑的本机工作台中使用新版 Edge 或 Chrome。",true);return;
    }
    const s=begin("window","等待选择窗口");
    message("请选择单个窗口。选择屏幕或浏览器标签页会立即结束共享。");
    try {
      const stream=await navigator.mediaDevices.getDisplayMedia({
        video:{displaySurface:"window",frameRate:{ideal:8,max:12}},audio:false,
        monitorTypeSurfaces:"exclude",selfBrowserSurface:"exclude",surfaceSwitching:"exclude"
      });
      if(!present(s)) {stopTracks(stream);return;}
      s.stream=stream;
      if(!permitted(stream)) return clear("需要选择单个窗口，已结束本次共享。",true);
      const track=stream.getVideoTracks()[0];
      track.onended=()=>{if(present(s))clear("窗口共享已结束。");};
      track.onmute=()=>{if(present(s))clear("共享画面中断，已停止。请重新选择窗口。",true);};
      s.started=performance.now();
      s.deadline=setTimeout(()=>{if(present(s))clear("已到 10 分钟上限，共享已停止。");},600000);
      text("source-name","窗口共享中 · 最长 10 分钟");
      media(s);
    } catch {
      if(present(s))clear("未获得窗口画面。可以重新选择窗口或使用本地截图。",true);
    }
  };
  el("file").onchange=e=>{openFiles(e.target.files);e.target.value="";};
  el("open").onclick=()=>el("file").click();
  el("demo").onclick=()=>{
    const s=begin("demo","示例 · 4 张本地生成的状态条");s.ticket=0;
    slide(s,0); message("示例已框好。点“播放”观察两条读数，第三张会触发生命低值提示。");
  };
  el("follow-demo").onclick=()=>{
    const s=begin("follow-demo","跟随示例 · 6 张本地生成的画面");s.ticket=0;
    slide(s,0);
  };
  el("close").onclick=()=>clear();
  el("play").onclick=()=>{
    const s=current;
    if(!s || !present(s) || s.loading)return;
    if (s.playing) {halt(s);message(live(s)?"已暂停分析。窗口仍在共享，点“停止并清空”可完全结束。":"已暂停。");return;}
    if(live(s) && !s.stale && !profiles.hp && !profiles.mp && !follow.active()) {pauseForSelection();return;}
    if(!s.video) {
      s.playing=true;controls();
      if(s.index===count(s)-1)slide(s,0); else slide(s,s.index+1);
      return;
    }
    if(s.video.ended && !live(s))seekVideo(s,0,true);
    else return playVideo(s);
  };
  async function playVideo(s) {
    const session=s.playSession={};
    s.playing=true;controls();
    s.lastFrame=performance.now();
    if(live(s)){
      s.stale="waiting";
      assess(false,"等待共享窗口的新画面。");
      controls();draw();
      message("正在本地读取。停止共享或切换工作台页面会清空本次记录，需保留读数请先导出。");
    }
    // Delay registration until play resolves. Queued success, rejection and
    // callbacks from any earlier pause/resume cycle cannot affect this one.
    const running=()=>present(s) && s.playing && s.playSession===session;
    s.timer=setTimeout(()=>{
      if(running()){halt(s);message("等待播放超时，请检查画面后重试。",true);}
    },5000);
    try {await s.video.play();}
    catch {
      if(running()){halt(s);message("无法播放当前视频。",true);}
      return;
    }
    if(!running())return;
    clearTimeout(s.timer);
    s.lastFrame=performance.now();
    watchFrames(s,session);
  }
  function seek(value) {
    const s=current;
    if(!s || s.loading || live(s))return;
    halt(s);cancelDrag();
    if(s.kind==="video") {
      const t=Math.max(0,Math.min(s.video.duration,value));
      if(t===s.video.currentTime)return;
      seekVideo(s,t);
    } else slide(s,Math.min(count(s)-1,Math.max(0,Math.round(value))));
  }
  el("prev").onclick=()=>seek(Number(el("seek").value)-1);
  el("next").onclick=()=>seek(Number(el("seek").value)+1);
  el("seek").onpointerdown=()=>{if(current?.playing)halt();};
  el("seek").onchange=e=>seek(e.target.valueAsNumber);
  el("jump-loss").onclick=()=>{
    const s=current, pos=follow.firstLoss();
    if(!s || live(s) || s.loading || pos===null)return;
    const movie=s.kind==="video";
    if(movie) {
      halt(s);cancelDrag();
      // Seek just inside the frame, then insist on its original mediaTime.
      if(s.frameTime!==pos)seekVideo(s,Math.min(s.video.duration,pos+0.001),false,pos);
    } else seek(pos-1);
    if(present(s))message("本段首次可定位的中断 · "+(movie?pos+" 秒":"第 "+pos+" 张")+
      "。请核对画面，继续跟随需重新框选。");
  };
  el("minimum").onclick=()=>{
    const s=current;
    if(!s || live(s) || s.loading)return;
    const low=rows.reduce((best,r)=>Number.isFinite(r.hp) && (!best || r.hp<best.hp)?r:best,null);
    if(!low)return;
    const movie=s.kind==="video";
    seek(movie?low.position:low.position-1);
    message("已选最低生命估算 "+low.hp+"% · "+(movie?clock(low.position):"第 "+low.position+" 张")+"。只统计已查看的样本。");
  };
  function download(prefix,csv) {
    if(!csv)return;
    const link=document.createElement("a");
    link.href=URL.createObjectURL(new Blob(["\uFEFF"+csv],{type:"text/csv;charset=utf-8"}));
    link.download="Maple-"+prefix+"-"+Date.now()+".csv";
    link.click();setTimeout(()=>URL.revokeObjectURL(link.href),1000);
  }
  el("follow-export").onclick=()=>{ if(current)download("Follow",follow.csv(current.kind)); };
  el("export").onclick=()=>{
    if(!rows.length || !current)return;
    const unit=live(current)?"共享经过秒数":current.video?"录像秒数":"图片序号";
    const cells=[unit+",HP百分比,MP百分比",...rows.map(row=>[row.position,row.hp,row.mp].join(","))];
    download("HUD",cells.join("\r\n")+"\r\n");
  };
  window.addEventListener("paste",e=>{
    if(active() && e.clipboardData?.files.length){e.preventDefault();openFiles(e.clipboardData.files);}
  });
  const panel=document.getElementById("view-hud");
  panel.addEventListener("dragover",e=>{e.preventDefault();el("stage").classList.add("hover");});
  panel.addEventListener("dragleave",()=>el("stage").classList.remove("hover"));
  panel.addEventListener("drop",e=>{
    e.preventDefault();el("stage").classList.remove("hover");openFiles(e.dataTransfer.files);
  });
  window.addEventListener("hashchange",()=>{if(!active())clear("选择图片、录像或一个窗口开始读数。");});
  window.addEventListener("pagehide",()=>clear("已停止读数，请重新选择画面。"));
  window.addEventListener("resize",draw);
  controls();graph();
})();
