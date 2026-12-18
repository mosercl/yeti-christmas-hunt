// Service-worker lifecycle + gameplay integration in a simulated browser.
// This supplements, but does not replace, tests/test_offline.py in a real browser.
import assert from 'node:assert/strict';
import { readFile, writeFile, mkdtemp, cp, rm } from 'node:fs/promises';
import { existsSync } from 'node:fs';
import { createHash, webcrypto } from 'node:crypto';
import { fileURLToPath } from 'node:url';
import { join, resolve } from 'node:path';
import { tmpdir } from 'node:os';
import { spawnSync } from 'node:child_process';
import vm from 'node:vm';
const root = resolve(process.argv[2] || fileURLToPath(new URL('../',import.meta.url)));
const temp = await mkdtemp(join(tmpdir(),'christmas-cache-test-'));
const site = join(temp,'site');
const origin = 'https://christmas.cruisinwithclint.com/';
const digest = bytes => createHash('sha256').update(bytes).digest('hex');
let count=0;
const analyticsCalls=[];
const analyticsSpy={
  start(game){const run={id:analyticsCalls.length+1,game};analyticsCalls.push(['start',run]);return run},
  finish(run,score,max){assert(run);analyticsCalls.push(['finish',run,score,max]);}
};
const ok = text => { ++count; console.log('PASS: '+text); };
const run = (...args) => spawnSync(process.execPath,[join(site,'tools/update-offline-cache.mjs'),...args],{encoding:'utf8'});
const read = path => readFile(join(site,path));
const swManifest = src => JSON.parse(src.match(/const ASSETS = (\{[\s\S]*?\});/)[1]);
class Cache {
  constructor(){this.data=new Map()}
  async put(key,r){this.data.set(typeof key==='string'?key:key.url,r.clone())}
  async match(key){return this.data.get(typeof key==='string'?key:key.url)?.clone()}
  async keys(){return [...this.data.keys()].map(url=>({url}))}
}
const cacheMap=new Map();
const caches={async open(name){if(!cacheMap.has(name))cacheMap.set(name,new Cache());return cacheMap.get(name)},async keys(){return [...cacheMap.keys()]},async delete(name){return cacheMap.delete(name)}};
let online=true;
const clients=[{id:'one',url:origin+'#kids',postMessage(m){this.message=m}}];
async function network(url){
  if(!online)throw Error('Simulated connection loss');
  const u=new URL(url);assert.equal(u.origin,new URL(origin).origin);
  let data,status=200;const path=decodeURIComponent(u.pathname.slice(1)||'index.html');
  try{data=await read(path)}catch{data='Not found';status=404}
  const r=new Response(data,{status});Object.defineProperty(r,'url',{value:u.href});return r;
}
function makeWorker(src){
  const events={},flags={claimed:false,skipped:false};
  const self={registration:{scope:origin},addEventListener:(name,fn)=>events[name]=fn,clients:{claim:async()=>{flags.claimed=true},matchAll:async()=>clients},skipWaiting:async()=>{flags.skipped=true}};
  const c=vm.createContext({self,caches,fetch:network,URL,Response,crypto:webcrypto,Uint8Array,AbortController,setTimeout,clearTimeout,console});
  vm.runInContext(src,c,{filename:'sw.js'});
  async function fire(name,props={}){const jobs=[];let response;events[name]({waitUntil:p=>jobs.push(p),respondWith:p=>response=p,...props});await Promise.all(jobs);return await response}
  return {flags,fire,fetch:(path,mode='same-origin')=>fire('fetch',{request:{method:'GET',mode,url:new URL(path,origin).href}})};
}
// Minimal DOM adapter. The game scripts and inline clue data remain byte-for-byte
// original; this adapter tests handlers, storage, scores, and rendering state,
// not browser layout, accessibility tree, or audio output.
function makeGame(html, scripts, storage, hash=''){
  let now=0,serial=0;const timers=new Map(),listeners={},documentListeners={},observed=[];
  const setTimer=(fn,ms=0)=>{const id=++serial;timers.set(id,{fn,at:now+ms});return id};
  const clearTimer=id=>timers.delete(id);
  const advance=()=>{let limit=10000;while(timers.size&&--limit){const [id,t]=[...timers].sort((a,b)=>a[1].at-b[1].at)[0];timers.delete(id);now=t.at;t.fn()}assert(limit>0)};
  class Node {
    constructor(tag='div',id=''){this.tagName=tag;this.id=id;this.children=[];this._text='';this.hidden=false;this.disabled=false;this.attrs={};this.listeners={};this.style={cssText:'',setProperty(){}};this.classes=new Set();this.classList={add:(...xs)=>{xs.forEach(x=>this.classes.add(x));if(xs.includes('on')&&this.padIndex!==undefined)observed.push(this.padIndex)},remove:(...xs)=>xs.forEach(x=>this.classes.delete(x)),toggle:(x,on)=>{if(on??!this.classes.has(x))this.classes.add(x);else this.classes.delete(x)},contains:x=>this.classes.has(x)};}
    set className(v){this.classes=new Set(v.split(/\s+/));}get className(){return [...this.classes].join(' ')}
    set textContent(v){this._text=String(v);this.children=[]}get textContent(){return this._text+this.children.map(x=>typeof x==='string'?x:x.textContent).join('')}
    set innerHTML(v){this._text='';this.children=[]}get innerHTML(){return this._text}
    get firstElementChild(){return this.children.find(x=>x instanceof Node)}get lastElementChild(){return [...this.children].reverse().find(x=>x instanceof Node)}
    append(...nodes){this.children.push(...nodes)}appendChild(n){this.append(n);return n}replaceChildren(...nodes){this.children=nodes;this._text=''}
    querySelector(sel){return this.querySelectorAll(sel)[0]||null}querySelectorAll(sel){const result=[];for(const child of this.children){if(!(child instanceof Node))continue;if(sel.startsWith('.')?child.classes.has(sel.slice(1)):sel.startsWith('#')?child.id===sel.slice(1):child.tagName===sel)result.push(child);result.push(...child.querySelectorAll(sel))}return result}
    setAttribute(k,v){this.attrs[k]=String(v)}getAttribute(k){return this.attrs[k]}
    addEventListener(name,fn){(this.listeners[name]??=[]).push(fn)}
    showModal(){this.open=true}close(){this.open=false;for(const f of this.listeners.close||[])f()}
    click(){if(!this.disabled)this.onclick?.()}
    focus(){}blur(){}select(){}scrollIntoView(){}remove(){}getBoundingClientRect(){return{top:0,bottom:10,height:10,width:300,left:0}}get offsetWidth(){return 100}
  }
  const ids=Object.fromEntries([...html.matchAll(/\bid="([\w-]+)"/g)].map(m=>[m[1],new Node('div',m[1])]));
  const node=(tag,text='')=>{const n=new Node(tag);n.textContent=text;return n};
  const intro=node('section'),snow=node('div'),assist=node('div'),endingP=node('p'),step=node('div');step.append(node('svg'),'Initial',node('svg'));
  for(const id of ['kids','teen','adult']){ids[id].dataset={route:id};ids[id].append(node('small'))}
  ids.audio.append(node('use'));ids.read.append(node('span','Read aloud'));
  const echoHome=node('button'),echoEnd=node('button');echoHome.className=echoEnd.className='echoButton';ids.home.append(echoHome);ids.ending.append(step,endingP,echoEnd);
  const pads=Array.from({length:4},(_,i)=>{const n=node('button',String(i+1));n.padIndex=i;return n});
  ids.echo.querySelectorAll=sel=>sel==='.pads button'?pads:[];
  const qs={'.intro':intro,'.snow':snow,'.assist':assist,'#home .echoButton':echoHome,'#ending .step':step,'#ending p':endingP};
  const document={body:new Node('body'),hidden:false,getElementById:id=>ids[id],querySelector:sel=>qs[sel]||null,querySelectorAll:sel=>sel==='.route'?['kids','teen','adult'].map(id=>ids[id]):sel==='.echoButton'?[echoHome,echoEnd]:[],createElement:tag=>node(tag),createDocumentFragment:()=>node('fragment'),addEventListener:(event,fn)=>(documentListeners[event]??=[]).push(fn)};document.body.dataset={};
  const location={pathname:'/',search:'',hash};const history={pushState(a,b,path){location.hash=path.includes('#')?'#'+path.split('#')[1]:''}};
  const localStorage={getItem:k=>storage.get(k)??null,setItem:(k,v)=>storage.set(k,v)};
  const context=vm.createContext({document,location,history,localStorage,innerHeight:844,matchMedia:()=>({matches:true}),setTimeout:setTimer,clearTimeout:clearTimer,console});
  Object.assign(context,{HuntAnalytics:analyticsSpy,window:context,scrollTo(){},addEventListener:(event,fn)=>(listeners[event]??=[]).push(fn)});
  const inline=html.match(/<script>(const clues=[\s\S]*?)<\/script>/)[1];vm.runInContext(inline,context,{filename:'inline-clues'});
  for(const [name,src] of scripts)vm.runInContext(src,context,{filename:name});
  const model=vm.runInContext('({hunts,passcode,finalRiddle,key})',context);
  const rules=html.match(/start each clue with (\d+) stars?\. Each miss or hint costs (\d+), down to (\d+) stars?\. Showing choices leaves (\d+) stars?/i);
  assert(rules,'Published scoring rules missing');const [base,penalty,floor,rescue]=rules.slice(1).map(Number);
  Object.assign(model,{base,penalty,floor,rescue});
  const get=mode=>JSON.parse(storage.get(model.key+mode));
  const click=id=>ids[id].click();
  const choose=answer=>{const item=ids.choices.children.find(b=>b.textContent===answer);assert(item,'Choice missing: '+answer);item.click();assert.equal(ids.next.hidden,false);click('next')};
  const type=answer=>{ids.answer.value=answer;ids.solve.onsubmit({preventDefault(){}});assert.equal(ids.next.hidden,false);click('next')};
  const letter=ch=>{const b=ids.tiles.children.find(b=>b.textContent===ch);assert(b);b.click()};
  return{ids,click,choose,type,letter,get,model,location,echoEnd,pads,advance,observed};
}
async function loadGame(worker,storage,hash=''){
  const html=await (await worker.fetch('/', 'navigate')).text();
  const scripts=[];for(const f of ['hunts.js','game.js','echo.js'])scripts.push([f,await(await worker.fetch(f+'?v=3')).text()]);
  return makeGame(html,scripts,storage,hash);
}
try{
  await cp(root,site,{recursive:true,filter:src=>!/(?:^|\/)(\.git|node_modules|_site)(?:\/|$)/.test(src)});
  assert.equal(run('--check').status,0);const src=(await read('sw.js')).toString(),manifest=swManifest(src);const old=makeWorker(src);
  assert.equal((await read('CNAME')).toString().trim(),'christmas.cruisinwithclint.com');
  await old.fire('install');await old.fire('activate');assert(old.flags.claimed);const originalCache=(await caches.keys())[0];await caches.open('unrelated');
  let readiness;await old.fire('message',{data:{type:'CHECK_OFFLINE'},ports:[{postMessage:v=>readiness=v}]});assert.equal(readiness.ready,true);
  ok(`Successful simulated online install: ${Object.keys(manifest).length} verified assets, ready signal, original QR domain`);
  const storage=new Map();let game=await loadGame(old,storage);
  const model=game.model,{hunts,passcode,base,penalty,floor,rescue}=model;
  const answer=q=>q.choices[q.right];
  const contains=(actual,...words)=>assert(actual.toLowerCase().includes(words.join(' ').toLowerCase()),actual);
  const [kids,bonus]=hunts.kids.rounds,[kidWord,bonusWord]=hunts.kids.letters;
  const teens=hunts.teen.rounds[0],riddles=hunts.adult.rounds[0];
  const stake=(score,max,reward)=>{contains(game.ids.score.textContent,score+' / '+max);contains(game.ids.score.textContent,reward+' '+(reward===1?'star':'stars')+' at stake')};
  game.click('kids');game.click('hint');contains(game.ids.message.textContent,kids[0].hint);game.choose(answer(kids[0]));
  const kidSaved=game.get('kids');
  online=false;game=await loadGame(old,storage,'#kids');assert.deepEqual(game.get('kids'),kidSaved);
  if(kids.length>1){assert.equal(kidSaved.index,1);assert(game.ids.count.textContent.endsWith('2 of '+kids.length))}
  for(const [path,expected] of Object.entries(manifest)){const r=await old.fetch(path+'?v=3');assert.equal(digest(Buffer.from(await r.arrayBuffer())),expected,path)}
  assert.equal(await old.fetch('unrelated-route','navigate'),undefined);
  assert.equal(await (await old.fetch('index.html?qr=test','navigate')).text(),await(await old.fetch('/','navigate')).text());
  ok('Connection loss and simulated reload restore progress; all cached asset bytes and query aliases match; unrelated routes untouched');
  for(const q of kids.slice(1))game.choose(answer(q));contains(game.ids.finalTitle.textContent,kidWord);game.click('bonus');
  for(const q of bonus)game.choose(answer(q));contains(game.ids.finalTitle.textContent,kidWord,bonusWord);assert(game.get('kids').done);ok('All kids and bonus clues complete offline');
  game.click('back');game.click('teen');const teenMax=base*teens.length;
  stake(0,teenMax,base);game.click('hint');stake(0,teenMax,Math.max(floor,base-penalty));
  game.ids.choices.children.find(b=>b.textContent===teens[0].choices.find((_,i)=>i!==teens[0].right)).click();
  const first=Math.max(floor,base-2*penalty);stake(0,teenMax,first);
  for(const q of teens)game.choose(answer(q));
  const teenScore=first+base*(teens.length-1);assert.equal(game.get('teen').stars,teenScore);
  contains(game.ids.finalTitle.textContent,hunts.teen.letters[0]);ok('All teen clues; hint + incorrect answer deductions; '+teenScore+'/'+teenMax+' stars offline');
  game.click('back');game.click('adult');const aliasIndex=riddles.findIndex(q=>q.aliases.length);
  const rescueIndex=riddles.findIndex((_,i)=>i!==aliasIndex);
  let score=0;const adultMax=base*(riddles.length+1);
  for(const [i,q] of riddles.entries()){
    stake(score,adultMax,base);
    if(i===rescueIndex){game.click('hint');stake(score,adultMax,Math.max(floor,base-penalty));game.click('rescue');stake(score,adultMax,rescue);game.choose(answer(q));score+=rescue}
    else{game.type(i===aliasIndex?q.aliases[0]:q.answer);score+=base}
    assert.equal(game.get('adult').stars,score);
  }
  let prefix='';
  if(passcode.length>=3){game.letter(passcode[0]);game.letter(passcode[1]);game.click('undo');prefix=passcode[0]}
  else if(passcode.length===2){game.letter(passcode[0]);game.click('undo')}
  const adultSaved=game.get('adult');assert.equal(adultSaved.word,prefix);
  game=await loadGame(old,storage,'#adult');assert.deepEqual(game.get('adult'),adultSaved);
  for(const l of passcode.slice(prefix.length))game.letter(l);
  contains(game.ids.finalTitle.textContent,passcode);assert.equal(game.get('adult').stars,score+base);
  ok('All adult riddles, aliases, rescue, final word, undo and reload; '+(score+base)+'/'+adultMax+' stars offline');
  game.echoEnd.click();for(let round=1;round<=5;round++){game.observed.length=0;game.click('echoGo');game.advance();const pattern=game.observed.slice();assert.equal(pattern.length,round+1);for(const i of pattern)game.pads[i].click()};assert.equal(game.ids.echoLevel.textContent,'All five rounds complete');ok('Original Yeti Says engine: all five rounds complete offline in simulated DOM/timer environment');
  assert.deepEqual(analyticsCalls.map(([kind,run])=>kind+':'+run.game),['start:kids','finish:kids','start:kids-bonus','finish:kids-bonus','start:teen','finish:teen','start:adult','finish:adult','start:yeti-says','finish:yeti-says']);
  assert.equal(analyticsCalls[5][2],teenScore);assert.equal(analyticsCalls[5][3],teenMax);
  assert.equal(analyticsCalls[7][2],score+base);assert.equal(analyticsCalls[7][3],adultMax);
  ok('Analytics hooks count each fresh hunt, bonus and Yeti Says once across simulated offline reloads; scores use authored maxima');
  const saved=new Map(storage);online=true;
  const html=(await read('index.html')).toString();const originalTitle=html.match(/<title>(.*?)<\/title>/s)[1];await writeFile(join(site,'index.html'),html.replace(/<title>.*?<\/title>/s,'<title>Offline design update</title>'));assert.notEqual(run('--check').status,0);await writeFile(join(site,'seasonal-test.svg'),'<svg xmlns="http://www.w3.org/2000/svg"/>');assert.equal(run().status,0);const newSource=(await read('sw.js')).toString();assert.notEqual(src,newSource);const newManifest=swManifest(newSource);assert(newManifest['seasonal-test.svg']);
  const corruptPath=decodeURIComponent(Object.keys(manifest).find(p=>p.endsWith('.svg')));const red=await read(corruptPath);await writeFile(join(site,corruptPath),Buffer.concat([red,Buffer.from('stale')]));const broken=makeWorker(newSource);await assert.rejects(broken.fire('install'),/Release mismatch/);assert.deepEqual(await caches.keys(),[originalCache,'unrelated']);online=false;assert((await(await old.fetch('/','navigate')).text()).includes('<title>'+originalTitle+'</title>'));ok('Stale manifest check fails; corrupt candidate is rejected atomically; existing release remains available offline');
  await writeFile(join(site,corruptPath),red);online=true;assert.equal(run('--check').status,0);const updated=makeWorker(newSource);await updated.fire('install');assert.equal(updated.flags.skipped,false);assert.equal((await caches.keys()).length,3);
  clients.push({id:'two',url:origin,postMessage(){}});await updated.fire('message',{data:{type:'ACTIVATE_UPDATE'},source:clients[0]});assert.equal(updated.flags.skipped,false);assert.equal(clients[0].message.type,'UPDATE_BLOCKED');clients.pop();await updated.fire('message',{data:{type:'ACTIVATE_UPDATE'},source:clients[0]});assert(updated.flags.skipped);await updated.fire('activate');assert.equal((await caches.keys()).length,2);assert((await caches.keys()).includes('unrelated'));assert(!(await caches.keys()).includes(originalCache));
  online=false;assert((await(await updated.fetch('/','navigate')).text()).includes('<title>Offline design update</title>'));for(const [path,expected] of Object.entries(newManifest))assert.equal(digest(Buffer.from(await(await updated.fetch(path)).arrayBuffer())),expected);assert.deepEqual(storage,saved);game=await loadGame(updated,storage,'#adult');contains(game.ids.finalTitle.textContent,passcode);ok('New release waits, protects other tabs, activates on explicit request, clears only old hunt cache; new asset and prior progress available offline');
  console.log(`\n${count} simulated integration test groups passed.`);
}finally{await rm(temp,{recursive:true,force:true})}
