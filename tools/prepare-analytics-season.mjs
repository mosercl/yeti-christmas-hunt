// Preserve analytics when importing a compatible Christmas Hunt Studio export.
// Usage: node tools/prepare-analytics-season.mjs <export-dir> <year> <edition> [https://collector/events]
import {readFile,writeFile,copyFile} from 'node:fs/promises';
import {resolve,join} from 'node:path';
import {fileURLToPath} from 'node:url';
import {spawnSync} from 'node:child_process';
const source=fileURLToPath(new URL('../',import.meta.url));
const [targetArg,season,edition,endpoint='']=process.argv.slice(2);
if(!targetArg||!/^\d{4}$/.test(season||'')||!/^[a-z0-9-]{1,40}$/.test(edition||''))throw Error('Supply export directory, four-digit season and lowercase edition slug');
if(endpoint){const u=new URL(endpoint);if(u.protocol!=='https:'||u.pathname!=='/events'||u.search||u.hash||u.username||u.password)throw Error('Use the approved HTTPS /events endpoint');}
const target=resolve(targetArg);
const files=['index.html','game.js','echo.js'];
const [html,game,echo]=await Promise.all(files.map(f=>readFile(join(target,f),'utf8')));
const ref=await Promise.all(files.map(f=>readFile(join(source,f),'utf8')));
const panel=ref[0].match(/<section id="analyticsPrivacy"[\s\S]*?<\/section>\n/)[0];
const start=ref[1].match(/  \/\/ Only fresh attempts,[\s\S]*?\n  }\n/)[0];
function replaceOne(s,pattern,replacement,label){const matches=[...s.matchAll(new RegExp(pattern.source,pattern.flags.includes('g')?pattern.flags:pattern.flags+'g'))];if(matches.length!==1)throw Error('Incompatible editor export: '+label+' (expected one match, found '+matches.length+')');return s.replace(pattern,replacement)}
let h=html,g=game,e=echo;
if(!h.includes('id="analyticsPrivacy"'))h=replaceOne(h,/<div id="home">/,m=>panel+m,'hunt chooser');
else h=replaceOne(h,/<section id="analyticsPrivacy"[\s\S]*?<\/section>\n/,()=>panel,'analytics privacy notice');
if(!h.includes('src="analytics-config.js"'))h=replaceOne(h,/<script src="game\.js(?:\?[^"]*)?">/,m=>'<script src="analytics-config.js"></script><script src="analytics.js"></script>'+m,'game script');
if(!g.includes('window.HuntAnalytics?.start('))g=replaceOne(g,/state=progress\[mode\]\|\|null;\n/,m=>m+start,'hunt start');
if(!g.includes('window.HuntAnalytics?.finish('))g=replaceOne(g,/state\.done=true;markFinished\(\);/,m=>m.replace('markFinished();',"window.HuntAnalytics?.finish(state.analyticsRun,mode==='kids'?null:state.stars,mode==='kids'?null:maximum());markFinished();"),'hunt finish');
if(!e.includes('window.HuntAnalytics?.start(')){
  e=replaceOne(e,/active=false, round=1;/,'active=false, round=1, analyticsRun=null;','Yeti Says state');
  e=replaceOne(e,/function start\(\)\{round=1;/,"function start(){analyticsRun=window.HuntAnalytics?.start('yeti-says');round=1;",'Yeti Says start');
}
if(!e.includes('window.HuntAnalytics?.finish('))e=replaceOne(e,/if\(round===5\)\{/,"if(round===5){\n      window.HuntAnalytics?.finish(analyticsRun);analyticsRun=null;",'Yeti Says finish');
// Refuse partial hooks before writing any files.
if(!h.includes('id="analyticsOptOut"')||!h.includes('src="analytics.js"')||!g.includes('state.analyticsRun=run')||!e.includes('analyticsRun=null'))throw Error('Incomplete analytics hooks; review export manually');
const cname=(await readFile(join(target,'CNAME'),'utf8')).trim();
if(cname!=='christmas.cruisinwithclint.com')throw Error('Export must contain the original CNAME');
await readFile(join(target,'tools/update-offline-cache.mjs'));
await Promise.all([h,g,e].map((s,i)=>writeFile(join(target,files[i]),s)));
if(target!==resolve(source))await copyFile(join(source,'analytics.js'),join(target,'analytics.js'));
await writeFile(join(target,'analytics-config.js'),'// Configured by tools/prepare-analytics-season.mjs\nwindow.HUNT_ANALYTICS_CONFIG = Object.freeze('+JSON.stringify({endpoint,season,edition},null,2)+');\n');
const r=spawnSync(process.execPath,[join(target,'tools/update-offline-cache.mjs')],{stdio:'inherit'});
if(r.status!==0)throw Error('Offline cache regeneration failed; do not publish.');
console.log('Prepared '+season+' / '+edition+'; collector '+(endpoint?'configured':'disabled')+'. Run all regression tests before publishing.');
