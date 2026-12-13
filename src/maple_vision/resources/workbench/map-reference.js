// Fixed, user-chosen visual reference. Matching the patch proves neither the
// map's identity nor that anything outside the rectangle remained unchanged.
(() => {
  "use strict";

  const unknown = reason => ({ok:false, reason});
  const badFrame = "画面数据不完整，无法比较地图参照。";
  const badRect = "请框选固定的地图名称或轮廓，宽 8–640、高 8–384 像素，面积不超过 131072 像素。";
  const badTexture = "参照区域不够清晰。请包含完整文字或有明显边缘的图案，避开纯色和透明区域。";
  const changed = "参照区域有变化或被遮挡，无法确认与原画面相符。";
  const references = new WeakMap();
  const edge = 32;

  function validFrame(frame) {
    if (!frame) return false;
    const {width, height, data} = frame;
    return Number.isSafeInteger(width) && Number.isSafeInteger(height) &&
      width > 0 && height > 0 && width <= 16384 && height <= 16384 &&
      ArrayBuffer.isView(data) &&
      ["[object Uint8ClampedArray]", "[object Uint8Array]"].includes(Object.prototype.toString.call(data)) &&
      data.length === width * height * 4;
  }

  // Give luma more weight than chroma so small compression fringes at text
  // edges are tolerated. Also check RGB to distinguish equal-luma changes.
  function distance(a, i, b, j) {
    const r = a[i] - b[j], g = a[i+1] - b[j+1], blue = a[i+2] - b[j+2];
    return Math.max(Math.abs(77*r + 150*g + 29*blue) / 256,
      Math.abs(r) / 2, Math.abs(g) / 2, Math.abs(blue) / 2);
  }

  // Only a tightly bounded opaque crop is retained. Never cache a whole frame.
  function crop(frame, rect) {
    const {x, y, width, height} = rect;
    const rgb = new Uint8Array(3 * width * height);
    let alongX = 0, alongY = 0, i = 0;
    for (let row = 0; row < height; row++) {
      let j = 4 * ((y + row) * frame.width + x);
      for (let col = 0; col < width; col++, j += 4, i += 3) {
        if (frame.data[j+3] !== 255) return null;
        rgb[i] = frame.data[j];
        rgb[i+1] = frame.data[j+1];
        rgb[i+2] = frame.data[j+2];
        if (col && distance(rgb, i, rgb, i-3) >= edge) alongX++;
        if (row && distance(rgb, i, rgb, i-3*width) >= edge) alongY++;
      }
    }
    const required = Math.max(6, Math.ceil(width * height / 2048));
    return Math.min(alongX, alongY) >= required ? rgb : null;
  }

  function learn(frame, region) {
    try {
      if (!validFrame(frame)) return unknown(badFrame);
      const {x, y, width, height} = region || {};
      if (![x, y, width, height].every(Number.isSafeInteger) || x < 0 || y < 0 ||
          width < 8 || height < 8 || width > 640 || height > 384 || width * height > 131072 ||
          x + width > frame.width || y + height > frame.height) return unknown(badRect);
      const rect = Object.freeze({x, y, width, height});
      const reference = crop(frame, rect);
      if (!reference) return unknown(badTexture);
      // The reference belongs to this page only. An imported object or a
      // remembered position alone cannot stand in for a fresh visual sample.
      const profile = Object.freeze({rect, imageWidth:frame.width, imageHeight:frame.height});
      references.set(profile, reference);
      return {ok:true, profile};
    } catch {
      return unknown(badFrame);
    }
  }

  function compare(frame, profile) {
    try {
      if (!validFrame(frame)) return unknown(badFrame);
      const reference = references.get(profile);
      if (!reference) return unknown("缺少本次画面的参照，请重新框选。");
      if (frame.width !== profile.imageWidth || frame.height !== profile.imageHeight) {
        return unknown("画面尺寸发生变化，请重新框选地图参照。");
      }
      const current = crop(frame, profile.rect);
      if (!current) return unknown(changed);
      const {width, height} = profile.rect;
      const count = width * height;
      let total = 0, different = 0;
      // A new stroke in a suffix such as Ⅰ → Ⅱ can cover far less than 1%
      // of the patch. Veto clusters of three strong deltas in ANY 3×3 window,
      // including across tile boundaries. Keep only the last three rows.
      const hot = new Uint8Array(width * 3);
      const sums = new Uint8Array(width);
      for (let y = 0; y < height; y++) {
        let nearby = 0;
        for (let x = 0; x < width; x++) {
          const i = 3 * (y * width + x);
          const d = distance(current, i, reference, i);
          total += d;
          if (d >= 28) different++;
          const j = (y % 3) * width + x;
          sums[x] -= hot[j];
          hot[j] = d >= edge ? 1 : 0;
          sums[x] += hot[j];
          nearby += sums[x] - (x >= 3 ? sums[x-3] : 0);
          if (nearby >= 3) return unknown(changed);
        }
      }
      if (total > count * 12 || different > count * 0.02) return unknown(changed);
      // Mean pixel agreement, not a probability that a map was recognized.
      return {ok:true, score:1 - total / (255 * count)};
    } catch {
      return unknown(badFrame);
    }
  }

  const api = Object.freeze({learn, compare});
  if (typeof window !== "undefined") window.MapleMapReference = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})();
