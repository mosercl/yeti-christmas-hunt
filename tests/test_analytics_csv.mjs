// Actual Worker + SQLite + loopback HTTP; synthetic records only.
import assert from 'node:assert/strict';
import {createServer} from 'node:http';
import {Readable} from 'node:stream';
import {createRequire} from 'node:module';
import {DatabaseSync} from 'node:sqlite';
import {readFileSync,writeFileSync,mkdirSync} from 'node:fs';
import worker,{REPORT_SQL,reportCsv} from '../tools/analytics-backend/worker.mjs';

const db=new DatabaseSync(':memory:');
db.exec(readFileSync(new URL('../tools/analytics-backend/schema.sql',import.meta.url),'utf8'));
const origin='http://localhost:8000', password='synthetic-test-password-32-characters';
const auth='Basic '+btoa('admin:'+password);
let queries=0;
const env={ADMIN_PASSWORD:password,GAME_ORIGIN:origin,DB:{prepare(sql){
  queries++;const st=db.prepare(sql);
  const bound=args=>({async all(){return {results:st.all(...args)}},async run(){return st.run(...args)}});
  return {...bound([]),bind(...args){return bound(args)}};
}}};
const server=createServer(async(req,res)=>{
  try {
    const r=await worker.fetch(new Request('http://localhost'+req.url,{method:req.method,headers:req.headers,...(['GET','HEAD'].includes(req.method)?{}:{body:Readable.toWeb(req),duplex:'half'})}),env);
    res.writeHead(r.status,Object.fromEntries(r.headers));res.end(Buffer.from(await r.arrayBuffer()));
  } catch {res.writeHead(500);res.end();}
});
await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
const base='http://127.0.0.1:'+server.address().port;
const GET=(query='',authorization=auth)=>fetch(base+'/dashboard.csv'+query,{headers:authorization?{Authorization:authorization}:{}});
const post=o=>fetch(base+'/events',{method:'POST',headers:{Origin:origin,'Content-Type':'application/json'},body:JSON.stringify(o)});
let passed=0;const ok=s=>{passed++;console.log('PASS: '+s)};
const snapshot=()=>JSON.stringify(db.prepare('SELECT * FROM events ORDER BY id,kind').all());
const insert=db.prepare('INSERT INTO events VALUES (?,?,?,?,?,?,?,?)');
const uuid=()=>crypto.randomUUID();
const sampleAttempt=(season,edition,game,day,seconds=null,score=null,finishDay=day)=>{
  const id=uuid();insert.run(id,'start',season,edition,game,day,null,null);
  if(seconds!==null)insert.run(id,'finish',season,edition,game,finishDay,seconds,score);
  return id;
};
// Real past/future sample dates inserted directly, avoiding current-date validation;
// late-delivery tests below go through /events with valid relative dates.
for(const [season,edition,day,game,sec,score,finishDay] of [
  ['2026','original','2026-12-19','kids',600,null],
  ['2026','original','2026-12-20','kids',600,null],
  ['2026','original','2026-12-20','kids',900,null],
  ['2026','original','2026-12-20','kids',null,null],
  ['2026','original','2026-12-21','kids',1200,null],
  ['2026','original','2026-12-20','kids-bonus',360,null],
  ['2026','original','2026-12-20','teen',600,0],
  ['2026','original','2026-12-20','teen',1200,100],
  ['2026','original','2026-12-20','teen',null,null],
  ['2026','original','2026-12-21','teen',1800,100,'2026-12-22'],
  ['2026','original','2026-12-21','adult',1500,80],
  ['2026','original','2026-12-21','adult',null,null],
  ['2026','original','2026-12-22','yeti-says',0,null],
  ['2027','frost','2027-12-19','kids',600,null],
  ['2027','frost','2027-12-20','kids',480,null],
  ['2027','frost','2027-12-20','kids',600,null],
  ['2027','frost','2027-12-21','kids',720,null],
  ['2027','frost','2027-12-21','kids',null,null],
  ['2027','frost','2027-12-20','kids-bonus',300,null],
  ['2027','frost','2027-12-20','teen',900,80],
  ['2027','frost','2027-12-20','teen',600,90],
  ['2027','frost','2027-12-21','teen',600,100],
  ['2027','frost','2027-12-21','teen',null,null],
  ['2027','frost','2027-12-21','adult',1200,90],
  ['2027','frost','2027-12-22','adult',1080,100],
  ['2027','frost','2027-12-22','yeti-says',180,null],
  ['2027','frost-v2','2027-12-22','teen',480,100],
  ['2027','frost-v2','2027-12-26','kids',600,null],
]) sampleAttempt(season,edition,game,day,sec,score,finishDay??day);
const orphan=uuid();insert.run(orphan,'finish','2026','original','teen','2026-12-21',600,50);
const mismatch=sampleAttempt('2026','original','adult','2026-12-25');
insert.run(mismatch,'finish','2027','frost','adult','2027-12-25',600,50);
const initial=snapshot();

