const GAME_ORIGIN = 'https://christmas.cruisinwithclint.com';
const games = ['kids','kids-bonus','teen','adult','yeti-says'];
const labels = {'kids':'Kids & family','kids-bonus':'Kids bonus','teen':'Teens','adult':'Adults','yeti-says':'Yeti Says'};
const headers = {'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','Referrer-Policy':'no-referrer'};
const corsFor = origin => ({'Access-Control-Allow-Origin':origin,'Access-Control-Allow-Methods':'POST, OPTIONS','Access-Control-Allow-Headers':'Content-Type','Vary':'Origin'});
const response = (message,status=200,extra={}) => new Response(message,{status,headers:{...headers,...extra}});
const validDate = s => typeof s==='string' && /^\d{4}-\d{2}-\d{2}$/.test(s) && !isNaN(Date.parse(s)) && new Date(s).toISOString().slice(0,10)===s;
export function validate(o) {
  if (!o || typeof o!=='object' || Array.isArray(o)) return false;
  if (!['start','finish'].includes(o.kind) || !games.includes(o.game) ||
      typeof o.id!=='string' || !/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(o.id) ||
      typeof o.season!=='string' || !/^\d{4}$/.test(o.season) ||
      typeof o.edition!=='string' || !/^[a-z0-9-]{1,40}$/.test(o.edition) || !validDate(o.day)) return false;
  const allowed=['id','kind','game','season','edition','day',...(o.kind==='finish'?['seconds','score']:[])];
  if (Object.keys(o).length!==allowed.length || Object.keys(o).some(k=>!allowed.includes(k))) return false;
  // Limit stale/future submissions; day is local Utah time.
  const age=Date.now()-Date.parse(o.day);
  if (age>32*86400000 || age< -2*86400000) return false;
  return o.kind==='start' || (Number.isInteger(o.seconds)&&o.seconds>=0&&o.seconds<=86400&&o.seconds%60===0&&
    (['teen','adult'].includes(o.game)?Number.isInteger(o.score)&&o.score>=0&&o.score<=100:o.score===null));
}
async function authorized(req,env) {
  if(typeof env.ADMIN_PASSWORD!=='string'||env.ADMIN_PASSWORD.length<24)return false;
  const a=req.headers.get('Authorization')||'';
  // Digest both strings then compare fixed-length bytes without early exit.
  const digest = async value=>new Uint8Array(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(value)));
  const [x,y]=await Promise.all([digest(a),digest('Basic '+btoa('admin:'+env.ADMIN_PASSWORD))]);
  let mismatch=0;for(let i=0;i<x.length;i++)mismatch|=x[i]^y[i];
  return mismatch===0;
}
const safe=s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const rate=(f,s)=>s?Math.round(100*f/s)+'%':'—';
const num=n=>Number(n||0).toLocaleString('en-US');
// Both reports share the same start-cohort aggregation. All filters are bound
// parameters on starts; a finish can arrive later or have a different day.
const REPORT_SELECT = `SELECT s.season,s.edition,s.game,s.day,COUNT(*) AS starts,
COUNT(f.id) AS finishes,AVG(f.seconds) AS avg_seconds,AVG(f.score) AS avg_score,
COUNT(f.seconds) AS elapsed_count,COALESCE(SUM(f.seconds),0) AS elapsed_seconds_sum,
COUNT(f.score) AS score_count,COALESCE(SUM(f.score),0) AS score_sum
FROM events s LEFT JOIN events f ON f.id=s.id AND f.kind='finish' AND f.season=s.season AND f.edition=s.edition AND f.game=s.game
WHERE s.kind='start'`;
const REPORT_GROUP = ' GROUP BY s.season,s.edition,s.game,s.day ORDER BY s.season DESC,s.edition,s.day DESC,s.game';
export const REPORT_SQL = REPORT_SELECT + REPORT_GROUP;
function exportFilters(url) {
  const filters={}, params=[];
  for(const [key,value] of url.searchParams) {
    if(!['season','game'].includes(key)||Object.hasOwn(filters,key))return null;
    if(value!=='' && (key==='season' ? !/^\d{4}$/.test(value) : !games.includes(value)))return null;
    filters[key]=value;
  }
  let sql=REPORT_SELECT;
  if(filters.season){sql+=' AND s.season=?';params.push(filters.season)}
  if(filters.game){sql+=' AND s.game=?';params.push(filters.game)}
  return {sql:sql+REPORT_GROUP,params,season:filters.season||'all',game:filters.game||'all'};
}
const CSV_COLUMNS=['season','edition','game','start_date','starts','finishes','elapsed_count','elapsed_seconds_sum','score_count','score_sum','avg_seconds','avg_score'];
// Spreadsheet formula protection, in addition to standard CSV quote escaping.
// Valid edition slugs can start with '-'; protect those too. Null averages stay blank.
const csvText=value=>{
  let s=String(value??'');
  if(/^[\s\u0000-\u001f]*[=+@-]|^[\t\r\n]/u.test(s))s="'"+s;
  return '"'+s.replaceAll('"','""')+'"';
};
export function reportCsv(rows) {
  return '\uFEFF'+CSV_COLUMNS.join(',')+'\r\n'+rows.map(r=>[
    csvText(r.season),csvText(r.edition),csvText(r.game),csvText(r.day),
    ...CSV_COLUMNS.slice(4).map(k=>Number.isFinite(r[k])?String(r[k]):'')
  ].join(',')+'\r\n').join('');
}
const privateReportHeaders={'X-Robots-Tag':'noindex, nofollow'};
const privateChallenge=()=>response('Private dashboard',401,{...privateReportHeaders,'WWW-Authenticate':'Basic realm="Moser analytics", charset="UTF-8"'});
export function dashboard(rows) {
  const groups=new Map(), daily=new Map();
  for(const r of rows){
    const key=[r.season,r.edition,r.game].join('|');
    const a=groups.get(key)||{season:r.season,edition:r.edition,game:r.game,starts:0,finishes:0,time:0,score:0};
    a.starts+=r.starts;a.finishes+=r.finishes;a.time+=(r.avg_seconds||0)*r.finishes;a.score+=(r.avg_score||0)*r.finishes;groups.set(key,a);
    const dk=r.season+' | '+r.day;const d=daily.get(dk)||{starts:0,finishes:0};d.starts+=r.starts;d.finishes+=r.finishes;daily.set(dk,d);
  }
  const seasons=[...new Set(rows.map(r=>r.season))];
  const totals=season=>[...groups.values()].filter(r=>r.season===season&&r.game!=='kids-bonus').reduce((a,r)=>({starts:a.starts+r.starts,finishes:a.finishes+r.finishes}),{starts:0,finishes:0});
  const current=totals(seasons[0]), max=Math.max(1,...[...daily.values()].map(d=>d.starts));
  const trs=[...groups.values()].map(r=>`<tr><td>${safe(r.season)} / ${safe(r.edition)}</td><td>${safe(labels[r.game])}</td><td>${num(r.starts)}</td><td>${num(r.finishes)}</td><td>${rate(r.finishes,r.starts)}</td><td>${r.finishes?Math.round(r.time/r.finishes/60)+' min':'—'}</td><td>${r.finishes&&['teen','adult'].includes(r.game)?Math.round(r.score/r.finishes)+'%':'—'}</td></tr>`).join('');
  return `<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Moser Christmas Lights | Private analytics</title>
<style>body{background:#f1f5f4;color:#16352e;font:16px system-ui;margin:0}main{max-width:1080px;margin:auto;padding:32px 20px}h1{margin:4px 0;font-size:clamp(26px,5vw,42px)}h2{font-size:21px;margin:32px 0 12px}.sub{color:#49655e}.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px}.card,section{background:white;border:1px solid #d9e5e1;border-radius:14px;padding:18px}.metric{font-size:32px;font-weight:800;display:block}.table{overflow:auto}table{width:100%;border-collapse:collapse;text-align:left;white-space:nowrap}th,td{padding:12px;border-bottom:1px solid #e3ebe8}th{font-size:13px;color:#49655e}.bar{height:9px;background:#187d61;border-radius:8px;display:block}small{color:#49655e}a{color:#12694f}.export-form{display:flex;flex-wrap:wrap;gap:12px;align-items:end}.export-form label{display:grid;gap:5px;font-weight:600;font-size:14px}.export-form select,.export-form button{font:inherit;border:1px solid #b7cbc5;border-radius:7px;padding:9px;background:white;color:#16352e}.export-form button{background:#12694f;color:white;border-color:#12694f;cursor:pointer;padding:10px 16px}</style>
<main><small>PRIVATE · OWNER REPORT</small><h1>Moser Christmas Lights</h1><p class="sub">Anonymous game attempts • ${safe(seasons[0]||'No season data yet')} • <a href="/dashboard">Refresh</a></p>
<div class="cards"><div class="card">Games started<span class="metric">${num(current.starts)}</span></div><div class="card">Games finished<span class="metric">${num(current.finishes)}</span></div><div class="card">Completion rate<span class="metric">${rate(current.finishes,current.starts)}</span></div></div>
<h2>Export anonymous results</h2><section><form class="export-form" method="get" action="/dashboard.csv">
<label>Season<select name="season"><option value="">All seasons</option>${seasons.map(s=>'<option value="'+safe(s)+'">'+safe(s)+'</option>').join('')}</select></label>
<label>Game<select name="game"><option value="">All games</option>${games.map(g=>'<option value="'+safe(g)+'">'+safe(labels[g])+'</option>').join('')}</select></label>
<button type="submit">Download CSV</button></form><p class="sub">One row per season, edition, game and Utah start date. Includes optional bonus attempts separately. Re-export the same filters to capture late offline submissions; replace old extracts rather than appending them. Counts reflect measured attempts only, not all visitors or the full 2026 season.</p></section>
<h2>Season comparisons</h2><section class="table"><table><thead><tr><th>Season</th><th>Starts</th><th>Finishes</th><th>Rate</th></tr></thead><tbody>${seasons.map(s=>{const t=totals(s);return '<tr><td>'+safe(s)+'</td><td>'+num(t.starts)+'</td><td>'+num(t.finishes)+'</td><td>'+rate(t.finishes,t.starts)+'</td></tr>'}).join('')||'<tr><td colspan="4">No games reported yet.</td></tr>'}</tbody></table></section>
<h2>By hunt and edition</h2><section class="table"><table><thead><tr><th>Season / edition</th><th>Game</th><th>Starts</th><th>Finishes</th><th>Rate</th><th>Avg elapsed</th><th>Avg score</th></tr></thead><tbody>${trs||'<tr><td colspan="7">No games reported yet.</td></tr>'}</tbody></table></section>
<h2>Daily activity (Utah date)</h2><section class="table"><table><thead><tr><th>Start date</th><th>Starts</th><th>Finishes</th><th>Starts relative to busiest day</th></tr></thead><tbody>${[...daily].map(([d,r])=>'<tr><td>'+safe(d)+'</td><td>'+num(r.starts)+'</td><td>'+num(r.finishes)+'</td><td><span class="bar" style="width:'+Math.round(r.starts/max*100)+'%"></span></td></tr>').join('')}</tbody></table></section>
<p class="sub">Totals exclude the optional kids bonus to avoid counting it as an additional primary game. Daily rows include bonus attempts. Finishes are attributed to the start date. Elapsed time is rounded to minutes and can include pauses. Counts are games, not people; games that block or disable statistics may not be measured.</p></main></html>`;
}
export default {async fetch(req,env){
  const path=new URL(req.url).pathname;
  if(path==='/events'){
    const origin=env.GAME_ORIGIN||GAME_ORIGIN;
    if(req.headers.get('Origin')!==origin)return response('Forbidden',403);
    const cors=corsFor(origin);
    if(req.method==='OPTIONS')return response(null,204,cors);
    if(req.method!=='POST')return response('Method not allowed',405,cors);
    try{
      if(!req.headers.get('Content-Type')?.startsWith('application/json'))return response('Invalid',400,cors);
      // Bound input even for chunked requests.
      const reader=req.body?.getReader();if(!reader)return response('Invalid',400,cors);
      let size=0,parts=[];while(true){const {done,value}=await reader.read();if(done)break;size+=value.length;if(size>1024){await reader.cancel();return response('Invalid',400,cors)}parts.push(value)}
      const body=new Uint8Array(size);let at=0;for(const p of parts){body.set(p,at);at+=p.length}
      let o;try{o=JSON.parse(new TextDecoder().decode(body))}catch{return response('Invalid',400,cors)}
      if(!validate(o))return response('Invalid',400,cors);
      await env.DB.prepare('INSERT OR IGNORE INTO events(id,kind,season,edition,game,day,seconds,score) VALUES(?,?,?,?,?,?,?,?)').bind(o.id,o.kind,o.season,o.edition,o.game,o.day,o.seconds??null,o.score??null).run();
      return response(null,204,cors);
    }catch{return response('Retry later',503,cors)}
  }
  if(path==='/dashboard.csv'){
    if(!await authorized(req,env))return privateChallenge();
    if(req.method!=='GET')return response('Method not allowed',405,{...privateReportHeaders,Allow:'GET'});
    const filter=exportFilters(new URL(req.url));
    if(!filter)return response('Invalid report filters',400,privateReportHeaders);
    try{
      let statement=env.DB.prepare(filter.sql);
      if(filter.params.length)statement=statement.bind(...filter.params);
      const {results}=await statement.all();
      const stamp=new Date().toISOString();
      const filename='moser-hunt-'+filter.season+'-'+filter.game+'-'+stamp.replace(/[:.]/g,'-')+'.csv';
      return response(reportCsv(results),200,{...privateReportHeaders,
        'Content-Type':'text/csv; charset=utf-8','Content-Disposition':'attachment; filename="'+filename+'"',
        'Content-Security-Policy':"default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        'X-Report-Generated-At':stamp});
    }catch{return response('Reports temporarily unavailable',503,privateReportHeaders)}
  }
  if(path==='/dashboard'||path==='/'){
    if(req.method!=='GET')return response('Method not allowed',405);
    if(!await authorized(req,env))return privateChallenge();
    try{const {results}=await env.DB.prepare(REPORT_SQL).all();return response(dashboard(results),200,{'Content-Type':'text/html; charset=utf-8','Content-Security-Policy':"default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",'X-Robots-Tag':'noindex, nofollow'});}
    catch{return response('Reports temporarily unavailable',503);}
  }
  return response('Not found',404);
}};
