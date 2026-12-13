// A manual, left-to-right bar measurement. The caller supplies one decoded
// frame. No tracking, action inference, smoothing or previous reading fallback.
(() => {
  "use strict";

  const unknown = reason => ({ok: false, reason});
  const badFrame = "画面数据不完整，无法读取状态条。";
  const badRect = "请框选整条状态条的内部，包含未填满的部分，避开图标和边框。";
  const badColor = "左侧没有稳定的填充色。请在状态条较满时重新框选。";
  const badProfile = "标定信息无效，请重新框选。";
  const ambiguous = "颜色分布不连续或有遮挡，无法确定填充长度。";
  const absent = "没有足够的连续填充色，无法判断状态条是否已空或移位。";

  function validFrame(frame) {
    if (!frame) return false;
    const {width, height, data} = frame;
    return Number.isSafeInteger(width) && Number.isSafeInteger(height) &&
      width > 0 && height > 0 && width <= 16384 && height <= 16384 &&
      ArrayBuffer.isView(data) && data.BYTES_PER_ELEMENT === 1 &&
      ["[object Uint8ClampedArray]", "[object Uint8Array]"].includes(Object.prototype.toString.call(data)) &&
      data.length === width * height * 4;
  }

  function validRect(frame, rect) {
    if (!rect) return false;
    const {x, y, width, height} = rect;
    return [x, y, width, height].every(Number.isSafeInteger) && x >= 0 && y >= 0 &&
      width >= 20 && height >= 3 && width >= 2 * height && width * height <= 1048576 &&
      x + width <= frame.width && y + height <= frame.height;
  }

  function validColor(rgb) {
    return Array.isArray(rgb) && rgb.length === 3 &&
      [rgb[0], rgb[1], rgb[2]].every(n => Number.isInteger(n) && n >= 0 && n <= 255);
  }

  // Reject near-neutral highlights and dark outlines before computing hue.
  function hue(r, g, b) {
    const high = Math.max(r, g, b), spread = high - Math.min(r, g, b);
    if (high < 68 || spread < Math.max(34, high * 0.25)) return -1;
    const sector = high === r ? (g - b) / spread :
      high === g ? 2 + (b - r) / spread : 4 + (r - g) / spread;
    return (360 + 60 * sector) % 360;
  }

  function near(a, b) {
    const diff = Math.abs(a - b);
    return a >= 0 && (diff <= 26 || diff >= 334);
  }

  // Pool neighbouring hue bins around the mode so reds on either side of
  // 0 degrees and shaded rows vote together. Retain only the median colour.
  function learn(frame, rect) {
    const w = Math.ceil(rect.width * 0.12), histogram = new Uint32Array(36);
    const samples = [];
    const stride = Math.ceil(w * rect.height / 4096);
    for (let j = 0; j < w * rect.height; j += stride) {
      const i = 4 * ((rect.y + Math.floor(j / w)) * frame.width + rect.x + j % w);
      const r = frame.data[i], g = frame.data[i + 1], b = frame.data[i + 2];
      const angle = hue(r, g, b);
      if (angle < 0 || frame.data[i + 3] < 240) continue;
      samples.push([r, g, b, angle]);
      const bin = Math.round(angle / 10);
      for (let d = -2; d <= 2; d++) histogram[(bin + d + 36) % 36] += 3 - Math.abs(d);
    }
    const mode = histogram.indexOf(Math.max(...histogram)) * 10;
    const cluster = samples.filter(pixel => near(pixel[3], mode));
    if (cluster.length < 0.55 * Math.ceil(w * rect.height / stride)) return null;
    return [0, 1, 2].map(k => cluster.map(p => p[k]).sort((a, b) => a - b)[Math.floor(cluster.length / 2)]);
  }

  function read(frame, profile) {
    const {rect, color} = profile;
    const {x, y, width, height} = rect;
    const target = hue(...color);
    if (target < 0) return unknown(badProfile);
    const peak = Math.max(...color);
    const low = peak * 0.54, minSpread = (peak - Math.min(...color)) * 0.42;
    const support = new Uint16Array(width);
    const foreign = new Uint16Array(width);
    let competing = 0;
    for (let row = y; row < y + height; row++) {
      let i = 4 * (row * frame.width + x);
      for (let j = 0; j < width; j++, i += 4) {
        const r = frame.data[i], g = frame.data[i + 1], b = frame.data[i + 2];
        if (frame.data[i + 3] < 240) return unknown("状态条含透明区域，请在清晰画面上重新框选。");
        const high = Math.max(r, g, b), spread = high - Math.min(r, g, b);
        if (high >= low && spread >= minSpread && near(hue(r, g, b), target)) {
          support[j]++;
        } else if (high > Math.max(110, peak * 0.56) && (spread > 60 || high > 218)) {
          foreign[j]++;
          if (spread > 60) competing++;
        }
      }
    }

    // Reject a selection straddling two different bars, even if one occupies
    // a majority of every column. Thin neutral highlights need no such veto.
    if (competing > width * height * 0.20) return unknown(ambiguous);

    // Fit one boundary by minimising errors against a solid prefix followed
    // by an empty suffix. A little label ink is allowed, a second bar isn't.
    const filled = j => support[j] * 2 >= height;
    let score = 0, best = 0, end = 0;
    for (let j = 0; j < width; j++) {
      score += filled(j) ? 1 : -1;
      if (score > best) {
        best = score;
        end = j + 1;
      }
    }
    if (end < Math.max(3, width * 0.01) || (!filled(0) && !filled(1))) return unknown(absent);
    const tolerance = Math.max(2, Math.min(8, Math.floor(width * 0.04)));
    let holes = 0, matched = 0, gap = 0, islands = 0, mixed = 0;
    for (let j = 0; j < width; j++) {
      if (j < end) {
        matched += support[j];
        gap = filled(j) ? 0 : gap + 1;
        if (gap) holes++;
        if (gap > tolerance) return unknown(ambiguous);
      } else {
        if (filled(j)) islands++;
        if (foreign[j] * 2 >= height) mixed++;
      }
    }
    if (matched < end * height * 0.57 || holes > end * 0.18 ||
        islands > 1 || mixed > Math.max(1, (width - end) * 0.15)) return unknown(ambiguous);
    return {ok: true, percent: Math.round(end * 100 / width)};
  }

  function calibrate(frame, rect) {
    try {
      if (!validFrame(frame)) return unknown(badFrame);
      if (!validRect(frame, rect)) return unknown(badRect);
      const {x, y, width, height} = rect;
      const color = learn(frame, rect);
      if (!color) return unknown(badColor);
      const profile = {version: 1, imageWidth: frame.width, imageHeight: frame.height,
        rect: {x, y, width, height}, color};
      const result = read(frame, profile);
      if (!result.ok) return result;
      if (result.percent < 15) return unknown(badColor);
      return {...result, profile};
    } catch {
      return unknown(badFrame);
    }
  }

  function measure(frame, profile) {
    try {
      if (!validFrame(frame)) return unknown(badFrame);
      if (profile?.version !== 1 || !validColor(profile.color)) return unknown(badProfile);
      if (profile.imageWidth !== frame.width || profile.imageHeight !== frame.height) {
        return unknown("画面尺寸与标定时不同，请重新框选状态条。");
      }
      if (!validRect(frame, profile.rect)) return unknown(badProfile);
      return read(frame, profile);
    } catch {
      return unknown(badProfile);
    }
  }

  const api = Object.freeze({calibrate, measure});
  if (typeof window !== "undefined") window.MapleHudMeter = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})();
