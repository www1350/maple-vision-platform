"use strict";

(() => {
  const control = name => document.getElementById("metronome-" + name);
  const interval = control("interval"), sound = control("sound"), remaining = control("remaining");
  const beats = control("beats"), pulse = control("pulse"), status = control("status");
  const start = control("start"), restart = control("restart"), stop = control("stop");
  let session = null, audio = null;

  function releaseAudio() {
    const previous = audio;
    audio = null;
    if (previous && previous.state !== "closed") previous.close().catch(() => {});
  }

  function audioUnavailable() {
    releaseAudio();
    status.textContent = "计时中，提示音不可用，可查看拍点。";
  }

  function setSound() {
    releaseAudio();
    if (!session) return;
    status.textContent = sound.checked ? "计时中" : "计时中，已静音";
    if (!sound.checked) return;
    try {
      const Audio = window.AudioContext || window.webkitAudioContext;
      const context = new Audio();
      audio = context;
      context.resume().catch(() => {
        if (audio === context) audioUnavailable();
      });
    } catch {
      audioUnavailable();
    }
  }

  function playBeat() {
    if (audio?.state !== "running") return;
    try {
      const oscillator = audio.createOscillator();
      const gain = audio.createGain();
      const now = audio.currentTime;
      oscillator.frequency.value = 880;
      gain.gain.setValueAtTime(0.001, now);
      gain.gain.exponentialRampToValueAtTime(0.14, now + 0.004);
      gain.gain.exponentialRampToValueAtTime(0.001, now + 0.055);
      oscillator.connect(gain);
      gain.connect(audio.destination);
      oscillator.onended = () => { oscillator.disconnect(); gain.disconnect(); };
      oscillator.start(now);
      oscillator.stop(now + 0.06);
    } catch {
      audioUnavailable();
    }
  }

  function update() {
    const now = performance.now();
    if (now >= session.deadline) {
      session.beats++;
      beats.textContent = String(session.beats);
      session.lastBeat = now;
      playBeat();
      // Preserve the ordinary cadence. After a stall, allow one cue and a full new interval.
      session.deadline = now - session.deadline > session.period / 2
        ? now + session.period : session.deadline + session.period;
    }
    const delay = session.deadline - now;
    remaining.textContent = (Math.ceil(delay / 10) / 100).toFixed(2);
    pulse.classList.toggle("on-beat", now - session.lastBeat < 120);
    session.timer = setTimeout(update, Math.min(50, Math.ceil(delay)));
  }

  function resetCountdown() {
    clearTimeout(session.timer);
    session.deadline = performance.now() + session.period;
    session.lastBeat = -Infinity;
    update();
  }

  function setControls(running) {
    start.disabled = interval.disabled = running;
    restart.disabled = stop.disabled = !running;
  }

  function stopMetronome() {
    if (!session) return;
    clearTimeout(session.timer);
    session = null;
    releaseAudio();
    pulse.classList.remove("on-beat");
    remaining.textContent = interval.valueAsNumber.toFixed(2);
    status.textContent = "已停止";
    setControls(false);
  }

  start.addEventListener("click", () => {
    if (session || location.hash !== "#player-tools") return;
    if (!interval.validity.valid) {
      status.textContent = "请输入 0.25 到 3600 之间的秒数，最多两位小数。";
      interval.reportValidity();
      return;
    }
    session = {period: Math.round(interval.valueAsNumber * 1000), beats: 0};
    beats.textContent = "0";
    setControls(true);
    setSound();
    resetCountdown();
    restart.focus();
  });
  restart.addEventListener("click", () => { if (session) resetCountdown(); });
  stop.addEventListener("click", () => { stopMetronome(); start.focus(); });
  sound.addEventListener("change", setSound);
  interval.addEventListener("input", () => {
    if (session) return;
    status.textContent = "已停止";
    remaining.textContent = interval.validity.valid ? interval.valueAsNumber.toFixed(2) : "—";
  });
  document.addEventListener("visibilitychange", () => {
    if (session && !document.hidden) {
      clearTimeout(session.timer);
      update();
    }
  });
  window.addEventListener("hashchange", () => {
    if (location.hash !== "#player-tools") stopMetronome();
  });
  window.addEventListener("pagehide", stopMetronome);
})();
