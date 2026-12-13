// Read-only visual references. Only contiguous samples can extend a track.
// Never persist the selected appearance or offer a control/dispatch operation.
"use strict";
(() => {
  const marker=window.MapleMapReference, anchor=window.MapleVisualAnchor;
  const el=k=>document.getElementById("hud-"+k);
  if(!marker || !anchor || !el("target")) return;
  const kinds=["map","target","pair"];
  const tone={map:"#ffc851",target:"#2ef6da",pair:"#eaa5ff"};
  const print=(id,value,problem=false)=>{
    el(id).textContent=value;
    el(id).classList.toggle("problem",problem);
  };
  const overlap=(a,b)=>!!a && !!b && a.x<b.x+b.width && b.x<a.x+a.width &&
    a.y<b.y+b.height && b.y<a.y+a.height;
  const pct=n=>Math.round(n*100)+"%";
  const desc={set:"手动选定",match:"外观相符",lost:"未知",blocked:"已停止",off:"未选"};
  const unit=kind=>kind==="video"?"录像秒数":kind==="window"?"共享经过秒数":"图片序号";
  let ref=null, target=null, rows=[], trail=[], seen=null, suspended=false;
  let pending=null, lossPosition=null;
  const firstLoss=()=>lossPosition;
  const pairing=()=>!!pending;
  const status=item=>!item?"off":item.lost?"lost":item.score==null?"set":"match";
  const active=()=>!!(ref?.profile || target?.profile);
  function render() {
    const wait=suspended?"等待新帧":"";
    const r=target?.rect;
    const state=pending?"待选第二框":!target?"未选目标":wait ||
      (target.lost?"未知 · 已停止":desc[status(target)]);
    const note=pending?"再框同一角色的另一处细节，两框不能重叠。":
      !target?"相似角色同屏时，可用双框同时核对两处细节。":wait || target.lost ||
      ((target.paired?"双框 · ":"")+"中心 ("+(r.x+r.width/2)+", "+(r.y+r.height/2)+")"+
        (target.score!=null?" · 相似度 "+pct(target.score):" · 原图像素")+
        (target.checkScore!=null?" · 复核 "+pct(target.checkScore):""));
    print("target-state",state,!!target?.lost);
    print("target-note",note,!!target?.lost);
    print("map-state",!ref?"未选参照":wait || (ref.lost?"未知 · 已停止":ref.score==null?"已选参照":"参照相符"),!!ref?.lost);
    print("map-note",!ref?"选择固定的地图标题或图标。":wait || ref.lost ||
      (ref.score!=null?"区域相似度 "+pct(ref.score):"已记录此处外观，后续画面将与它比较。"),!!ref?.lost);
    el("follow-reset").disabled=!pending && !target && !ref && !rows.length;
    el("follow-export").disabled=!rows.length;
    print("follow-count",rows.length?
      rows.length+" 个样本 · 外观相符 "+rows.filter(row=>row.track==="match").length+
      " · 目标未知或停止 "+rows.filter(row=>["lost","blocked"].includes(row.track)).length:
      "可单独观察目标或地图参照。只在本页保留。");
  }
  function reset() {
    pending=ref=target=seen=lossPosition=null;rows=[];trail=[];suspended=false;
    el("follow-events").replaceChildren();
    render();
  }
  function record(sample,reason="") {
    if(!target && !ref) return;
    const rect=target?.rect, check=target?.checkRect;
    const row={pos:sample?.pos??null,track:status(target),map:sample?status(ref):ref?"lost":"off",
      x:rect?rect.x+rect.width/2:null,y:rect?rect.y+rect.height/2:null,
      checkX:check?check.x+check.width/2:null,checkY:check?check.y+check.height/2:null,
      checkScore:target?.checkScore??null,
      score:target?.score??null,similarity:sample?ref?.score??null:null,reason};
    if(row.track==="lost" && ["lost","blocked"].includes(rows.at(-1)?.track))row.track="blocked";
    // Keep the first reviewable loss even after the rolling log evicts it.
    // A loading/ended event or a stall does not identify a presented video frame.
    if(lossPosition===null && reason && Number.isFinite(row.pos) &&
       (sample.kind!=="video" || sample.presented) && (row.track==="lost" || row.map==="lost"))
      lossPosition=row.pos;
    rows.push(row);
    if(rows.length>3600)rows.shift();
    if(rect && sample) {
      trail.push([row.x,row.y]);
      if(trail.length>14)trail.shift();
    }
    const item=document.createElement("div");
    const position=sample ? (unit(sample.kind)+" "+row.pos) : "跟随中断";
    item.textContent=[position, target?"目标"+desc[row.track]+(rect?" ("+row.x+", "+row.y+")":""):"",
      ref?"参照"+desc[row.map]:"",reason].filter(Boolean).join(" · ");
    if(reason)item.classList.add("problem");
    const log=el("follow-events");
    log.prepend(item);
    while(log.children.length>5) log.lastChild.remove();
    render();
  }
  function lose(reason) {
    if(!target?.profile) return;
    target={lost:reason,paired:target.paired};trail=[];
  }
  function interrupt(reason) {
    if(!target?.profile)return;
    lose(reason);
    target.interrupted=true;
    record(null,reason);
  }
  function select(k,pixels,rect,sample) {
    if(k!=="map" && ref?.lost)return "请先重新框选地图参照或清空跟随。";
    if(k==="map" ? overlap(rect,target?.rect) || overlap(rect,target?.checkRect) :
        overlap(rect,ref?.rect))return "地图参照和目标不能重叠。";
    if(k==="pair" && !pending) {
      const part=anchor.beginPair(pixels,rect);
      if(!part.ok)return part.reason;
      pending=part.rect;
      target=null;rows=[];trail=[];seen=lossPosition=null;
      el("follow-events").replaceChildren();
      render();
      return "";
    }
    if(k==="pair" && overlap(pending,rect))return "目标和复核框不能重叠。";
    const result=k==="pair"?anchor.learnPair(pixels,pending,rect):
      (k==="map"?marker:anchor).learn(pixels,rect);
    if(!result.ok) return result.reason;
    pending=null;
    const next={profile:result.profile,rect:result.profile.rect,score:null,
      paired:k==="pair",checkRect:result.profile.check,checkScore:null};
    if(k==="map") {
      ref=next;
      // A new map reference never reactivates a lost target.
      if(target?.lost)target=null;
    } else {
      target=next;
      // A frozen preview is only the source of the reference. The first
      // sample after explicit start is a new match, not an observed path.
      target.preview=sample.kind==="window";
    }
    lossPosition=null;rows=[];trail=[];seen=sample;suspended=false;
    el("follow-events").replaceChildren();
    record(sample);
    return "";
  }
  function update(pixels,sample) {
    suspended=false;
    pending=null;
    // Keep the original single-box end-of-segment behavior, particularly
    // the untimed terminal event after a stream interruption. Count observed
    // frames after paired visual loss without attempting to find it again.
    if(!active() && !(target?.paired && target.lost && !target.interrupted)){render();return;}
    let issue="";
    if(ref?.profile) {
      const match=marker.compare(pixels,ref.profile);
      if(match.ok) ref.score=match.score;
      else {
        issue="地图参照变化或不可读，请重新核对。";
        ref={lost:issue+match.reason};lose(issue);
      }
    }
    if(target?.profile) {
      const gap=seen?sample.pos-seen.pos:0;
      const firstLive=target.preview;
      if(firstLive) {target.preview=false;trail=[];}
      if(!seen || seen.kind!==sample.kind ||
         (sample.kind==="images" || sample.kind==="follow-demo" ? gap!==1 : gap<0 || (gap>1 && !firstLive))) {
        issue="画面不连续，请重新框选目标。";
      } else {
        const match=anchor.find(pixels,target.profile,target.rect);
        if(!match.ok) issue=match.reason;
        else if(overlap(match.rect,ref?.rect) || overlap(match.checkRect,ref?.rect))
          issue="目标进入地图参照区域，跟随已停止。";
        else {
          target.rect=match.rect;target.score=match.score;
          target.checkRect=match.checkRect;target.checkScore=match.checkScore;
        }
      }
      if(issue)lose(issue);
    }
    seen=sample;record(sample,issue);
  }
  function controls(ready,selected,waiting) {
    suspended=waiting;
    if(waiting || selected!=="pair")pending=null;
    for(const k of kinds) {
      el(k).disabled=!ready;
      el(k).setAttribute("aria-pressed",String(k===selected));
    }
    render();
  }
  function draw(ctx,scale,drag,selected) {
    if(suspended)return;
    ctx.save();
    if(trail.length>1) {
      ctx.strokeStyle=tone.target;ctx.lineWidth=1.5*scale;
      ctx.globalAlpha=0.65;
      ctx.beginPath();
      trail.forEach(([x,y],i)=>i?ctx.lineTo(x,y):ctx.moveTo(x,y));
      ctx.stroke();
      ctx.globalAlpha=1;
    }
    const boxes={map:ref?.rect,target:pending || target?.rect,pair:target?.checkRect};
    if(drag && kinds.includes(selected)){
      if(selected==="pair" && !pending){boxes.target=drag.rect;boxes.pair=null;}
      else boxes[selected]=drag.rect;
    }
    for(const k of kinds) {
      const r=boxes[k];
      if(!r)continue;
      ctx.strokeStyle=tone[k];ctx.lineWidth=1.6*scale;
      ctx.setLineDash(k==="map"?[5*scale,3*scale]:[]);
      ctx.strokeRect(r.x-scale,r.y-scale,r.width+2*scale,r.height+2*scale);
    }
    ctx.restore();
  }
  function csv(kind) {
    if(!rows.length)return "";
    const number=n=>Number.isFinite(n)?Number(n.toFixed(4)):"";
    const header=[unit(kind),"目标状态","中心X","中心Y","外观相似度","参照状态","参照相似度","中断说明"];
    if(target?.paired)header.push("复核中心X","复核中心Y","复核相似度");
    const lines=rows.map(r=>{
      const cells=[r.pos??"",desc[r.track],number(r.x),number(r.y),
        number(r.score),desc[r.map],number(r.similarity),r.reason];
      if(target?.paired)cells.push(number(r.checkX),number(r.checkY),number(r.checkScore));
      return cells;
    });
    return [header,...lines].map(line=>line.map(cell=>
        '"'+String(cell).replaceAll('"','""')+'"').join(",")).join("\r\n")+"\r\n";
  }
  window.MapleVisualFollow=Object.freeze({active,pairing,firstLoss,reset,select,update,interrupt,controls,draw,csv});
  reset();
})();
