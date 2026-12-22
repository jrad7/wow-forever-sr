'use strict';
const $=id=>document.getElementById(id);
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const ago=ts=>{if(!ts)return '?';const m=Math.round((Date.now()/1000-ts)/60);return m<60?`${m}m ago`:m<1440?`${Math.round(m/60)}h ago`:`${Math.round(m/1440)}d ago`};
const pct=x=>x>0&&x<.01?'<1%':(x>0&&x<.1?(x*100).toFixed(1).replace(/\.0$/,''):Math.round(x*100))+'%';
const whItem=(id,name,q)=>`<a class="q${+q||''}" href="https://www.wowhead.com/forever/item=${+id}" target="_blank" rel="noopener">${esc(name)}</a>`;
const num=(v,d)=>{v=parseFloat(v);return isNaN(v)?d:v};
const SR_LINK_MAX=1200;   // Discord cuts messages at 2000 characters

let saved={}; try{saved=JSON.parse(localStorage.sr||'{}')}catch{}
// Only who you are is remembered. Raid settings always start from what the raid leader published.
const S={who:saved.who||'',other:!!saved.other,specs:saved.specs||{},builds:saved.builds||{},raid:'barrow',kills:{},srs:2,dup:false,open:3,sr:{}};
let M=null,R=null,busy=false,seq=0,linkMsg='',changed=false;
const key=()=>S.who.trim().toLowerCase();
const raid=()=>M.raids.find(r=>r.key===S.raid)||M.raids[0];
const kill=b=>(S.kills[S.raid]||{})[b.name]??Math.round(b.kill*100);
const save=()=>{try{localStorage.sr=JSON.stringify({who:S.who,other:S.other,specs:S.specs,builds:S.builds})}catch{}};

function usePublished(){
  const g=M.settings; S.kills={}; S.sr={}; S.srs=2; S.dup=false; S.open=3; S.raid=M.raids[0].key; changed=false;
  if(g){S.raid=g.raid;S.kills[g.raid]={...g.kills};S.srs=g.srs;S.dup=g.allow_dup;S.open=g.open_rollers;S.sr[g.raid]=g.sr_text}
}
// Raid settings travel in the part of the link after '#', which browsers never send to the server.
function readLink(){
  const q=new URLSearchParams(location.hash.slice(1)), r=M.raids.find(x=>x.key===q.get('raid'));
  if(!r) return;
  S.raid=r.key; changed=true;
  const k=(q.get('kills')||'').split('.');
  if(k.length===r.bosses.length) S.kills[r.key]=Object.fromEntries(r.bosses.map((b,i)=>[b.name,Math.min(100,Math.max(0,num(k[i],0)))]));
  S.srs=Math.min(5,Math.max(1,num(q.get('srs'),2))); S.dup=q.get('stack')==='1'; S.open=Math.min(39,Math.max(0,num(q.get('open'),3)));
  if(q.has('sr')) S.sr[r.key]=q.get('sr');
}
function makeLink(){
  const r=raid(), sr=(S.sr[r.key]||'').trim(), long=encodeURIComponent(sr).length>SR_LINK_MAX;
  const q=new URLSearchParams({raid:r.key,kills:r.bosses.map(kill).join('.'),srs:S.srs,open:S.open});
  if(S.dup) q.set('stack','1');
  if(sr&&!long) q.set('sr',sr);
  return {url:location.origin+'/#'+q, long};
}

