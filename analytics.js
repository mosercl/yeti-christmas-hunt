/* Optional, anonymous, first-party game counts. No third-party scripts. */
(() => {
  'use strict';
  const config = window.HUNT_ANALYTICS_CONFIG || {};
  const prefix = 'moser-analytics-v1:';
  // Retain a previous explicit opt-out when upgrading an opt-in prototype.
  const preferenceKey = prefix + 'consent';
  const games = ['kids','kids-bonus','teen','adult','yeti-says'];
  let endpoint;
  try {
    const u = new URL(config.endpoint);
    if (u.protocol === 'https:' || (u.protocol === 'http:' && ['localhost','127.0.0.1'].includes(u.hostname))) endpoint = u.href;
  } catch {}
  const enabled = !!endpoint && /^\d{4}$/.test(config.season) && /^[a-z0-9-]{1,40}$/.test(config.edition);
  const day = () => { const p=Object.fromEntries(new Intl.DateTimeFormat('en-US',{timeZone:'America/Denver',year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(new Date()).map(x=>[x.type,x.value]));return p.year+'-'+p.month+'-'+p.day; };
  const allowed = () => {
    try { return enabled && navigator.globalPrivacyControl !== true && navigator.doNotTrack !== '1' && localStorage.getItem(preferenceKey) !== 'no'; }
    catch { return false; }
  };
  const pending = () => Object.keys(localStorage).filter(k => k.startsWith(prefix+'event:'));
  const clearPending = () => { for (const k of pending()) localStorage.removeItem(k); };
  let sending = false;
  async function flush() {
    if (sending || !allowed() || navigator.onLine === false) return;
    sending = true;
    try {
      for (const k of pending().sort()) {
        if (!allowed()) break;
        let event;
        try { event = JSON.parse(localStorage.getItem(k)); } catch {}
        if (!event || Date.now()-event.queued > 30*86400000) { localStorage.removeItem(k); continue; }
        const {queued,...payload} = event;
        const controller = new AbortController();
        const timer = setTimeout(()=>controller.abort(),10000);
        try {
          const r = await fetch(endpoint,{method:'POST',mode:'cors',credentials:'omit',cache:'no-store',referrerPolicy:'no-referrer',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload),signal:controller.signal});
          if (r.ok || r.status===400) localStorage.removeItem(k);
          else break;
        } catch { break; } finally { clearTimeout(timer); }
      }
    } catch {} finally { sending=false; }
  }
  function record(run, kind, extra={}) {
    if (!allowed() || !run || run.season!==config.season || run.edition!==config.edition) return;
    try {
      const k=prefix+'event:'+run.id+':'+kind;
      if (localStorage.getItem(k) || pending().length>=500) return;
      const {id,game,season,edition}=run;
      localStorage.setItem(k, JSON.stringify({id,game,season,edition,kind,day:day(),...extra,queued:Date.now()}));
      void flush();
    } catch {}
  }
  function start(game) {
    if (!allowed() || !games.includes(game)) return null;
    try {
      const run={id:crypto.randomUUID(),game,season:config.season,edition:config.edition,started:Date.now()};
      record(run,'start'); return run;
    } catch { return null; }
  }
  function finish(run, stars=null, maximum=null) {
    if (!run) return;
    const seconds=Math.min(86400,Math.max(0,Math.round((Date.now()-run.started)/60000)*60));
    record(run,'finish',{seconds,score:maximum>0?Math.round(stars/maximum*100):null});
  }
  function syncPreference() {
    const c=document.getElementById('analyticsOptOut');
    if (c) c.checked=!allowed();
    if (enabled && !allowed()) { try { clearPending(); } catch {} }
    else void flush();
  }
  function init() {
    const panel=document.getElementById('analyticsPrivacy'), checkbox=document.getElementById('analyticsOptOut');
    if (!panel || !checkbox) return;
    panel.hidden=!enabled;
    checkbox.disabled=navigator.globalPrivacyControl===true || navigator.doNotTrack==='1';
    checkbox.addEventListener('change',()=>{
      try { localStorage.setItem(preferenceKey,checkbox.checked?'no':'yes'); } catch {}
      syncPreference();
    });
    // A disabled endpoint must not wipe events queued in a prior release.
    if (enabled) syncPreference();
  }
  window.HuntAnalytics = Object.freeze({start,finish});
  window.addEventListener('online',flush);
  window.addEventListener('storage',e=>{if(e.key===preferenceKey)syncPreference();});
  document.addEventListener('visibilitychange',()=>{if(!document.hidden)void flush();});
  setInterval(flush,60000);
  init();
})();
