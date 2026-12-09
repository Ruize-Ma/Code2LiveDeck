(() => {
  // The 1280px authored viewport is displayed as a small card. Rendering its
  // WebGL surfaces at 640px retains detail without paying full-screen GPU cost
  // for every card. This script runs only in generated preview documents.
  try { Object.defineProperty(window, 'devicePixelRatio', { get: () => 0.5 }); } catch {}
  // Full decks focus themselves for keyboard navigation; inert previews must
  // never steal focus or move the page when an upcoming card finishes loading.
  window.focus = () => {};

  const nativeRAF = window.requestAnimationFrame.bind(window);
  const nativeCancelRAF = window.cancelAnimationFrame.bind(window);
  const nativeTimeout = window.setTimeout.bind(window);
  const nativeClearTimeout = window.clearTimeout.bind(window);
  const nativeInterval = window.setInterval.bind(window);
  const nativeClearInterval = window.clearInterval.bind(window);
  const root = document.documentElement;
  const callbacks = new Map();
  const intervals = new Map();
  const frameInterval = 1000 / 30;
  let nextFrameId = 1;
  let nextIntervalId = -1;
  let nativeFrame = null;
  let warmTimer = null;
  let flushing = false;
  let requestedActive = false;
  let paused = false;
  let loaded = false;
  let ready = false;
  let loadedAt = 0;
  let loadFrames = 0;
  let frameCount = 0;
  let lastFrameAt = -Infinity;
  let reportedFrameCount = -1;
  let reportedPaused = null;

  root.dataset.previewReady = 'false';
  root.dataset.previewPaused = 'false';
  root.dataset.previewFrameCount = '0';
  const style = document.createElement('style');
  style.textContent = `
    html[data-preview-paused="true"],
    html[data-preview-paused="true"] *,
    html[data-preview-paused="true"] *::before,
    html[data-preview-paused="true"] *::after {
      animation-play-state: paused !important;
    }
  `;
  (document.head || root).appendChild(style);

  function cancelPump() {
    if (nativeFrame !== null) nativeCancelRAF(nativeFrame);
    if (warmTimer !== null) nativeClearTimeout(warmTimer);
    nativeFrame = null;
    warmTimer = null;
  }

  function startInterval(record) {
    if (record.nativeId === null) {
      record.nativeId = nativeInterval(record.handler, record.delay, ...record.args);
    }
  }

  function reportState() {
    if (window.parent === window || (reportedFrameCount === frameCount && reportedPaused === paused)) return;
    reportedFrameCount = frameCount;
    reportedPaused = paused;
    window.parent.postMessage({ type: 'code-to-live:preview-state', paused, frameCount }, '*');
  }

  function syncPlayback() {
    // A preloaded card must initialize even if its first visibility message is
    // false. After the warm frames it defaults to paused until explicitly shown.
    const nextPaused = document.hidden || (ready && !requestedActive);
    if (paused !== nextPaused) {
      paused = nextPaused;
      root.dataset.previewPaused = String(paused);
      // Restart pacing, never the scene or its time source. Delivered timestamps
      // remain the browser's real timestamps (including time spent offscreen).
      lastFrameAt = -Infinity;
      if (paused) {
        cancelPump();
        for (const record of intervals.values()) {
          if (record.nativeId !== null) nativeClearInterval(record.nativeId);
          record.nativeId = null;
        }
      } else {
        for (const record of intervals.values()) startInterval(record);
      }
      reportState();
    }
    if (!paused) schedulePump();
  }

  function schedulePump() {
    if (paused || flushing || (!callbacks.size && !(loaded && !ready))) return;
    if (nativeFrame === null) nativeFrame = nativeRAF(pump);
    // Browsers may suspend RAF for an iframe outside the viewport. Only during
    // warm-up, a bounded timer can deliver the queued drawing work instead.
    // The winning branch cancels the other; ready previews never keep this timer.
    if (loaded && !ready && warmTimer === null) {
      warmTimer = nativeTimeout(() => pump(window.performance.now()), 80);
    }
  }

  function pump(timestamp) {
    cancelPump();
    if (paused) return;
    if (timestamp - lastFrameAt < frameInterval - 1) {
      schedulePump();
      return;
    }
    lastFrameAt = timestamp;
    flushing = true;
    // Snapshot keys so a callback's newly requested frame runs on the next tick.
    // Keep entries until their turn so cancelAnimationFrame also works mid-batch.
    for (const id of [...callbacks.keys()]) {
      const callback = callbacks.get(id);
      if (!callback) continue;
      callbacks.delete(id);
      try { callback.call(window, timestamp); }
      catch (error) { nativeTimeout(() => { throw error; }, 0); }
    }
    flushing = false;
    frameCount += 1;
    root.dataset.previewFrameCount = String(frameCount);
    if (loaded && !ready) {
      loadFrames += 1;
      // The small grace period also admits DOMContentLoaded boot callbacks that
      // the existing decks defer by 20–50 ms. No load event is synthesized.
      if (loadFrames >= 2 && timestamp - loadedAt >= 120) {
        ready = true;
        root.dataset.previewReady = 'true';
        syncPlayback();
        if (window.parent !== window) {
          window.parent.postMessage({ type: 'code-to-live:preview-ready' }, '*');
        }
        reportState();
      }
    }
    // The parent can inspect actual runtime activity without focusing/scrolling
    // this iframe. No polling timer is needed, and paused previews stay silent.
    if (ready && !paused && frameCount - reportedFrameCount >= 30) reportState();
    schedulePump();
  }

  window.requestAnimationFrame = callback => {
    if (typeof callback !== 'function') throw new TypeError('Animation frame callback must be a function');
    const id = nextFrameId++;
    callbacks.set(id, callback);
    schedulePump();
    return id;
  };
  window.cancelAnimationFrame = id => {
    callbacks.delete(Number(id));
    if (!callbacks.size && !(loaded && !ready)) cancelPump();
  };

  // Repeated simulation timers must sleep too (e.g. M06_zh emits photons every
  // 220 ms). Stable negative handles cannot collide with native timeout IDs.
  // One-shot setTimeout is untouched: it also initializes delayed scenes/images.
  window.setInterval = (handler, delay, ...args) => {
    const id = nextIntervalId--;
    const record = { handler, delay, args, nativeId: null };
    intervals.set(id, record);
    if (!paused) startInterval(record);
    return id;
  };
  function clearIntervalHandle(id, clearNative) {
    const key = Number(id);
    const record = intervals.get(key);
    if (record) {
      if (record.nativeId !== null) nativeClearInterval(record.nativeId);
      intervals.delete(key);
    } else clearNative(id);
  }
  window.clearInterval = id => clearIntervalHandle(id, nativeClearInterval);
  // Browsers share timer handle pools: clearTimeout may cancel an interval too.
  window.clearTimeout = id => clearIntervalHandle(id, nativeClearTimeout);

  window.addEventListener('message', event => {
    if (event.source !== window.parent || event.data?.type !== 'code-to-live:preview-visibility' ||
        typeof event.data.active !== 'boolean') return;
    requestedActive = event.data.active;
    syncPlayback();
  });
  document.addEventListener('visibilitychange', syncPlayback);

  // The native event runs every deck's original load initialization exactly once.
  // All handlers finish before the first queued RAF/timer pump can execute.
  function onLoad() {
    if (loaded) return;
    loaded = true;
    loadedAt = window.performance.now();
    syncPlayback();
  }
  if (document.readyState === 'complete') onLoad();
  else window.addEventListener('load', onLoad, { once: true });
  syncPlayback();
})();