function results(){
  if(busy) return '<p class="muted">Working… the first lookup for a spec fetches item data from Wowhead and can take 10 seconds or so.</p>';
  if(!R) return '<p class="muted">Pick your character above to get suggestions.</p>';
  if(R.error) return `<p class="neg" role="alert">${esc(R.error)}</p>`;
  const P=R, how={sim:"Wowhead's simulated gain",'sim rating':"Wowhead's rating",rating:"Wowhead's rating blended with stats",stats:'stats only'};
  const comp=c=>c.competitors.length?`<span title="${esc(c.competitors.join(', '))}">${c.competitors.length} other${c.competitors.length>1?'s':''}</span>`:'<span class="muted">none</span>';
  let h=`<h2>${P.picks.length?'Reserve':'Nothing worth reserving'} <span class="sub">${esc(P.character.name)} · ${esc(P.specLabel)}${P.build?' ('+esc(P.build)+')':''} · ${esc(P.raidName)} · armory updated ${ago(P.character.updated)}</span></h2>`;
  if(!P.picks.length) h+='<p class="muted">No drop you\'re likely to see is an upgrade. Check the boss chances and spec above.</p>';
  h+=`<div class="picks">${P.picks.map((c,i)=>`<div class="pick"><div class="t">${i+1}. ${whItem(c.id,c.item,c.quality)}${c.reserves>1?` ×${c.reserves}`:''}</div>
    ${c.token?`<div class="muted">Reserve the token: ${whItem(c.dropId,c.token,4)}</div>`:''}
    <p>${esc(c.boss)} · ${c.rating?esc(c.rating)+' on Wowhead':'not rated'} · <b class="pos">+${c.gain}</b> ${esc(P.unit)} over ${esc(c.replaces)}</p>
    <p class="muted">${pct(c.kill)} boss dies × ${pct(c.drop)} drops × ${pct(c.win)} you win = <b>${pct(c.chance)}</b> to get it this week</p>
    ${c.note?`<p class="muted">${esc(c.note[0].toUpperCase()+c.note.slice(1))}.</p>`:''}</div>`).join('')}</div>`;
  if((P.skipped||[]).length) h+=`<div class="card"><h3>Good items left out</h3><ul>${P.skipped.map(s=>`<li><b>${esc(s.item)}</b>: ${esc(s.why)}</li>`).join('')}</ul></div>`;
  if(P.notes.length) h+=`<div class="notes"><ul>${P.notes.map(n=>`<li>${esc(n)}</li>`).join('')}</ul></div>`;
  h+=`<h3>All ranked drops in ${esc(P.raidName)}</h3><div class="tbl"><table><thead><tr><th>Item</th><th class="num" title="Kill × drop × upgrade × improvement in win chance from reserving">SR value</th><th>Slot</th><th>Boss</th><th>Wowhead</th>
    <th class="num" title="In ${esc(P.unit)}">Upgrade</th><th>Replaces</th><th class="num">Boss dies</th><th class="num">Drops</th><th class="num">Reserved by</th><th class="num">Win with SR</th><th class="num">Get it</th></tr></thead><tbody>
    ${P.items.map(c=>`<tr title="${esc(['Upgrade from '+how[c.how],c.note,...c.unvalued.map(u=>'Not counted: '+u)].filter(Boolean).join('\n'))}"><td>${whItem(c.id,c.item,c.quality)}${c.token?' <span class="tag">token</span>':''}</td><td class="num"><b>${c.value.toFixed(2)}</b></td><td>${esc(c.slot)}</td><td>${esc(c.boss)}</td><td>${esc(c.rating||'')}</td>
      <td class="num ${c.gain>0?'pos':'muted'}">${c.gain>0?'+':''}${c.gain}</td><td>${esc(c.replaces)}</td><td class="num">${pct(c.kill)}</td><td class="num">${pct(c.drop)}${c.dropGuess?'<span class="muted" title="No drop data yet; assumed">?</span>':''}</td>
      <td class="num">${comp(c)}</td><td class="num">${pct(c.win)}</td><td class="num">${pct(c.chance)}</td></tr>`).join('')||'<tr><td colspan="12" class="muted">No ranked items drop here for this spec.</td></tr>'}</tbody></table></div>
  ${P.owned.length?`<p class="muted">Already equipped: ${esc(P.owned.join(', '))}</p>`:''}
  <details><summary>Gear used for the comparison</summary><div class="tbl"><table><thead><tr><th>Slot</th><th>Item</th><th>Wowhead</th><th class="num">Value (${esc(P.unit)})</th></tr></thead><tbody>${P.gear.map(g=>`<tr><td>${esc(g.slot)}</td><td>${whItem(g.id,g.item,g.quality)}</td><td>${esc(g.rating||'')}</td><td class="num">${g.value}</td></tr>`).join('')}</tbody></table></div></details>
  <p class="foot">Ratings from <a href="${esc(P.guideUrl)}" target="_blank" rel="noopener">Wowhead's guide</a>. Only equipped gear is compared, as of your last logout; items in your bags or bank aren't seen.
  "?" marks an assumed drop chance. Set bonuses, procs and hit caps aren't modelled, and stat weights are approximate for most specs.</p>`;
  return h;
}

