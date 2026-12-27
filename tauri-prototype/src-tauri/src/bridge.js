// Aria Tauri bridge — injected into every window before page scripts.
// The page itself (../../static/index.html) is unchanged: peek/size sync
// already runs over the sidecar's /api/overlay endpoints. This script
// only adds what Qt used to do natively: left-hold drag, the gold
// resize grip, right-click -> native menu, and Settings restart
// (quality-tier change needs fresh WebView2 browser args, which are
// fixed at creation: saver=SwiftShader, balanced/ultra=hardware).
(function () {
  var MODE = window.__ARIA_MODE__ || 'app';
  console.log('[build] ' + (window.__ARIA_BUILD__ || 'tauri') +
              ' shell=tauri-webview2 mode=' + MODE);
  function invoke(cmd, args) {
    try {
      if (window.__TAURI__ && window.__TAURI__.core) {
        return window.__TAURI__.core.invoke(cmd, args || {});
      }
    } catch (e) { /* shell not ready: page still works without drag */ }
    return Promise.resolve();
  }
  window.__ariaInvoke = invoke;
  // Settings (app mode) calls this after saving a quality-tier
  // change: shell relaunches the exe, kills the sidecar, exits;
  // successor waits for this process, then boots with new args.
  // Returns the invoke promise; resolves immediately (restart runs
  // on a shell worker thread), page should show "restarting…".
  window.__ariaRestart = function () { return invoke('restart_app'); };
  if (MODE !== 'overlay') return;

  function interactive(t) {
    return !!(t && t.closest &&
      t.closest('button,input,select,textarea,a,#chatPanel,#settingsPanel,#settings,#overlayBar,#ariaResizeGrip'));
  }

  // Left-hold drag with a 6px threshold so a plain tap still reaches
  // the page (click her = hop/wave; tap perched head = click-wake).
  var down = null, dragging = false;
  addEventListener('pointerdown', function (e) {
    if (e.button !== 0 || interactive(e.target)) return;
    down = [e.screenX, e.screenY]; dragging = false;
  }, true);
  addEventListener('pointermove', function (e) {
    if (!down || dragging || !(e.buttons & 1)) return;
    if (Math.hypot(e.screenX - down[0], e.screenY - down[1]) > 6) {
      dragging = true;
      window.__draggingHer = true;
      invoke('start_drag');
    }
  }, true);
  addEventListener('pointerup', function () {
    down = null;
    if (dragging) setTimeout(function () { window.__draggingHer = false; }, 350);
    dragging = false;
  }, true);

  // Right-click -> native overlay menu (right-drag is not used in the
  // Tauri shell; left-hold drag above replaces it).
  addEventListener('contextmenu', function (e) {
    e.preventDefault();
    invoke('show_context_menu');
  }, true);

  // Visible gold resize grip, bottom-right, hidden while perched or
  // transitioning (page owns those body classes).
  function addGrip() {
    if (!document.body || document.getElementById('ariaResizeGrip')) return;
    var grip = document.createElement('div');
    grip.id = 'ariaResizeGrip';
    grip.title = 'Drag to resize — right-click her for Size S/M/L';
    grip.style.cssText =
      'position:fixed;right:2px;bottom:2px;width:24px;height:24px;' +
      'z-index:9999;cursor:nwse-resize;opacity:.55;' +
      'background:repeating-linear-gradient(135deg,transparent 0 5px,' +
      'rgba(212,175,55,.9) 5px 7px,transparent 7px 12px);' +
      'clip-path:polygon(100% 0,100% 100%,0 100%);';
    grip.addEventListener('pointerenter', function () { grip.style.opacity = '1'; });
    grip.addEventListener('pointerleave', function () { grip.style.opacity = '.55'; });
    grip.addEventListener('pointerdown', function (e) {
      e.preventDefault(); e.stopPropagation();
      var sx = e.screenX, sy = e.screenY;
      var sw = window.innerWidth, sh = window.innerHeight;
      var raf = 0, last = null;
      function move(ev) {
        last = [sw + (ev.screenX - sx), sh + (ev.screenY - sy)];
        if (!raf) raf = requestAnimationFrame(function () {
          raf = 0;
          if (last) invoke('start_resize', { width: last[0], height: last[1] });
        });
      }
      function up() {
        removeEventListener('pointermove', move, true);
        removeEventListener('pointerup', up, true);
        if (raf) cancelAnimationFrame(raf);
        if (last) invoke('start_resize', { width: last[0], height: last[1] });
      }
      addEventListener('pointermove', move, true);
      addEventListener('pointerup', up, true);
    });
    var style = document.createElement('style');
    style.textContent =
      'body.peek #ariaResizeGrip,body.transitioning #ariaResizeGrip{display:none!important}';
    document.head.appendChild(style);
    document.body.appendChild(grip);
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', addGrip);
  } else { addGrip(); }
})();
