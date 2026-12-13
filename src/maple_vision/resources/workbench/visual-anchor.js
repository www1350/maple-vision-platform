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
      let best = 0, runnerUp = 0, rect;
      for (let top = max(0,y-radius); top <= endY; top++) {
        for (let left = max(0,x-radius); left <= endX; left++) {
          const score = similarity(frame.data,4*(top*frame.width+left),ref);
          if (score > best) {
            runnerUp = best;
            best = score;
            rect = {x:left,y:top,width,height};
          } else if (score > runnerUp) runnerUp = score;
        }
      }
      if (best < minScore) return unknown(absent);
      if (runnerUp >= minScore || best-runnerUp < minGap) return unknown(ambiguous);
      if (!opaque(frame,rect)) return unknown(transparent);
      return {ok:true,rect,score:best};
    } catch { return unknown(badFrame); }
  }

  function learn(frame, rect) {
    try {
      if (!validFrame(frame)) return unknown(badFrame);
      if (!validRect(frame,rect)) return unknown(badRect);
      const {x,y,width,height} = rect;
      if (!opaque(frame,rect)) return unknown(transparent);
      const horizontal = edges(frame,rect,true), vertical = edges(frame,rect,false);
      const minimum = max(4,Math.ceil(Math.sqrt(width*height)/5));
      if (min(horizontal.length,vertical.length) < minimum) return unknown(texture);
      // Only sampled colors and relative offsets are retained. Neither a live
      // ImageData reference nor a movable/serializable template is exposed.
      const profile = Object.freeze({rect:Object.freeze({x,y,width,height})});
      references.set(profile,{
        width:frame.width,height:frame.height,horizontal,vertical,context:context(frame,rect)
      });
      const first = find(frame,profile,profile.rect);
      if (!first.ok) return first;
      if (first.rect.x !== x || first.rect.y !== y) return unknown(ambiguous);
      return {ok:true,profile};
    } catch { return unknown(badFrame); }
  }

  const api = Object.freeze({learn,find});
  if (typeof window !== "undefined") window.MapleVisualAnchor = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})();