let setupOpen=false;
function summary(){
  const r=raid(), n=r.bosses.filter(b=>kill(b)>=50).length;
  return `${r.name}: expecting ${n===r.bosses.length?'a full clear':n+' of '+r.bosses.length+' bosses'} · ${S.srs} reserve${S.srs===1?'':'s'} each · ${(S.sr[r.key]||'').trim()?'SR list loaded':'no SR list'}`+
    (changed||!M.settings?'':` · set by the raid leader ${ago(M.settings.updated)}`);
}

function render(){
  const r=raid(), P=R&&!R.error?R:null, specs=P?M.specs.filter(s=>s.class===P.character.class):[];
  const opt=(v,t,sel)=>`<option value="${esc(v)}" ${sel?'selected':''}>${esc(t)}</option>`;
  $('app').innerHTML=`<div class="controls">
    <label>Your character<select id="member"><option value="">Choose…</option>${M.members.map(m=>opt(m.name,m.name+(m.class?' · '+m.class[0].toUpperCase()+m.class.slice(1):'')+(m.level&&m.level<60?' ('+m.level+')':''),!S.other&&m.name===S.who)).join('')}
      <option value="*" ${S.other?'selected':''}>Not listed: type a name…</option></select></label>
    ${S.other?`<label>Armory link, or "First Last" (US)<input id="who" autocomplete="off" spellcheck="false" placeholder="First Last" value="${esc(S.who)}"></label>`:''}
    ${specs.length?`<label>Spec<select id="spec">${specs.map(s=>opt(s.key,s.label,s.key===P.spec)).join('')}</select></label>`:''}
    ${P&&P.builds.length?`<label>Build<select id="build">${P.builds.map(b=>opt(b,b,b===P.build)).join('')}</select></label>`:''}
    <button class="primary" id="go">Suggest reserves</button></div>
  <details class="controls block" ${setupOpen||!M.settings?'open':''} id="setup"><summary>${esc(summary())}</summary><div class="row">
    <label>Raid<select id="raid">${M.raids.map(x=>opt(x.key,`${x.name} (${x.size})`,x===r)).join('')}</select></label>
    <label>How far will you get?<select id="far"><option value="">Set by boss below</option><option value="all">Full clear</option>
      ${r.bosses.slice(0,-1).map((b,i)=>`<option value="${i+1}">First ${i+1}: through ${esc(b.name)}</option>`).join('')}<option value="reset">Reset to a rough guess</option></select></label>
    <label>Reserves each<input type="number" id="srs" class="w70" min="1" max="5" value="${S.srs}"></label>
    <label class="chk" title="Your raid lets you put two or more reserves on one item for extra rolls"><input type="checkbox" id="dup" ${S.dup?'checked':''}> Can stack on one item</label>
    <label title="If nobody reserves an item, how many others would roll on it? A reserve is worth less when you'd probably win the item anyway.">Others rolling if unreserved<input type="number" id="open" min="0" max="39" value="${S.open}"></label></div>
    <p class="hint">Chance each boss dies this lockout (%)${r.locked.length?'. The last '+r.locked.length+' bosses need The Watchers reputation, so they start at 0':''}</p>
    <div class="bosses">${r.bosses.map(b=>`<label><input type="number" min="0" max="100" data-boss="${esc(b.name)}" value="${kill(b)}"> ${esc(b.name)}</label>`).join('')}</div>
  <details ${S.sr[r.key]?'open':''}><summary>Current SR list for ${esc(r.name)} (competition)</summary>
    <textarea id="srText" spellcheck="false" placeholder="Paste a softres.it link, its CSV export, or lines like:&#10;Playername - Item name">${esc(S.sr[r.key]||'')}</textarea></details>
  <p><button id="copy">Copy link with these raid settings</button> <span class="hint" id="copied">${esc(linkMsg||'For the raid leader: shares the raid, boss chances and SR list, not your character.')}</span></p></details>
  ${changed&&M.settings?`<p class="hint">You've changed the raid settings, for yourself only. <button id="undo">Use the raid leader's settings</button></p>`:''}
  <div id="results" aria-live="polite">${results()}</div>`;
  bind();
}

