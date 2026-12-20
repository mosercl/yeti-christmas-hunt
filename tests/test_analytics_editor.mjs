import assert from 'node:assert/strict';
import {mkdtempSync,cpSync,rmSync,readFileSync,writeFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {fileURLToPath} from 'node:url';
import {spawnSync} from 'node:child_process';
const root=fileURLToPath(new URL('../',import.meta.url)), tmp=mkdtempSync(join(tmpdir(),'analytics-editor-'));
const run=(...args)=>spawnSync(process.execPath,args,{encoding:'utf8'});
try{
 cpSync(root,tmp,{recursive:true,filter:s=>!s.includes('/.git')});
 // Simulate the editor exporting the original engine and new clue title.
 for(const file of ['game.js','echo.js','index.html']){
   let old=readFileSync(join(root,file),'utf8');
   if(file==='index.html')old=old.replace(/<section id="analyticsPrivacy"[\s\S]*?<\/section>\n/,'').replace('<script src="analytics-config.js"></script><script src="analytics.js"></script>','').replace(/<title>.*?<\/title>/s,'<title>2027 Frost Hunt</title>');
   if(file==='game.js')old=old.replace(/  \/\/ Only fresh attempts,[\s\S]*?\n  }\n/,'').replace("window.HuntAnalytics?.finish(state.analyticsRun,mode==='kids'?null:state.stars,mode==='kids'?null:maximum());",'');
   if(file==='echo.js')old=old.replace(', analyticsRun=null','').replace("analyticsRun=window.HuntAnalytics?.start('yeti-says');",'').replace('      window.HuntAnalytics?.finish(analyticsRun);analyticsRun=null;\n','');
   writeFileSync(join(tmp,file),old);
 }
 const tool=join(root,'tools/prepare-analytics-season.mjs');
 let result=run(tool,tmp,'2027','frost','https://example.workers.dev/events');assert.equal(result.status,0,result.stderr);
 assert(readFileSync(join(tmp,'game.js'),'utf8').includes('state.analyticsRun=run'));
 assert(readFileSync(join(tmp,'echo.js'),'utf8').includes("start('yeti-says')"));
 assert(readFileSync(join(tmp,'analytics-config.js'),'utf8').includes('"season": "2027"'));
 const before=readFileSync(join(tmp,'index.html'),'utf8');assert.equal((before.match(/id="analyticsPrivacy"/g)||[]).length,1);
 result=run(tool,tmp,'2027','frost','https://example.workers.dev/events');assert.equal(result.status,0,result.stderr);assert.equal(readFileSync(join(tmp,'index.html'),'utf8'),before);
 assert.equal(run(join(tmp,'tools/update-offline-cache.mjs'),'--check').status,0);
 assert.equal(readFileSync(join(tmp,'CNAME'),'utf8').trim(),'christmas.cruisinwithclint.com');
 console.log('PASS: Compatible seasonal editor export restored analytics hooks, labeled new edition, preserved QR destination, regenerated valid cache; repeat import is idempotent');
 const legacy=before.replace(/<section id="analyticsPrivacy"[\s\S]*?<\/section>\n/,'<section id="analyticsPrivacy" hidden><input id="analyticsConsent" type="checkbox"> Old opt-in</section>\n');
 writeFileSync(join(tmp,'index.html'),legacy);
 result=run(tool,tmp,'2027','frost','https://example.workers.dev/events');assert.equal(result.status,0,result.stderr);assert.equal(readFileSync(join(tmp,'index.html'),'utf8'),before);
 console.log('PASS: Existing opt-in markup in an older export is replaced with canonical default-enabled privacy notice');
 // Use a disposable source so tests also work in disabled and staging builds.
 const source=mkdtempSync(join(tmpdir(),'analytics-source-'));
 try{
   cpSync(root,source,{recursive:true,filter:s=>!s.includes('/.git')});
   const config=join(source,'analytics-config.js');
   const prepare=(...args)=>run(join(source,'tools/prepare-analytics-season.mjs'),tmp,'2028','snow',...args);
   const read=file=>readFileSync(join(tmp,file),'utf8');
   const snapshot=()=>['index.html','game.js','echo.js','analytics.js','analytics-config.js','sw.js','CNAME'].map(read);
   const reject=(...args)=>{
     const prior=snapshot(),r=prepare(...args);
     assert.notEqual(r.status,0);assert.match(r.stderr,/--disable-analytics/);
     assert.deepEqual(snapshot(),prior);
   };
   const check=(expected,...args)=>{
     const r=prepare(...args);assert.equal(r.status,0,r.stderr);
     const json=read('analytics-config.js').match(/Object\.freeze\(([\s\S]+)\);/)[1];
     assert.deepEqual(JSON.parse(json),{endpoint:expected,season:'2028',edition:'snow'});
     assert.equal(read('index.html'),before);
     assert.equal(read('CNAME').trim(),'christmas.cruisinwithclint.com');
     assert.equal(run(join(tmp,'tools/update-offline-cache.mjs'),'--check').status,0);
   };
   const trusted='https://trusted.example/events';
   const set=url=>writeFileSync(config,'window.HUNT_ANALYTICS_CONFIG = Object.freeze('+JSON.stringify({endpoint:url})+');\n');
   set(trusted);
   const oldWorker=read('sw.js');
   check(trusted);assert.notEqual(read('sw.js'),oldWorker);
   const first=snapshot();check(trusted);assert.deepEqual(snapshot(),first);
   check('','--disable-analytics');assert.notEqual(read('sw.js'),first[5]);
   check(trusted);
   console.log('PASS: Omission inherits source over export, repeat is stable, explicit disable refreshes cache');
   for(const bad of ['', ' ', '--disable', 'http://x/events','https://x/admin','https://a:b@x/events','https://x/events?q','https://x/events#'])reject(bad);
   reject(trusted,'--disable-analytics');reject('--disable-analytics',trusted);
   for(const bad of ['',null,'http://x/events','https://x/events?token=value']){set(bad);reject()}
   writeFileSync(config,'invalid');reject();
   rmSync(config);reject();
   check('','--disable-analytics');check(trusted,trusted);
   console.log('PASS: Invalid or missing defaults and ambiguous arguments fail before writes; explicit choices work without defaults');
 }finally{rmSync(source,{recursive:true,force:true})}
 writeFileSync(join(tmp,'CNAME'),'wrong.example');
 assert.match(run(tool,tmp,'2027','frost','--disable-analytics').stderr,/original CNAME/);
 console.log('PASS: Editor handoff rejects a changed QR destination');
}finally{rmSync(tmp,{recursive:true,force:true})}
