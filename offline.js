'use strict';
(() => {
  const script = document.currentScript;
  const main = document.querySelector('main');
  if (!main || !script) return;
  const area = document.createElement('div');
  area.id = 'offline-info';
  area.style.cssText = 'text-align:center;margin:12px auto 0;max-width:32rem;padding:0 12px;font-size:.85rem';
  const status = document.createElement('p');
  status.setAttribute('role', 'status');
  status.style.margin = '0';
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'plain';
  button.textContent = 'Update hunt when ready';
  button.hidden = true;
  area.append(status, button);
  main.append(area);
  if (!('serviceWorker' in navigator) || !window.isSecureContext) {
    status.textContent = 'Offline play is unavailable in this browser. Keep a connection while playing.';
    return;
  }
  const sw = navigator.serviceWorker;
  const workerURL = new URL('sw.js', script.src).href;
  let registration, requested = false, lastCheck = 0, statusTicket = 0, updateTimer;
  function controlled() { return sw.controller?.scriptURL === workerURL; }
  function waiting() { return registration?.waiting; }
  function displayUpdate() {
    ++statusTicket;
    button.hidden = false;
    button.disabled = requested;
    status.textContent = requested ? 'Preparing the new hunt…' : 'New hunt available. Update when you are ready.';
  }
  function verify() {
    if (waiting() && controlled()) { displayUpdate(); return; }
    button.hidden = true;
    const ticket = ++statusTicket;
    if (!controlled()) {
      status.textContent = 'Preparing offline play… Keep a connection until ready.';
      return;
    }
    const channel = new MessageChannel();
    const finish = ready => {
      clearTimeout(timer); channel.port1.close();
      if (ticket !== statusTicket) return;
      status.textContent = ready ? 'Ready for offline play.' : 'Offline files are incomplete. Reconnect and reopen the hunt.';
    };
    const timer = setTimeout(() => finish(false), 5000);
    channel.port1.onmessage = event => finish(event.data?.ready === true);
    try { sw.controller.postMessage({type: 'CHECK_OFFLINE'}, [channel.port2]); }
    catch { finish(false); }
  }
  function updateFailed() {
    if (!controlled()) {
      ++statusTicket;
      status.textContent = 'Offline setup could not finish. Reconnect and reopen the hunt.';
    } else verify();
  }
  function watch(worker) {
    if (!worker) return;
    worker.addEventListener('statechange', () => {
      if (worker.state === 'installed' || worker.state === 'activated') verify();
      if (worker.state === 'redundant') updateFailed();
    });
  }
  sw.addEventListener('controllerchange', () => {
    if (requested) { clearTimeout(updateTimer); location.reload(); }
    else verify();
  });
  sw.addEventListener('message', event => {
    if (event.data?.type !== 'UPDATE_BLOCKED') return;
    clearTimeout(updateTimer);
    requested = false;
    displayUpdate();
    status.textContent = 'Close other open hunt tabs, then tap Update hunt when ready.';
  });
  button.addEventListener('click', () => {
    const worker = waiting();
    if (!worker) { verify(); return; }
    requested = true;
    displayUpdate();
    updateTimer = setTimeout(() => { requested = false; verify(); }, 15000);
    try { worker.postMessage({type: 'ACTIVATE_UPDATE'}); }
    catch { clearTimeout(updateTimer); requested = false; verify(); }
  });
  async function checkForUpdate(force = false) {
    if (!registration || !navigator.onLine || (!force && Date.now() - lastCheck < 60000)) return;
    lastCheck = Date.now();
    try { await registration.update(); verify(); }
    catch { updateFailed(); }
  }
  status.textContent = 'Preparing offline play… Keep a connection until ready.';
  sw.register(workerURL, {scope: './', updateViaCache: 'none'}).then(reg => {
    registration = reg;
    lastCheck = Date.now();
    reg.addEventListener('updatefound', () => watch(reg.installing));
    watch(reg.installing);
    verify();
    window.addEventListener('online', () => checkForUpdate(true));
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden) checkForUpdate();
    });
  }).catch(updateFailed);
})();