async function run(){
  save(); linkMsg='';
  if(!S.who.trim()){R=null;busy=false;return render()}
  const n=++seq,k=key(); busy=true; render();
  let out;
  try{
    const r=await fetch('/api/plan',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({armory:S.who,spec:S.specs[k],build:S.builds[k],
      raid:S.raid,kills:Object.fromEntries(raid().bosses.map(b=>[b.name,kill(b)])),srs:S.srs,allow_dup:S.dup,open_rollers:S.open,sr_text:S.sr[S.raid]||''})});
    out=await r.json(); if(!r.ok&&!out.error) out={error:r.statusText};
  }catch{out={error:"Couldn't reach the server. If it was asleep, give it a minute and try again."}}
  if(n!==seq) return;
  R=out; busy=false; render();
}

function bind(){
  const onAny=(id,f,raidSetting)=>{const e=$(id); if(e) e.onchange=()=>{f(e);if(raidSetting)changed=true;run()}};
  $('setup').ontoggle=e=>{if(e.target===$('setup'))setupOpen=e.target.open};
  $('member').onchange=e=>{const v=e.target.value;S.other=v==='*';S.who=S.other?'':v;run();if(S.other)$('who').focus()};
  if($('undo')) $('undo').onclick=()=>{history.replaceState(null,'','/');usePublished();run()};
  const on=(id,f)=>onAny(id,f,false), set=(id,f)=>onAny(id,f,true);
  on('who',e=>S.who=e.value); on('spec',e=>{S.specs[key()]=e.value;delete S.builds[key()]}); on('build',e=>S.builds[key()]=e.value);
  set('raid',e=>S.raid=e.value); set('srs',e=>S.srs=Math.min(5,Math.max(1,Math.round(num(e.value,2))))); set('dup',e=>S.dup=e.checked);
  set('open',e=>S.open=Math.min(39,Math.max(0,num(e.value,3)))); set('srText',e=>S.sr[S.raid]=e.value);
  const bosses=[...document.querySelectorAll('[data-boss]')], setK=f=>S.kills[S.raid]=Object.fromEntries(bosses.map((b,i)=>[b.dataset.boss,f(b,i)]));
  bosses.forEach(b=>b.onchange=()=>{setK(x=>Math.min(100,Math.max(0,num(x.value,0))));changed=true;run()});
  set('far',e=>{if(e.value==='reset')delete S.kills[S.raid];else if(e.value)setK((b,i)=>e.value==='all'||i<+e.value?95:0)});
  $('go').onclick=()=>{if($('who'))S.who=$('who').value;run()};
  if($('who')) $('who').onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();e.target.blur()}};
  $('copy').onclick=async()=>{
    const l=makeLink(), extra=l.long?' The SR list is too long to fit, so it was left out. Use a softres.it link instead of pasted rows to include it.':'';
    try{await navigator.clipboard.writeText(l.url);linkMsg='Link copied.'+extra}
    catch{location.hash=l.url.split('#')[1];linkMsg='Copy the link from the address bar.'+extra}
    $('copied').textContent=linkMsg;
  };
}

(async()=>{
  try{M=await (await fetch('/api/meta')).json()}catch{$('app').textContent="Couldn't reach the server. Reload in a minute.";return}
  if(M.guild){$('guild').textContent=M.guild;document.title='Soft Reserves · '+M.guild}
  if(!M.members.length) S.other=true;
  else if(S.who&&!S.other&&!M.members.find(m=>m.name===S.who)) S.other=true;
  usePublished(); readLink();
  addEventListener('hashchange',()=>{if(!linkMsg){readLink();run()}});
  run();
})();
