// Local translation of a manually selected patch. A match says nothing about
// identity or ownership. Keep the original reference fixed, including on loss.
(() => {
  "use strict";

  const references = new WeakMap();
  const unknown = reason => ({ok:false, reason});
  const badFrame = "画面数据无效，无法定位。";
  const badRect = "请框选有清晰细节的区域，宽高各 8 至 192 像素，面积不超过 24,576 像素。";
  const badProfile = "选区或参考画面已改变，请重新框选。";
  const absent = "附近没有足够相似的图案，请在清晰画面重新框选。";
  const ambiguous = "附近有多个相似位置，无法确定，请重新框选更有辨识度的细节。";
  const texture = "选区缺少清晰细节，请框住有轮廓或文字的图案，避开大片背景。";
  const transparent = "选区包含透明区域，请重新选择。";
  const minScore = 0.83, minGap = 0.075;
  const {abs, max, min, floor} = Math;

  function validFrame(frame) {
    if (!frame) return false;
    const {width, height, data} = frame;
    return Number.isSafeInteger(width) && Number.isSafeInteger(height) &&
      width > 0 && height > 0 && width <= 16384 && height <= 16384 &&
      ArrayBuffer.isView(data) && data.BYTES_PER_ELEMENT === 1 &&
      ["[object Uint8ClampedArray]", "[object Uint8Array]"].includes(Object.prototype.toString.call(data)) &&
      data.length === 4 * width * height;
  }

  function validRect(frame, rect) {
    if (!rect) return false;
    const {x, y, width, height} = rect;
    return [x,y,width,height].every(Number.isSafeInteger) && x >= 0 && y >= 0 &&
      width >= 8 && height >= 8 && width <= 192 && height <= 192 && width * height <= 24576 &&
      x + width <= frame.width && y + height <= frame.height;
  }

  function opaque(frame, rect) {
    for (let y = rect.y; y < rect.y + rect.height; y++) {
      let i = (y * frame.width + rect.x) * 4 + 3;
      for (let x = 0; x < rect.width; x++, i += 4) if (frame.data[i] !== 255) return false;
    }
    return true;
  }

  // Preserve a bounded sample of signed edges in both directions. Differences
  // are measured across adjacent pixels inside the rectangle only.
  function edges(frame, rect, horizontal) {
    const data = frame.data, step = horizontal ? 4 : frame.width * 4;
    const origin = (rect.y * frame.width + rect.x) * 4, all = [];
    for (let y = 0; y < rect.height - (horizontal ? 0 : 1); y++) {
      for (let x = 0; x < rect.width - (horizontal ? 1 : 0); x++) {
        const offset = (y * frame.width + x) * 4;
        const i = origin + offset, j = i + step;
        let axis = 0;
        for (let c = 1; c < 3; c++) {
          if (abs(data[i+c]-data[j+c]) > abs(data[i+axis]-data[j+axis])) axis = c;
        }
        const delta = data[i+axis] - data[j+axis];
        if (abs(delta) >= 48) all.push({
          offset, axis, step, delta,
          a:[data[i],data[i+1],data[i+2]], b:[data[j],data[j+1],data[j+2]]
        });
      }
    }
    const count = min(all.length, 40);
    return Array.from({length:count}, (_, i) => all[floor((i+0.5)*all.length/count)]);
  }

  function distance(data, i, rgb) {
    return max(abs(data[i]-rgb[0]), abs(data[i+1]-rgb[1]), abs(data[i+2]-rgb[2]));
  }

  // A changing background may affect one endpoint. Require signed contrast
  // and agreement with at least one original color. Prune weak shifts early.
  function edgeScore(data, origin, list) {
    let loss = 0;
    for (let k = 0; k < list.length; k++) {
      const f = list[k], i = origin + f.offset, j = i + f.step;
      const ratio = (data[i+f.axis]-data[j+f.axis])/f.delta;
      if (ratio < 0.35 || ratio > 2.25 || data[i+3] !== 255 || data[j+3] !== 255) {
        loss++;
      } else {
        const a = distance(data,i,f.a), b = distance(data,j,f.b);
        loss += min(1, max(0,min(a,b)-10)/74 + min(0.23,max(0,max(a,b)-12)/260));
      }
      if (loss > 0.35 * list.length) return 0;
    }
    return 1-loss/list.length;
  }

  function context(frame, rect) {
    const samples = [];
    const origin = (rect.y * frame.width + rect.x) * 4;
    for (let v = 0; v < 8; v++) {
      for (let u = 0; u < 8; u++) {
        const x = floor((u+0.5)*rect.width/8), y = floor((v+0.5)*rect.height/8);
        const offset = 4*(y*frame.width+x), i = origin + offset;
        samples.push({offset, rgb:[frame.data[i],frame.data[i+1],frame.data[i+2]]});
      }
    }
    // An almost solid shape can contain just one small distinguishing feature.
    // A surviving detail alone must not outvote the loss of most of its body.
    const base = samples[0].rgb;
    const solid = samples.filter(p => distance(p.rgb,0,base) <= 25).length >= 58;
    return {samples, minimum:solid ? 58 : 30};
  }

  function similarity(data, origin, ref) {
    const h = edgeScore(data,origin,ref.horizontal);
    if (!h) return 0;
    const v = edgeScore(data,origin,ref.vertical);
    if (!v) return 0;
    let support = 0;
    for (const pixel of ref.context.samples) {
      const i = origin + pixel.offset;
      if (data[i+3] !== 255) return 0;
      if (distance(data,i,pixel.rgb) <= 45) support++;
    }
    if (support < ref.context.minimum) return 0;
    return 0.4*(h+v)+0.2*support/ref.context.samples.length;
  }

  // A second, non-overlapping detail must move by the *same* translation.
  // Do not match two independent maxima or let one strong patch hide a miss.
  function shifted(check, dx, dy) {
    return {...check, x:check.x+dx, y:check.y+dy};
  }

  function find(frame, profile, previousRect) {
    try {
      if (!validFrame(frame)) return unknown(badFrame);
      const ref = references.get(profile);
      if (!ref || frame.width !== ref.width || frame.height !== ref.height ||
          !validRect(frame, previousRect) || previousRect.width !== profile.rect.width ||
          previousRect.height !== profile.rect.height) return unknown(badProfile);
      const {x,y,width,height} = previousRect;
      const radius = max(36,min(80,max(width,height)));
      const endX = min(frame.width-width,x+radius), endY = min(frame.height-height,y+radius);
      const check = profile.check;
      if (check && !validRect(frame,shifted(check,x-profile.rect.x,y-profile.rect.y)))
        return unknown(badProfile);
      const dx = check ? check.x - profile.rect.x : 0;
      const dy = check ? check.y - profile.rect.y : 0;
      const offset = 4*(dy*frame.width+dx);
      let best = 0, runnerUp = 0, rect, score, checkScore;
      for (let top = max(0,y-radius); top <= endY; top++) {
        for (let left = max(0,x-radius); left <= endX; left++) {
          if (check && (left+dx < 0 || top+dy < 0 ||
              left+dx+check.width > frame.width || top+dy+check.height > frame.height)) continue;
          const origin = 4*(top*frame.width+left);
          const primary = similarity(frame.data,origin,ref.first);
          if (!primary) continue;
          const secondary = check ? similarity(frame.data,origin+offset,ref.second) : null;
          const joint = check ? min(primary,secondary) : primary;
          if (joint > best) {
            runnerUp = best;
            best = joint;
            score = primary;
            checkScore = secondary;
            rect = {x:left,y:top,width,height};
          } else if (joint > runnerUp) runnerUp = joint;
        }
      }
      if (best < minScore) return unknown(check ?
        "两处图案未能同时匹配，请检查遮挡或相对位置变化。" : absent);
      if (runnerUp >= minScore || best-runnerUp < minGap) return unknown(ambiguous);
      if (!opaque(frame,rect)) return unknown(transparent);
      if (!check) return {ok:true,rect,score};
      const checkRect = shifted(check,rect.x-profile.rect.x,rect.y-profile.rect.y);
      if (!opaque(frame,checkRect)) return unknown(transparent);
      return {ok:true,rect,score,checkRect,checkScore};
    } catch { return unknown(badFrame); }
  }

  function describe(frame, region) {
    if (!validFrame(frame)) return unknown(badFrame);
    if (!validRect(frame,region)) return unknown(badRect);
    const {x,y,width,height} = region;
    const rect = Object.freeze({x,y,width,height});
    if (!opaque(frame,rect)) return unknown(transparent);
    const horizontal = edges(frame,rect,true), vertical = edges(frame,rect,false);
    const minimum = max(4,Math.ceil(Math.sqrt(width*height)/5));
    if (min(horizontal.length,vertical.length) < minimum) return unknown(texture);
    return {ok:true,rect,features:{horizontal,vertical,context:context(frame,rect)}};
  }

  // Validate the first selection, even if it is ambiguous by itself. No
  // profile (or pixels) is returned until both regions are in the same frame.
  function beginPair(frame, rect) {
    try {
      const part = describe(frame,rect);
      return part.ok ? {ok:true,rect:part.rect} : part;
    } catch { return unknown(badFrame); }
  }

  function learn(frame, rect) {
    return prepare(frame,rect,false);
  }

  function learnPair(frame, rect, check) {
    return prepare(frame,rect,true,check);
  }

  function prepare(frame, rect, paired, check) {
    try {
      const first = describe(frame,rect);
      if (!first.ok) return first;
      const second = paired ? describe(frame,check) : null;
      if (paired) {
        if (!second.ok) return second;
        const a = first.rect, b = second.rect;
        const dx = abs(a.x+a.width/2-b.x-b.width/2);
        const dy = abs(a.y+a.height/2-b.y-b.height/2);
        if (dx < (a.width+b.width)/2 && dy < (a.height+b.height)/2)
          return unknown("目标和复核框不能重叠。");
        if (max(dx,dy) > 192) return unknown("两框相距太远，请选取同一目标的相邻细节。");
      }
      const profile = Object.freeze(paired ?
        {rect:first.rect,check:second.rect} : {rect:first.rect});
      references.set(profile,{
        width:frame.width,height:frame.height,first:first.features,second:second?.features
      });
      const match = find(frame,profile,profile.rect);
      if (!match.ok) return match;
      if (match.rect.x !== profile.rect.x || match.rect.y !== profile.rect.y) return unknown(ambiguous);
      return {ok:true,profile};
    } catch { return unknown(badFrame); }
  }

  const api = Object.freeze({learn,find,beginPair,learnPair});
  if (typeof window !== "undefined") window.MapleVisualAnchor = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})();