function parseCSV(text) {
  // Minimal RFC-style reader handling quotes, doubled quotes, CRLF and BOM.
  text=text.replace(/^\uFEFF/,'');
  const rows=[];let row=[],field='',quoted=false;
  for(let i=0;i<text.length;i++){
    const c=text[i];
    if(c==='"'){if(quoted&&text[i+1]==='"'){field+='"';i++;}else quoted=!quoted;}
    else if(!quoted&&c===','){row.push(field);field='';}
    else if(!quoted&&c==='\r'&&text[i+1]==='\n'){row.push(field);rows.push(row);row=[];field='';i++;}
    else field+=c;
  }
  assert(!quoted);assert.equal(row.length,0);assert.equal(field,'');
  const header=rows.shift();return {header,rows:rows.map(r=>{assert.equal(r.length,header.length);return Object.fromEntries(header.map((k,i)=>[k,r[i]]));})};
}
try {
  let before=queries;
  for(const password of ['', 'Basic '+btoa('admin:wrong')]){
    const r=await GET('?season=2026',password);
    assert.equal(r.status,401);assert(r.headers.get('WWW-Authenticate'));assert.equal(r.headers.get('Cache-Control'),'no-store');
  }
  assert.equal(queries,before);
  const saved=env.ADMIN_PASSWORD;delete env.ADMIN_PASSWORD;assert.equal((await GET()).status,401);
  env.ADMIN_PASSWORD='short';assert.equal((await GET()).status,401);env.ADMIN_PASSWORD=saved;
  assert.equal(queries,before);
  ok('Missing, wrong, absent-secret and weak-secret requests fail closed before DB access');

  const r=await GET();
  assert.equal(r.status,200);assert.match(r.headers.get('content-type'),/^text\/csv; charset=utf-8/);
  assert.match(r.headers.get('content-disposition'),/^attachment; filename="moser-hunt-all-all-.*\.csv"$/);
  for(const [header,value] of [['cache-control','no-store'],['x-content-type-options','nosniff'],['x-robots-tag','noindex, nofollow'],['referrer-policy','no-referrer']])assert.equal(r.headers.get(header),value);
  assert(!r.headers.get('access-control-allow-origin'));assert(r.headers.get('content-security-policy').includes("frame-ancestors 'none'"));
  assert(!isNaN(Date.parse(r.headers.get('x-report-generated-at'))));
  const bytes=Buffer.from(await r.arrayBuffer());assert.equal(bytes.subarray(0,3).toString('hex'),'efbbbf');
  const csv=bytes.toString('utf8'), {header,rows}=parseCSV(csv);
  assert.deepEqual(header,['season','edition','game','start_date','starts','finishes','elapsed_count','elapsed_seconds_sum','score_count','score_sum','avg_seconds','avg_score']);
  const expected=db.prepare(REPORT_SQL).all();
  assert.deepEqual(rows,expected.map(x=>Object.fromEntries(header.map(k=>[k,String((k==='start_date'?x.day:x[k])??'')]))));
  for(const row of db.prepare('SELECT id FROM events').all())assert(!csv.includes(row.id));
  assert(!csv.includes(password));assert(!csv.includes('kind'));
  ok('Authenticated CSV has exact aggregate rows, download/privacy headers, UTF-8 BOM and no attempt IDs or credentials');

  const read=async q=>{const r=await GET(q);assert.equal(r.status,200);return parseCSV((await r.text()).replace(/^\uFEFF/,'')).rows;};
  assert.deepEqual(await read('?season=2026'),rows.filter(x=>x.season==='2026'));
  assert.deepEqual(await read('?game=teen'),rows.filter(x=>x.game==='teen'));
  assert.deepEqual(await read('?season=2027&game=teen'),rows.filter(x=>x.season==='2027'&&x.game==='teen'));
  assert.deepEqual(await read('?season=&game='),rows);
  assert.deepEqual(await read('?season=2098'),[]);
  ok('Season-only, game-only, combined, all and empty-result filters return correct rows across editions');

  before=queries;
  for(const q of ['?season=20','?season=2026%27%20OR%201%3D1','?season=2026&season=2027','?game=unknown','?game=teen&game=adult','?x=y','?game=%0Ateen','?season=２０２６']){
    const invalid=await GET(q);assert.equal(invalid.status,400);assert.equal(invalid.headers.get('cache-control'),'no-store');
  }
  assert.equal(queries,before);
  for(const method of ['POST','HEAD','OPTIONS']){
    const invalid=await fetch(base+'/dashboard.csv',{method,headers:{Authorization:auth}});assert.equal(invalid.status,405);assert.equal(invalid.headers.get('allow'),'GET');
  }
  assert.equal(queries,before);
  ok('Rejects malformed, injected, duplicate and unknown filters and unsupported methods before querying');

  const t=rows.find(x=>x.season==='2026'&&x.game==='teen'&&x.start_date==='2026-12-20');
  assert.deepEqual([t.starts,t.finishes,t.elapsed_seconds_sum,t.score_sum,t.score_count,t.avg_score],['3','2','1800','100','2','50']);
  const late=rows.find(x=>x.season==='2026'&&x.game==='teen'&&x.start_date==='2026-12-21');assert.equal(late.finishes,'1');assert.equal(late.score_sum,'100');
  const bonus=rows.find(x=>x.game==='kids-bonus');assert.equal(bonus.score_count,'0');assert.equal(bonus.avg_score,'');
  const zero=rows.find(x=>x.season==='2026'&&x.game==='yeti-says');assert.equal(zero.avg_seconds,'0');
  const incomplete=rows.find(x=>x.start_date==='2026-12-25');assert.equal(incomplete.finishes,'0');assert.equal(incomplete.avg_seconds,'');
  assert(!rows.some(x=>x.start_date==='2027-12-25'));
  ok('Counts incomplete starts, cross-date finishes and true zeros correctly; excludes orphan/mismatched finishes');

  const html=await fetch(base+'/dashboard',{headers:{Authorization:auth}});
  const body=await html.text();assert.equal(html.status,200);assert(html.headers.get('content-security-policy').includes("form-action 'self'"));
  assert(body.includes('action="/dashboard.csv"'));assert(body.includes('name="season"'));assert(body.includes('name="game"'));
  assert(body.includes('Download CSV'));assert(body.includes('late offline submissions'));
  assert.equal(snapshot(),initial);
  ok('Dashboard has same-origin export form and coverage guidance; all reads leave historical records exactly unchanged');

  if(process.env.PREVIEW_DIR) {
    mkdirSync(process.env.PREVIEW_DIR,{recursive:true});
    writeFileSync(process.env.PREVIEW_DIR+'/Synthetic-Hunt-Export.csv',bytes);
    writeFileSync(process.env.PREVIEW_DIR+'/Dashboard-Preview.html',body.replace('<h1>Moser Christmas Lights</h1>','<h1>Moser Christmas Lights</h1><p style="color:#9a3412;font-weight:bold">SYNTHETIC PREVIEW — no real gameplay records</p>'));
  }

  if(process.env.CSV_BROWSER==='1'){
    const {chromium}=createRequire(import.meta.url)('playwright');
    const browser=await chromium.launch({executablePath:process.env.CHROMIUM||'/usr/bin/chromium',headless:true,args:['--no-sandbox']});
    try{
      const context=await browser.newContext({httpCredentials:{username:'admin',password},acceptDownloads:true,viewport:{width:1100,height:1000}});
      const page=await context.newPage();
      const messages=[];page.on('console',m=>messages.push(m.text()));
      await page.goto(base+'/dashboard');
      await page.locator('select[name=season]').selectOption('2027');
      await page.locator('select[name=game]').selectOption('teen');
      if(process.env.PREVIEW_DIR){
        await page.locator('h1').evaluate(el=>{const note=document.createElement('p');note.textContent='SYNTHETIC PREVIEW — no real gameplay records';note.style.cssText='color:#9a3412;font-weight:bold';el.after(note)});
        await page.screenshot({path:process.env.PREVIEW_DIR+'/Dashboard-Preview.png',fullPage:true});
      }
      const downloading=page.waitForEvent('download');
      await page.getByRole('button',{name:'Download CSV'}).click();
      const download=await downloading;
      assert.match(download.suggestedFilename(),/^moser-hunt-2027-teen-.*\.csv$/);
      const downloaded=readFileSync(await download.path(),'utf8');
      assert.deepEqual(parseCSV(downloaded).rows,rows.filter(x=>x.season==='2027'&&x.game==='teen'));
      assert(!messages.some(x=>x.includes('Refused to send form data')));
      ok('Real Chromium authenticated dashboard form downloads the selected season/game under CSP');
      await context.close();
    }finally{await browser.close();}
  }

  // Send a valid older event, update with a late finish, verify replay does not change it.
  const ago=n=>new Date(Date.now()-n*86400000).toISOString().slice(0,10);
  const start={id:uuid(),kind:'start',season:'2099',edition:'late',game:'teen',day:ago(10)};
  const finish={...start,kind:'finish',day:ago(7),seconds:600,score:100};
  assert.equal((await post(finish)).status,204);
  assert.deepEqual(await read('?season=2099'),[]);
  assert.equal((await post(start)).status,204);
  let data=await read('?season=2099');assert.equal(data[0].start_date,start.day);assert.equal(data[0].finishes,'1');
  const another={...start,id:uuid()};assert.equal((await post(another)).status,204);
  data=await read('?season=2099');assert.equal(data[0].starts,'2');assert.equal(data[0].finishes,'1');
  const lateFinish={...finish,id:another.id,seconds:1200,score:0};
  await Promise.all(Array.from({length:4},async()=>assert.equal((await post(lateFinish)).status,204)));
  data=await read('?season=2099');assert.deepEqual([data[0].starts,data[0].finishes,data[0].elapsed_seconds_sum,data[0].score_sum],['2','2','1800','100']);
  assert.equal((await post({...another,id:uuid(),day:ago(34)})).status,400);
  assert.equal(JSON.stringify(db.prepare("SELECT * FROM events WHERE season<>'2099' ORDER BY id,kind").all()),initial);
  ok('Older offline submissions and finish-before-start revise the original cohort; duplicate retry does not inflate totals; expired event rejected');

  const quoted=reportCsv([{season:'2026',edition:'-1-2',game:'=evil("x")',day:'2026-12-20',starts:1,finishes:0}]);
  const cell=parseCSV(quoted).rows[0];assert.equal(cell.edition,"'-1-2");assert.equal(cell.game,"'=evil(\"x\")");assert.equal(cell.avg_score,'');
  ok('CSV escapes embedded quotes and neutralizes formula-like text, including leading-hyphen edition slugs');

  const oldDB=env.DB;env.DB={prepare(){throw Error('synthetic private detail')}};
  const error=await GET('?game=teen');assert.equal(error.status,503);assert.equal(await error.text(),'Reports temporarily unavailable');assert.equal(error.headers.get('cache-control'),'no-store');env.DB=oldDB;
  ok('Database failure returns generic non-cached 503 without exposing internals');

  console.log('\n'+passed+' CSV export test groups passed.');
} finally {
  await new Promise(resolve=>server.close(resolve));db.close();
}
