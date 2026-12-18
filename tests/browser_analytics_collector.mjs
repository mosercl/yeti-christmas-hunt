// Disposable loopback collector for the real-browser offline integration test.
// The public endpoints use the actual Worker handler and SQLite schema.
// Test-only inspection controls are bound to loopback and never deployed.
import {createServer} from 'node:http';
import {Readable} from 'node:stream';
import {readFileSync} from 'node:fs';
import {DatabaseSync} from 'node:sqlite';
import worker,{REPORT_SQL} from '../tools/analytics-backend/worker.mjs';
const origin=process.argv[2];
if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin||''))throw Error('Loopback test origin required');
const db=new DatabaseSync(':memory:');
db.exec(readFileSync(new URL('../tools/analytics-backend/schema.sql',import.meta.url),'utf8'));
let reads=0,dropNext=false;
const env={GAME_ORIGIN:origin,ADMIN_PASSWORD:'test-only-local-browser-secret-do-not-use',DB:{prepare(sql){
  const q=db.prepare(sql);return {bind(...a){return {async run(){return q.run(...a)}}},async all(){return {results:q.all()}}};
}}};
const srv=createServer(async(req,res)=>{
  if(req.url==='/__test/rows' && req.method==='GET'){
    res.setHeader('Content-Type','application/json');res.end(JSON.stringify({requests:reads,events:db.prepare('SELECT count(*) n FROM events').get().n,rows:db.prepare(REPORT_SQL).all()}));return;
  }
  if(req.url==='/__test/drop-next' && req.method==='POST'){dropNext=true;res.end('ok');return}
  try{
    const request=new Request('http://localhost'+req.url,{method:req.method,headers:req.headers,...(['GET','HEAD'].includes(req.method)?{}:{body:Readable.toWeb(req),duplex:'half'})});
    const result=await worker.fetch(request,env);
    if(req.method==='POST'&&req.url==='/events'){reads++;if(dropNext&&result.status===204){dropNext=false;req.socket.destroy();return}}
    res.writeHead(result.status,Object.fromEntries(result.headers));res.end(Buffer.from(await result.arrayBuffer()));
  }catch{res.writeHead(500);res.end()}
});
srv.listen(0,'127.0.0.1',()=>console.log(srv.address().port));
