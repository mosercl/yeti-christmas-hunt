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
 writeFileSync(join(tmp,'CNAME'),'wrong.example');
 assert.notEqual(run(tool,tmp,'2027','frost').status,0);
 console.log('PASS: Editor handoff rejects a changed QR destination');
}finally{rmSync(tmp,{recursive:true,force:true})}
