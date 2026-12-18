// Real loopback HTTP transport, actual Worker handler, real SQLite with D1 API adapter.
import assert from 'node:assert/strict';
import {createServer} from 'node:http';
import {Readable} from 'node:stream';
import {readFileSync} from 'node:fs';
import {DatabaseSync} from 'node:sqlite';
import worker,{REPORT_SQL} from '../tools/analytics-backend/worker.mjs';

const db=new DatabaseSync(':memory:');
db.exec(readFileSync(new URL('../tools/analytics-backend/schema.sql',import.meta.url),'utf8'));
const origin='http://localhost:8000';
const password='test-only-local-password-long-enough';
const env={GAME_ORIGIN:origin,ADMIN_PASSWORD:password,DB:{prepare(sql){
  const st=db.prepare(sql);return {bind(...args){return {async run(){return st.run(...args)}}},async all(){return {results:st.all()}}};
}}};
const server=createServer(async(req,res)=>{
  try{
    const request=new Request('http://localhost'+req.url,{method:req.method,headers:req.headers,...(['GET','HEAD'].includes(req.method)?{}:{body:Readable.toWeb(req),duplex:'half'})});
    const result=await worker.fetch(request,env);
    res.writeHead(result.status,Object.fromEntries(result.headers));res.end(Buffer.from(await result.arrayBuffer()));
  }catch{res.writeHead(500);res.end();}
});
await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
const base='http://127.0.0.1:'+server.address().port;
const event={id:crypto.randomUUID(),kind:'start',game:'teen',season:'2026',edition:'test',day:new Date().toISOString().slice(0,10)};
const post=(value,from=origin)=>fetch(base+'/events',{method:'POST',headers:{Origin:from,'Content-Type':'application/json'},body:JSON.stringify(value)});
const auth='Basic '+btoa('admin:'+password);
let passed=0;const ok=s=>{passed++;console.log('PASS: '+s)};
try{
  let r=await fetch(base+'/events',{method:'OPTIONS',headers:{Origin:origin,'Access-Control-Request-Method':'POST','Access-Control-Request-Headers':'content-type'}});
  assert.equal(r.status,204);assert.equal(r.headers.get('Access-Control-Allow-Origin'),origin);
  assert.equal((await post(event,'https://christmas.cruisinwithclint.com')).status,403);
  ok('Actual HTTP transport: isolated staging origin CORS accepts localhost, rejects production');
  const finish={...event,kind:'finish',seconds:480,score:75};
  assert.equal((await post(finish)).status,204);
  assert.equal(db.prepare(REPORT_SQL).all().length,0);
  await Promise.all(Array.from({length:8},async()=>assert.equal((await post(event)).status,204)));
  assert.equal((await post(finish)).status,204);
  const row=db.prepare(REPORT_SQL).all()[0];
  assert.equal(row.starts,1);assert.equal(row.finishes,1);assert.equal(row.avg_seconds,480);assert.equal(row.avg_score,75);
  ok('Actual concurrent HTTP duplicate delivery and out-of-order finish produce exactly one start and completion');
  r=await fetch(base+'/dashboard');assert.equal(r.status,401);assert(r.headers.get('WWW-Authenticate'));
  r=await fetch(base+'/dashboard',{headers:{Authorization:auth}});
  assert.equal(r.status,200);assert.equal(r.headers.get('Cache-Control'),'no-store');assert(r.headers.get('Content-Security-Policy').includes("frame-ancestors 'none'"));
  const html=await r.text();assert(html.includes('100%'));assert(html.includes('75%'));assert(!html.includes(event.id));assert(!html.includes(password));
  ok('Actual HTTP dashboard authenticates, renders correct aggregate, hides IDs and password, forbids caching');
  assert.equal((await post({...event,name:'test'})).status,400);
  assert.equal((await fetch(base+'/events',{method:'POST',headers:{Origin:origin,'Content-Type':'application/json'},body:'x'.repeat(2048)})).status,400);
  assert.equal((await fetch(base+'/events',{headers:{Origin:origin}})).status,405);
  assert.equal((await fetch(base+'/not-a-route')).status,404);
  assert.equal(db.prepare('SELECT count(*) AS c FROM events').get().c,2);
  ok('Actual HTTP rejects unexpected personal fields, excessive body, invalid method and unknown route');
  const saved=env.DB;env.DB={prepare(){throw Error('test unavailable')}};
  assert.equal((await post({...event,id:crypto.randomUUID()})).status,503);
  assert.equal((await fetch(base+'/dashboard',{headers:{Authorization:auth}})).status,503);
  env.DB=saved;
  ok('Actual HTTP collector and private report return retryable 503 when database fails');
  delete env.ADMIN_PASSWORD;
  assert.equal((await fetch(base+'/dashboard',{headers:{Authorization:auth}})).status,401);
  ok('Dashboard fails closed if owner secret is absent');
  console.log('\n'+passed+' real local HTTP test groups passed.');
}finally{await new Promise(resolve=>server.close(resolve));db.close();}
