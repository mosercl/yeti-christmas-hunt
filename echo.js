'use strict';
(()=>{
  const box=el('echo'), pads=[...box.querySelectorAll('.pads button')];
  const cue=el('echoCue'), level=el('echoLevel'), go=el('echoGo');
  let pattern=[], timers=[], at=0, active=false, round=1, analyticsRun=null;
  function later(fn,ms){timers.push(setTimeout(fn,ms))}
  function clear(){
    timers.forEach(clearTimeout);timers=[];
    pads.forEach(b=>b.classList.remove('on'));
    active=false;silence();
  }
  function prompt(text,label,action){
    active=false;
    pads.forEach(b=>b.disabled=true);
    cue.textContent=text;
    go.hidden=false;go.textContent=label;go.onclick=action;
  }
  function blink(i,ms){
    pads[i].classList.add('on');chime([0,2,4,5][i]);
    later(()=>pads[i].classList.remove('on'),ms);
  }
  function watch(){
    clear();at=0;
    go.hidden=true;pads.forEach(b=>b.disabled=true);
    level.textContent='Round '+round+' of 5';
    cue.textContent='Watch the lights…';
    pattern.forEach((n,i)=>later(()=>{
      blink(n,530);
      cue.textContent='Watch · '+(n+1);
    },500+i*820));
    later(()=>{
      cue.textContent='Your turn! Repeat all '+pattern.length+' lights.';
      pads.forEach(b=>b.disabled=false);active=true;
      go.hidden=false;go.onclick=watch;go.textContent='See it again';
    },500+pattern.length*820);
  }
  function addNote(){
    let n=Math.floor(Math.random()*4);
    if(n===pattern[pattern.length-1])n=(n+1+Math.floor(Math.random()*3))%4;
    pattern.push(n);
  }
  function start(){analyticsRun=window.HuntAnalytics?.start('yeti-says');round=1;pattern=[];addNote();addNote();watch()}
  pads.forEach((b,i)=>b.onclick=()=>{
    if(!active)return;
    blink(i,230);
    if(i!==pattern[at]){
      prompt('Almost! Let’s try the same pattern again.','Replay this round',watch);
      return;
    }
    at++;
    if(at<pattern.length){cue.textContent=at+' of '+pattern.length+' · Keep going!';return}
    if(round===5){
      window.HuntAnalytics?.finish(analyticsRun);analyticsRun=null;
      level.textContent='All five rounds complete';
      prompt('You matched all six lights! The yeti takes a bow.','Play again',start);
      [0,1,2,3].forEach((n,i)=>later(()=>blink(n,460),300+i*160));
    }else{
      round++;addNote();
      prompt('You got it! I’ll add one more light.','Start round '+round,watch);
    }
  });
  document.querySelectorAll('.echoButton').forEach(b=>b.onclick=()=>{
    stopReading();clear();
    level.textContent='Bonus game';
    prompt('Watch the lights, then tap them in the same order. Try all five rounds at your own pace.','Start round 1',start);
    box.showModal();
  });
  box.addEventListener('close',clear);
  document.addEventListener('visibilitychange',()=>{
    if(document.hidden&&box.open&&!go.hidden&&!active)return;
    if(document.hidden&&box.open){
      clear();prompt('Paused. Watch the pattern when you’re ready.','Replay this round',watch);
    }
  });
})();
