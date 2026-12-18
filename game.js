'use strict';
const el=id=>document.getElementById(id);
const tones=[523.25,587.33,659.25,698.46,783.99,880,987.77,1046.5];
const colors=['#ff9686','#70e6c1','#ffcf53','#9edafa','#fea0b8','#ffd766'];
const key='secret-name-winter-26-v3:';

function load(k){
  try{return JSON.parse(localStorage.getItem(k))}catch{return null}
}
function save(k,v){
  try{localStorage.setItem(k,JSON.stringify(v))}catch{
    el('storageNote').textContent='Your browser blocks storage. Keep this page open to keep your progress.';
  }
}
const fresh=(level=0)=>({level,index:0,solved:false,done:false,stars:0,cost:0,misses:[],hint:false,help:false,lock:false,word:'',order:[]});
const old=load('secret-name-winter-26-v2');
function restore(id){
  const s=load(key+id) || (id==='kids' && old);
  if(!s || !Number.isInteger(s.level)||!Number.isInteger(s.index)||
    !hunts[id].rounds[s.level]?.[s.index]) return fresh();
  const p={...fresh(),...s};
  if(p.lock && id!=='adult')return fresh();
  if(typeof p.word!=='string'|| !/^[GIELSH]{0,6}$/.test(p.word))p.word='';
  return p;
}
const progress={kids:restore('kids'),teen:restore('teen'),adult:restore('adult')};
const stats={teen:0,adult:0,unlocked:!!(progress.kids.level||progress.kids.done),...load(key+'stats')};
let mode='', state=null, sounds=load(key+'audio')??!!old?.sounds;
let ctx, speaking, playing=false, schedule=[], ringing=[];
const round=()=>hunts[mode].rounds[state.level];
const current=()=>round()[state.index];
const letters=()=>hunts[mode].letters[state.level];
const maximum=()=>3*(round().length+Number(mode==='adult'));
const reward=()=>Math.max(1,3-state.cost);
const onLock=()=>mode==='adult' && state.lock && !state.done;
function keep(){
  if(mode)save(key+mode,state);
}
function markFinished(){
  stats.unlocked=true;
  if(mode!=='kids')stats[mode]=Math.max(stats[mode],state.stars);
  save(key+'stats',stats);
}
function twinkle(){
  let fragment=document.createDocumentFragment();
  for(let i=0;i<70;i++){
    let dot=document.createElement('i'), size=1+Math.random()*3.7;
    dot.style.cssText='left:'+Math.random()*110+'%;height:'+size+'px;width:'+size+'px;--alpha:'+(0.14+Math.random()*.53)+';animation-duration:'+(10+Math.random()*28)+'s;animation-delay:'+(-Math.random()*30)+'s';
    fragment.append(dot);
  }
  document.querySelector('.snow').append(fragment);
}
function celebrate(){
  const box=document.querySelector('.intro');
  box.classList.remove('bounce');void box.offsetWidth;box.classList.add('bounce');
  if (matchMedia('(prefers-reduced-motion: reduce)').matches)return;
  const rect=el('bulbs').getBoundingClientRect();
  for(let n=0;n<(state?.done?35:12);n++){
    const spark=document.createElement('span');
    spark.ariaHidden='true';spark.className='spark';spark.textContent=n%2?'✦':'✶';
    spark.style.cssText='color:'+colors[n%6]+';top:'+(rect.top+rect.height*.6)+'px;left:'+(rect.left+rect.width/2)+'px;--x:'+(Math.random()-.5)*rect.width*1.6+'px;--y:'+(-50-Math.random()*240)+'px';
    document.body.append(spark);setTimeout(()=>spark.remove(),1400);
  }
}
function setSound(enable){
  sounds=enable;
  el('audio').setAttribute('aria-pressed',String(sounds));
  el('audio').title=sounds?'Mute game sounds':'Turn on game sounds';
  el('audio').querySelector('use').setAttribute('href',sounds?'#sound':'#mute');
  save(key+'audio',sounds);
}
function initSound(){
  try{
    if(!ctx)ctx=new (window.AudioContext||window.webkitAudioContext)();
    if(ctx.state==='suspended'||ctx.state==='interrupted')ctx.resume().catch(()=>{});
    return true;
  }catch{return false}
}
function chime(i,delay=0){
  if(!sounds||!initSound())return;
  const t=ctx.currentTime+delay;
  for(const [s,amp,length] of [[1,.14,.95],[2,.035,.55],[3.01,.011,.3]]){
    const note=ctx.createOscillator(), volume=ctx.createGain();
    note.frequency.value=tones[i]*s;note.type='sine';
    volume.gain.setValueAtTime(.0001,t);
    volume.gain.exponentialRampToValueAtTime(amp,t+.009);
    volume.gain.exponentialRampToValueAtTime(.0001,t+length);
    note.connect(volume).connect(ctx.destination);note.start(t);note.stop(t+length+.05);
    ringing.push(note);
    note.onended=()=>{ringing=ringing.filter(n=>n!==note);note.disconnect();volume.disconnect()};
  }
}
function hit(i){
  const bulb=el('bulbs').children[i]; if(!bulb)return;
  bulb.classList.remove('hit');void bulb.offsetWidth;bulb.classList.add('hit');
  setTimeout(()=>bulb.classList.remove('hit'),330);
}
function silence(){
  schedule.forEach(clearTimeout);schedule=[];
  for(const n of ringing){try{n.stop()}catch{}}
  ringing=[];playing=false;el('song').textContent=mode==='kids'&&!state.level?'Play my tune':'Play Jingle Bells';
}
function song(){
  if(playing){silence();return}
  stopReading();silence();setSound(true);initSound();
  const notes=[[2,1],[2,1],[2,2],[2,1],[2,1],[2,2],[2,1],[4,1],[0,1.5],[1,.5],[2,4],[3,1],[3,1],[3,1.5],[3,.5],[3,1],[2,1],[2,1],[2,.5],[2,.5],[2,1],[1,1],[1,1],[2,1],[1,2],[4,2],
               [2,1],[2,1],[2,2],[2,1],[2,1],[2,2],[2,1],[4,1],[0,1.5],[1,.5],[2,4],[3,1],[3,1],[3,1.5],[3,.5],[3,1],[2,1],[2,1],[2,.5],[2,.5],[4,1],[4,1],[3,1],[1,1],[0,4]];
  playing=true;el('song').textContent='Stop music';
  let at=.09;
  for(const [i,d] of notes){chime(i,at);schedule.push(setTimeout(()=>hit(i),at*1000));at+=d*.225}
  schedule.push(setTimeout(()=>{silence();celebrate()},at*1000+180));
}
function revealBulbs(){
  const arr=!mode?'✦✦✦✦✦✦':mode==='adult' && state.done ? passcode : letters();
  const amount=!mode||state.done||onLock()?arr.length:state.index+Number(state.solved);
  el('bulbs').classList.toggle('eight',arr.length>6);
  el('bulbs').setAttribute('aria-label',mode?'Secret letters':'Musical lights');
  el('bulbs').replaceChildren();
  for(let n=0;n<arr.length;n++){
    const lit=n<amount, b=document.createElement('button');
    b.className='bulb'+(lit?' lit':'');b.type='button';b.disabled=!lit;
    b.style.setProperty('--light',colors[n%colors.length]);
    b.style.setProperty('--drop',Math.round(8+130*(.05+.90*(n+.5)/arr.length)*(1-.05-.90*(n+.5)/arr.length))+'px');
    b.setAttribute('aria-label',lit?(mode?arr[n]:'Light '+(n+1))+', play a note':'Hidden letter '+(n+1));
    b.innerHTML='<svg viewBox="0 0 64 70" aria-hidden="true"><path d="M32 -3V9" stroke="#214d52" stroke-width="5"/><rect x="22" y="5" width="20" height="15" rx="4" fill="#1c5554"/><path d="M25 9H39M25 14H39" stroke="#6ea49c" stroke-width="2" stroke-linecap="round"/><circle class="glass" cx="32" cy="41" r="24"/><path d="M15 36Q17 29 23 27" fill="none" stroke="white" stroke-linecap="round" stroke-width="4"/></svg><b>'+(lit?arr[n]:'?')+'</b>';
    if(lit)b.onclick=()=>{stopReading();silence();setSound(true);chime(n);hit(n)};
    el('bulbs').append(b);
  }
}
function msg(text){el('message').hidden=!text;el('message').textContent=text}
function stopReading(){
  if(speaking){speaking=null;window.speechSynthesis.cancel()}
  el('read').querySelector('span').textContent='Read aloud';
}
function tell(){
  if(!window.speechSynthesis)return;
  if(speaking){stopReading();return}
  silence();
  const choices=[...el('choices').children].map(b=>b.textContent).join(', or ');
  const extra=onLock()?'Choose from '+letters().split('').join(', ')+'.':choices;
  const u=new SpeechSynthesisUtterance(el('clue').textContent+' '+extra+' '+el('message').textContent);
  u.lang='en-US';u.rate=.92;speaking=u;
  el('read').querySelector('span').textContent='Stop reading';
  u.onend=u.onerror=event=>{
    if(speaking===u){
      speaking=null;
      el('read').querySelector('span').textContent='Read aloud';
      if(event.type==='error')msg('Read aloud is unavailable on this device.');
    }
  };
  window.speechSynthesis.speak(u);
}
function focusOn(id){
  const node=el(id);
  node.focus({preventScroll:true});
  const rect=node.getBoundingClientRect();
  if(rect.top<0||rect.bottom>innerHeight)node.scrollIntoView({block:'nearest'});
}
function showHome(){
  el('tag').textContent='Find my clues in the Christmas lights!';
  for(const id of Object.keys(hunts)){
    const p=progress[id], badge=el(id).querySelector('small');
    const found=p.index+Number(p.solved);
    const total=hunts[id].rounds[p.level].length;
    if(p.done)badge.textContent=id==='kids'?(p.level?'All 11 found!':'6 found · Try the bonus'):'Finished · Best '+stats[id]+' / '+(id==='teen'?24:21)+' stars';
    else if(p.lock)badge.textContent='Resume the final puzzle';
    else if(found||p.level||p.hint||p.cost)badge.textContent='Resume '+(p.level?'bonus ':'')+'· '+found+' of '+total+' found';
    else badge.textContent='';
  }
  document.querySelector('#home .echoButton').hidden=!stats.unlocked;
}
function finishScreen(){
  const kid=mode==='kids', bonus=!!state.level;
  el('bonus').hidden=!kid||bonus;
  el('song').textContent=kid&&!bonus?'Play my tune':'Play Jingle Bells';
  const step=document.querySelector('#ending .step');
  const text=kid?(bonus?'All 11 found!':'All six found!'):state.stars+' of '+maximum()+' stars';
  step.replaceChildren(step.firstElementChild,text,step.lastElementChild);
  el('tag').textContent=kid?(bonus?'You found my whole name!':'You found my first name!'):mode==='teen'?'You spotted all eight details!':'You cracked my secret code!';
  el('finalTitle').textContent=kid?(bonus?'Jingle Bells!':'Hi, I’m Jingle!'):mode==='teen'?'Snowball!':'Sleigh!';
  el('badge').src=''+(kid?(bonus?'bell':'yeti'):mode==='teen'?'detective':'lock')+'.svg';
  el('award').textContent=kid?(bonus?'Yeti’s best friend':'Name finder'):mode==='teen'?'Snowball detective':'Code breaker';
  const best=state.stars===maximum()?'Perfect score!':state.stars===stats[mode]?'Personal best!':'Your best is '+stats[mode]+' stars.';
  document.querySelector('#ending p').textContent=kid?
    (bonus?'Give the giant yeti a wave! Tap the bulbs to make a tune or try my musical memory game.':'Ready to find my last name? Follow the bonus clues back from the elf. You’ve also unlocked Yeti Says!'):
    best+' '+(mode==='teen'?'You spotted all eight pairs of clues.':'You unlocked Santa’s getaway ride.')+' Try Yeti Says for a musical challenge.';
  el('again').textContent=kid?'Play again':'Try for a new score';
}
function showScore(){
  const scoring=mode!=='kids';
  el('score').hidden=!scoring;
  if(!scoring)return;
  el('score').textContent='★ '+state.stars+' / '+maximum()+'  ·  '+(state.solved?'Earned '+reward()+' this clue':reward()+' '+(reward()===1?'star':'stars')+' at stake');
  el('hint').textContent=state.hint?'Hint shown':reward()>1?'Hint (−1)':'Hint';
  el('hint').disabled=state.hint;
}
function shuffled(length){
  const order=Array.from({length},(_,i)=>i);
  for(let i=length-1;i>0;i--){
    const j=Math.floor(Math.random()*(i+1));
    [order[i],order[j]]=[order[j],order[i]];
  }
  return order;
}
function showChoices(){
  const q=current(), list=el('choices');
  list.replaceChildren();
  if(onLock()||mode==='adult'&&(!state.help||state.solved))return;
  if(!state.order.length)state.order=mode==='kids'?[0,1,2]:shuffled(q.choices.length);
  state.order.forEach(i=>{
    const answer=q.choices[i], b=document.createElement('button');
    b.className='option'; b.type='button';
    const label=document.createElement('span');
    label.textContent=answer;
    if(mode==='kids'){
      const img=document.createElement('img');img.src=''+q.icons[i]+'.svg';img.alt='';b.append(img);
      if(/^\d+$/.test(answer))label.className='numText';
    }
    const mark=document.createElement('span');mark.className='mark';mark.ariaHidden='true';
    b.append(label,mark);
    if(state.solved){
      b.setAttribute('aria-disabled','true');b.tabIndex=-1;
      if(i===q.right){b.classList.add('right');b.setAttribute('aria-label',answer+', correct')}
    }else if(state.misses.includes(i)){
      b.classList.add('wrong');b.disabled=true;b.setAttribute('aria-label',answer+', incorrect');
    }
    b.onclick=()=>{
      if(state.solved||b.disabled)return;
      stopReading();silence();
      if(i===q.right){winClue();return}
      state.misses.push(i);
      state.cost++;
      showScore();showChoices();keep();
      msg(mode==='kids'?'Try again! '+q.hint:'Take another look. '+(state.hint?q.hint:'You can try again.'));
    };
    list.appendChild(b);
  });
}
function winClue(){
  if(state.solved||state.done)return;
  stopReading();silence();
  if(mode!=='kids')state.stars+=reward();
  state.solved=true;
  if(onLock()){finish();return}
  render();hit(state.index);chime(state.index);celebrate();
  focusOn('next');
}
function finish(){
  state.done=true;window.HuntAnalytics?.finish(state.analyticsRun,mode==='kids'?null:state.stars,mode==='kids'?null:maximum());markFinished();render();focusOn('finalTitle');celebrate();
  if(sounds)song();
}
function result(){
  const q=current(), letter=letters()[state.index];
  if(mode==='adult'){
    const first=q.answer.slice(0,q.take),last=q.answer.slice(q.take+1);
    const mark=document.createElement('strong');mark.textContent=letter;
    el('earned').replaceChildren(first,mark,last);
    msg('You banked the letter '+letter+' for the final puzzle.');
  }else if(mode==='teen')msg(q.fact+' You earned '+letter+'!');
  else msg('You found the letter '+letter+'!');
  el('next').textContent=state.index<round().length-1?'Next clue':mode==='adult'?'Unlock the word puzzle':mode==='teen'?'See my score':state.level?'Reveal my full name':'Reveal my name';
}
function normalized(value){
  return value.toLowerCase().normalize('NFD').replace(/[^a-z0-9 ]/g,'').trim().replace(/ +/g,' ').replace(/^(?:(?:the |a |an |some )?(?:pair of )?)/,'').replaceAll(' ','');
}
// Tolerate one slipped key (including swapped letters) on longer words.
function matches(value,target){
  if(value===target)return true;
  if(target.length<6||Math.abs(target.length-value.length)>1)return false;
  let i=0;
  while(value[i]===target[i])i++;
  if(target.length!==value.length)return target.length>value.length?
    target.slice(i+1)===value.slice(i):target.slice(i)===value.slice(i+1);
  return target.slice(i+1)===value.slice(i+1)||
    target[i]===value[i+1]&&target[i+1]===value[i]&&target.slice(i+2)===value.slice(i+2);
}
el('solve').onsubmit=e=>{
  e.preventDefault();
  if(mode!=='adult'||state.done||state.solved||state.help||state.lock)return;
  stopReading();silence();
  const q=current(), value=normalized(el('answer').value);
  if(!value){msg('Enter an answer or try a hint.');return}
  if([q.answer,...q.aliases].some(a=>matches(value,normalized(a)))){
    el('answer').blur();winClue();return;
  }
  state.cost++;keep();showScore();
  msg(state.hint?'Try again. '+q.hint:'Try another answer or ask for a hint.');
  el('answer').select();
};
function drawLock(){
  const tiles=el('tiles'), slots=el('slots'), word=state.word;
  slots.replaceChildren();tiles.replaceChildren();
  slots.setAttribute('aria-label','Your word: '+(word.split('').join(' ')||'empty'));
  for(const letter of word.padEnd(6,'·')){
    const slot=document.createElement('span');slot.textContent=letter;slots.append(slot);
  }
  for(const letter of letters()){
    const b=document.createElement('button');b.textContent=letter;b.type='button';b.disabled=word.includes(letter);
    b.onclick=()=>{
      if(state.solved||state.word.includes(letter))return;
      stopReading();silence();
      state.word+=letter;
      if(state.word===passcode){winClue();return}
      if(state.word.length===6){
        state.cost++;showScore();
        const prefix=[...state.word].findIndex((ch,i)=>ch!==passcode[i]);
        state.word=state.word.slice(0,prefix);
        msg(prefix?'Almost! I kept the first '+prefix+' in place. Try the rest again.':'Try again. '+(state.hint?'Start with S, then L.':'Tap the letters in a different order.'));
      }else{
        chime(letters().indexOf(letter));
        msg(state.hint?hintText():'');
      }
      keep();drawLock();
    };
    tiles.append(b);
  }
  el('undo').disabled=!word;
}
el('undo').onclick=()=>{
  state.word=state.word.slice(0,-1);keep();drawLock();msg(state.hint?'The first two letters are S and L.':'');
};
function hintText(){
  return onLock()?'The first two letters are S and L. Think of Santa’s ride.':current().hint;
}
function render(){
  document.body.dataset.mode=mode||'home';
  el('home').hidden=!!mode;
  el('quiz').hidden=!mode||state.done;
  el('ending').hidden=!mode||!state.done;
  el('back').hidden=!mode;
  el('startOver').hidden=!mode;
  revealBulbs();
  if(!mode){showHome();return}
  if(state.done){finishScreen();keep();return}
  const q=current(), kid=mode==='kids', adult=mode==='adult', lock=onLock();
  el('tag').textContent=kid?(state.level?'Spot five more to find my last name!':'Spot six decorations to spell my name!'):
    adult?(lock?'Tap the letters to spell your answer.':'Solve six riddles to unlock my secret word.'):'Compare the clues. Can you earn all 24 stars?';
  el('clue').textContent=lock?finalRiddle:q.riddle;
  el('count').textContent=lock?'Final puzzle':(state.level?'Bonus ':kid?'Clue ':adult?'Adults · ':'Teens · ')+(state.index+1)+' of '+round().length;
  el('lock').hidden=!lock;
  el('answer').value='';
  el('earned').hidden=!adult||!state.solved;
  el('solve').hidden=!adult||state.solved||lock||state.help;
  el('rescue').hidden=!adult||lock||state.help||!state.hint;
  el('choices').hidden=lock||adult&&(!state.help||state.solved);
  el('next').hidden=!state.solved;
  el('hint').disabled=false;
  el('hint').hidden=adult&&state.hint&&!lock;
  el('hint').innerHTML='<svg class="line"><use href="#idea"/></svg>Hint';
  document.querySelector('.assist').hidden=state.solved;
  msg(state.hint?hintText():'');
  showScore();showChoices();
  if(state.solved)result();
  else if(lock)drawLock();
  keep();
}
function begin(id,focus=true){
  stopReading();silence();
  mode=Object.hasOwn(hunts,id)?id:'';
  state=progress[mode]||null;
  // Only fresh attempts, never historical completions or partially played hunts.
  if(state&&!state.analyticsRun&&!state.done&&!state.index&&!state.solved&&!state.lock&&!state.hint&&!state.cost){
    const run=window.HuntAnalytics?.start(mode==='kids'&&state.level?'kids-bonus':mode);
    if(run)state.analyticsRun=run;
  }
  render();
  if(focus)focusOn(!mode?'pick':state.done?'finalTitle':'clue');
  window.scrollTo(0,0);
}
function restart(level=0){
  progress[mode]=fresh(level);begin(mode);
}
el('next').onclick=()=>{
  if(!state.solved||state.done)return;
  stopReading();silence();
  const last=state.index===round().length-1;
  if(last&&mode!=='adult'){finish();return}
  const {index,level,stars}=state;
  Object.assign(state,fresh(level),{index:last?index:index+1,stars,lock:last});
  render();focusOn('clue');window.scrollTo(0,0);
};
el('read').hidden=!(window.speechSynthesis&&window.SpeechSynthesisUtterance);
el('read').onclick=tell;
el('hint').onclick=()=>{
  stopReading();
  if(!state.hint && mode!=='kids')state.cost++;
  state.hint=true;
  if(mode==='adult'&&!onLock()){el('rescue').hidden=false;el('hint').hidden=true}
  keep();showScore();msg(hintText());
};
el('rescue').onclick=()=>{
  stopReading();
  state.help=true;state.cost=2;render();msg('Pick an answer for 1 star. '+hintText());
};
el('audio').onclick=()=>{stopReading();silence();setSound(!sounds);if(sounds)chime(2)};
el('how').onclick=()=>{stopReading();silence();el('rules').showModal()};
el('startOver').onclick=()=>{el('rules').close();el('reset').showModal()};
el('confirm').onclick=()=>{el('reset').close();restart()};
el('again').onclick=()=>restart();
el('bonus').onclick=()=>restart(1);
el('song').onclick=song;
function navigate(id){
  history.pushState(null,'',location.pathname+location.search+(id?'#'+id:''));
  begin(id);
}
el('back').onclick=()=>navigate('');
document.querySelectorAll('.route').forEach(b=>b.onclick=()=>navigate(b.dataset.route));
window.addEventListener('popstate',()=>{
  document.querySelectorAll('dialog[open]').forEach(d=>d.close());
  begin(location.hash.slice(1));
});
document.addEventListener('visibilitychange',()=>{if(document.hidden){stopReading();silence()}});
twinkle();setSound(sounds);begin(location.hash.slice(1),false);
