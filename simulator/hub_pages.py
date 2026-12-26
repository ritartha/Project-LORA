"""Control page served by the hub (browser UI only; the node displays are native pygame windows)."""

CONTROL = """<!doctype html><html><head><meta charset="utf-8"><title>LoRa Messenger - Control</title>
<meta name="viewport" content="width=device-width,initial-scale=1"><style>
:root{--card:#242a27;--accent:#a9c5a9;--hi:#dce5d8;--text:#f0f2ed;--text2:#aab3aa;--warn:#d6b76b;--err:#c77d75}
*{box-sizing:border-box}body{margin:0;background:linear-gradient(#5e685f,#2f362f);min-height:100vh;color:var(--text);font-family:Segoe UI,Arial,sans-serif}
.wrap{max-width:1100px;margin:0 auto;padding:20px}
h1{font-size:15px;font-weight:600;letter-spacing:.12em;text-transform:uppercase;margin:0 0 12px;color:var(--hi)}
h2{font-size:12px;letter-spacing:.14em;text-transform:uppercase;color:var(--accent);margin:0 0 10px;display:flex;gap:10px;align-items:center}
.btn{font:inherit;font-size:13px;color:#d4dbd3;background:#59635a;border:1px solid #939e94;border-radius:999px;padding:7px 14px;cursor:pointer}
.btn:hover{background:#657066}.btn.on{background:#5a3b38;border-color:var(--err);color:#f0d6d2}.btn.sage{background:#627a64;border-color:#809882;color:#d5e3d5}
.btn.pri{background:#a6c8a6;border:0;color:#1b221e;font-weight:600}.btn:disabled{opacity:.4;cursor:default}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:16px;margin-top:12px}@media(max-width:860px){.grid{grid-template-columns:1fr}}
.card{background:var(--card);border-radius:16px;padding:16px}.row{display:flex;flex-wrap:wrap;gap:8px;margin:8px 0}
.kv{font-size:12px;color:var(--text2);line-height:1.8}.kv b{color:var(--text);font-weight:600}
.tag{display:inline-block;font-size:11px;border-radius:6px;padding:2px 8px;background:#3a403b;color:var(--text2);text-transform:none;letter-spacing:0}
.tag.sage{background:#627a64;color:#d5e3d5}.tag.warn{border:1px solid var(--warn);color:var(--warn);background:none}
.tag.err{border:1px solid var(--err);color:var(--err);background:none}
input[type=range]{accent-color:var(--accent);width:160px}
#log{background:#181c19;border-radius:12px;padding:10px;height:240px;overflow:auto;font:12px Consolas,monospace}
#log div{white-space:pre-wrap}.WARN{color:var(--warn)}.ERROR{color:var(--err)}.INFO{color:var(--text)}
.note{font-size:12px;color:var(--text2);margin-top:8px}
table{width:100%;border-collapse:collapse;font-size:12px}th{text-align:left;color:var(--accent);font-weight:600;padding:4px 6px;position:sticky;top:0;background:#242a27}
td{padding:3px 6px;border-top:1px solid #30372f;white-space:nowrap}tr.sel td{background:#33403a}tbody tr{cursor:pointer}tbody tr:hover td{background:#2c342e}
#ptable{max-height:250px;overflow:auto;border-radius:10px;background:#1c211e}
#hex{font:12px Consolas,monospace;white-space:pre;background:#181c19;border-radius:10px;padding:10px;margin-top:10px;overflow:auto;min-height:60px}
.h{color:#a9c5a9}.p{color:#f0f2ed}.t{color:#d6b76b}.lost{color:var(--err)}.ok{color:#a9c5a9}
.ctl{display:grid;grid-template-columns:150px 1fr 70px;gap:8px 12px;align-items:center;font-size:13px}.ctl input[type=range]{width:100%}
input[type=text]{font:inherit;font-size:13px;background:#343d36;color:var(--text);border:1px solid #4a554c;border-radius:8px;padding:5px 8px;width:92px}
.gps{border-top:1px solid #30372f;margin-top:10px;padding-top:6px}
select{font:inherit;font-size:13px;background:#343d36;color:var(--text);border:1px solid #4a554c;border-radius:8px;padding:5px 8px}
</style></head><body><div class="wrap">
<h1>ESP32 LoRa GPS Messenger &middot; Simulator controller <span class="tag">Phase 3</span></h1>
<div class="note" style="margin:0 0 10px">The two handheld displays are native 320&times;240 pygame windows. This page only controls them.</div>
<div class="row" id="globals"></div><div class="grid" id="nodes"></div>
<div class="card" style="margin-top:16px"><h2>Virtual LoRa channel <span class="tag" id="chmode"></span></h2>
<div class="ctl">
<span>Packet loss</span><input type="range" id="loss" min="0" max="100" step="1"><b id="lossv"></b>
<span>Extra delay</span><input type="range" id="delay" min="0" max="3000" step="50"><b id="delayv"></b>
<span>Signal quality</span><input type="range" id="qual" min="0" max="100" step="1"><b id="qualv"></b></div>
<div class="row"><button class="btn" onclick="inj('drop')">Drop next packet</button><button class="btn" onclick="inj('duplicate')">Duplicate next packet</button>
<button class="btn" onclick="inj('corrupt')">Corrupt next packet</button></div>
<div class="note" id="chstat"></div>
<div class="note">One transmission on air at a time (listen-before-talk queue). Quality sets RSSI/SNR; at 0 the SNR falls below the SF9 demodulation limit and nothing gets through.</div></div>
<div class="card" style="margin-top:16px"><h2>Packet inspector
<select id="fnode"><option value="">all nodes</option><option value="A">from A</option><option value="B">from B</option></select>
<select id="ftype"><option value="">all types</option><option>TEXT</option><option>ACK</option><option>LOCATION</option></select>
<button class="btn" id="replayBtn" title="Re-send the selected captured packet to its destination, like an attacker would">Replay selected packet</button></h2>
<div id="ptable"><table><thead><tr><th>Time</th><th>From&rarr;To</th><th>Type</th><th>ID</th><th>Bytes</th><th>Air ms</th><th>Retx</th><th>Enc</th><th>RSSI/SNR</th><th>ACK</th><th>Result</th></tr></thead><tbody id="pbody"></tbody></table></div>
<div id="hex">Click a packet to inspect its bytes.</div></div>
<div class="card" style="margin-top:16px"><h2>Developer console</h2><div id="log"></div>
<div class="note">Demo buttons inject fake data and are logged as DEMO &mdash; they are not radio traffic.</div></div></div>
<script>
const NODES=['a','b'],$=id=>document.getElementById(id);
const act=(action,node,extra)=>fetch('/api/action',{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify(Object.assign({action,node},extra||{}))}).then(r=>r.ok?0:r.json().then(j=>alert(j.error||'failed')));
function btn(label,fn,cls){const b=document.createElement('button');b.className='btn '+(cls||'');b.textContent=label;b.onclick=fn;return b;}
const G=$('globals'),pauseBtn=btn('Pause sim',()=>act('pause'),'sage');
G.append(pauseBtn,btn('Reset all nodes',()=>confirm('Factory reset both nodes?')&&act('reset_all')),
  btn('Demo: share positions',()=>act('demo_share')),btn('Demo: clear peers',()=>act('demo_clear')));
const E={};
for(const k of NODES){
  const c=document.createElement('div');c.className='card';
  c.innerHTML=`<h2><span id="t${k}"></span><span class="tag" id="on${k}"></span></h2><div class="kv" id="kv${k}"></div>
  <div class="row" id="r${k}"></div>
  <div class="row"><label class="kv">Battery <input type="range" min="0" max="100" id="bat${k}"> <b id="batv${k}"></b></label></div>
  <div class="row" id="s${k}"></div>`;
  $('nodes').append(c);
  E[k]={radio:btn('',()=>act('toggle_radio',k)),gps:btn('',()=>act('toggle_gps',k)),chg:btn('',()=>act('toggle_charging',k)),
        wifi:btn('',()=>act('toggle_wifi_range',k)),dtest:btn('Discord test',()=>act('discord_test',k)),launch:btn('Launch window',()=>act('launch',k),'pri'),ctl:[]};
  const r=$('r'+k);
  const rest=[btn('Demo: incoming msg',()=>act('demo_incoming',k)),btn('Demo: cycle status',()=>act('demo_status',k)),btn('Force ACK timeout',()=>act('force_timeout',k)),btn('Restart node',()=>act('restart',k),'sage')];
  r.append(E[k].radio,E[k].gps,E[k].chg,E[k].wifi,E[k].dtest,...rest,E[k].launch);
  E[k].ctl=[E[k].radio,E[k].gps,E[k].chg,E[k].wifi,E[k].dtest,...rest];
  for(const sc of ['home','map','chat','settings']){const b=btn('Go: '+sc,()=>act('set_screen',k,{screen:sc}));$('s'+k).append(b);E[k].ctl.push(b);}
  $('bat'+k).oninput=e=>{$('batv'+k).textContent=e.target.value+'%';act('set_battery',k,{value:+e.target.value});};
}
const tagCls={Online:'sage',Lost:'warn','Radio off':'err'};
async function poll(){
  try{
    const s=await (await fetch('/api/state')).json();
    pauseBtn.textContent=s.paused?'Resume sim (paused)':'Pause sim';pauseBtn.classList.toggle('on',s.paused);
    for(const k of NODES){const n=s.nodes[k],st=n.status||{},e=E[k];
      $('t'+k).textContent='Node '+k.toUpperCase()+(st.name?' \\u00b7 '+st.name+' \\u00b7 '+st.id:'');
      const on=$('on'+k);on.textContent=n.online?'window open':'offline';on.className='tag '+(n.online?'sage':'err');
      e.launch.style.display=n.online?'none':'';e.ctl.forEach(b=>b.disabled=!n.online);$('bat'+k).disabled=!n.online;
      if(n.online){
        e.radio.textContent='Radio: '+(st.radio?'ON':'OFF');e.radio.classList.toggle('on',!st.radio);
        e.gps.textContent='GPS: '+(st.gps?'ON':'OFF');e.gps.classList.toggle('on',!st.gps);
        e.chg.textContent='Charging: '+(st.charging?'yes':'no');e.chg.classList.toggle('sage',!!st.charging);
        e.wifi.textContent='Wi-Fi in range: '+(st.wifi_range?'yes':'no');e.wifi.classList.toggle('on',!st.wifi_range);
        $('kv'+k).innerHTML=`Screen <b>${st.screen}</b><br>Battery <b>${st.battery.toFixed(1)}%</b> (${st.voltage.toFixed(2)} V)<br>
        GPS <b>${st.gps?st.sats+' sats':'no fix'}</b><br>Peer <span class="tag ${tagCls[st.peer_status]||''}">${st.peer_status}</span><br>Wi-Fi <b>${st.wifi}</b> &middot; Discord <b>${st.discord}</b><br>Protocol: sent <b>${(st.proto||{}).tx_text||0}</b> &middot; ACKs <b>${(st.proto||{}).rx_ack||0}</b> &middot; retries <b>${(st.proto||{}).retries||0}</b> &middot; failed <b>${(st.proto||{}).failed||0}</b> &middot; pending <b>${st.pending||0}</b> &middot; <b>${st.activity||'idle'}</b><br>
        Messages <b>${st.msgs}</b> &middot; unread <b>${st.unread}</b><br>Brightness <b>${st.brightness}%</b> &middot; GPS every <b>${st.gps_interval}s</b>`;
        const b=$('bat'+k);if(document.activeElement!==b){b.value=Math.round(st.battery);$('batv'+k).textContent=Math.round(st.battery)+'%';}
      }else{e.radio.textContent='Radio';e.gps.textContent='GPS';e.chg.textContent='Charging';e.wifi.textContent='Wi-Fi in range';
        $('kv'+k).textContent='Window closed or not started. Press Launch window.';}
    }
    const L=$('log'),stick=L.scrollTop+L.clientHeight>=L.scrollHeight-8;
    L.innerHTML=s.log.map(e=>`<div class="${e.lvl}">${e.t} [${e.src}] ${e.msg.replace(/</g,'&lt;')}</div>`).join('');
    if(stick)L.scrollTop=L.scrollHeight;
  }catch(err){}
  setTimeout(poll,600);
}
poll();
</script>
<script>
const post=(b)=>fetch('/api/action',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)}).then(r=>r.ok?0:r.json().then(j=>alert(j.error||'failed')));
const inj=kind=>post({action:'inject',kind});
for(const [id,param] of [['loss','loss_pct'],['delay','extra_delay_ms'],['qual','signal_quality']]){
  const el=document.getElementById(id);el.oninput=()=>{document.getElementById(id+'v').textContent=el.value+(id==='delay'?' ms':'%');post({action:'set_param',param,value:+el.value});};}
async function pollChannel(){
  try{const s=await (await fetch('/api/state')).json(),c=s.channel;
    for(const [id,v,u] of [['loss',c.loss_pct,'%'],['delay',c.extra_delay_ms,' ms'],['qual',c.signal_quality,'%']]){
      const el=document.getElementById(id);if(document.activeElement!==el){el.value=v;document.getElementById(id+'v').textContent=Math.round(v)+u;}}
    document.getElementById('chmode').textContent='SF'+c.sf+' \u00b7 '+c.bw_khz+' kHz \u00b7 CR 4/'+(c.cr-4);
    const pi=c.pending_inject;document.getElementById('chstat').innerHTML=`Channel <b>${c.busy?'BUSY':'idle'}</b> &middot; queued <b>${c.queued}</b> &middot; duty (60 s) <b>${c.duty_pct}%</b> &middot; node distance <b>${c.distance_m>=1000?(c.distance_m/1000).toFixed(2)+' km':Math.round(c.distance_m)+' m'}</b> <span class="tag">${c.distance_known?'from true positions':'default'}</span> &middot; transmitted <b>${c.tx}</b> &middot; delivered <b>${c.delivered}</b> &middot; lost <b>${c.lost}</b> &middot; corrupted <b>${c.corrupted}</b> &middot; duplicated <b>${c.duplicated}</b>`+
      ((pi.drop||pi.duplicate||pi.corrupt)?` &middot; armed: <b>${['drop','duplicate','corrupt'].filter(k=>pi[k]).map(k=>k+' \u00d7'+pi[k]).join(', ')}</b>`:'');
  }catch(e){}setTimeout(pollChannel,700);}
pollChannel();
const PK={};let rev=0,sel=null;const esc=t=>String(t).replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
function renderPk(){
  const fn=document.getElementById('fnode').value,ft=document.getElementById('ftype').value;
  const rows=Object.values(PK).filter(p=>(!fn||p.src===fn)&&(!ft||p.type===ft)).sort((a,b)=>b.id-a.id).slice(0,200);
  document.getElementById('pbody').innerHTML=rows.map(p=>`<tr data-id="${p.id}" class="${p.id===sel?'sel':''}"><td>${p.t}</td><td>${p.src}&rarr;${p.dst}</td><td>${p.type}</td><td>${p.msg_id??''}</td><td>${p.size}</td><td>${p.airtime_ms??''}</td><td>${p.retx||''}</td><td>${esc(p.enc)}</td><td>${p.rssi!=null?p.rssi+' / '+p.snr:''}</td><td>${esc(p.ack||p.note||'')}</td><td class="${p.result.startsWith('lost')?'lost':p.result.startsWith('delivered')?'ok':''}">${esc(p.result)}${p.note&&p.ack?' \u00b7 '+esc(p.note):''}</td></tr>`).join('');
  document.querySelectorAll('#pbody tr').forEach(tr=>tr.onclick=()=>{sel=+tr.dataset.id;renderPk();hexView(PK[sel]);});
}
function hexView(p){
  if(!p)return;const b=p.hex.match(/../g)||[],plen=parseInt(b[10]||'0',16);
  let out=`#${p.id}  ${p.type}  id=${p.msg_id}  ${p.src}\u2192${p.dst}  ${p.size} B   (header 11 \u00b7 payload ${plen} \u00b7 tag 16)   <span class="h">header</span> <span class="p">payload</span> <span class="t">tag</span>\\n\\n`;
  for(let i=0;i<b.length;i+=16){let line=i.toString(16).padStart(4,'0')+'  ',asc='';
    for(let j=i;j<i+16;j++){if(j<b.length){const c=j<11?'h':(j>=b.length-16?'t':'p'),v=parseInt(b[j],16);line+=`<span class="${c}">${b[j]}</span> `;asc+=(v>=32&&v<127)?esc(String.fromCharCode(v)):'.';}else line+='   ';}
    out+=line+' '+asc+'\\n';}
  document.getElementById('hex').innerHTML=out;
}
document.getElementById('replayBtn').onclick=()=>sel?post({action:'replay',packet_id:sel}):alert('Click a packet row first');
document.getElementById('fnode').onchange=document.getElementById('ftype').onchange=renderPk;
async function pollPk(){try{const r=await (await fetch('/api/packets?since='+rev)).json();rev=r.rev;for(const p of r.packets)PK[p.id]=p;
  if(r.packets.length){renderPk();if(sel&&PK[sel])hexView(PK[sel]);}}catch(e){}setTimeout(pollPk,700);}
pollPk();
</script><script>
const GP=(b)=>fetch('/api/action',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)}).then(r=>r.ok?0:r.json().then(j=>alert(j.error||'failed')));
const gel=(id)=>document.getElementById(id);
for(const k of ['a','b']){
  const card=gel('t'+k).closest('.card'),g=document.createElement('div');g.className='gps';
  g.innerHTML=`<div class="kv" id="gi${k}">GPS</div>
  <div class="row"><select id="gm${k}"><option>stationary</option><option>route</option><option>heading</option></select>
  <select id="gr${k}"></select>
  <label class="kv">speed <input type="range" id="gs${k}" min="0" max="120" step="5"> <b id="gsv${k}"></b></label>
  <button class="btn" id="gl${k}">GPS signal</button></div>
  <div class="row"><input type="text" id="glat${k}" placeholder="latitude"><input type="text" id="glon${k}" placeholder="longitude">
  <button class="btn" id="gp${k}">Set position</button><button class="btn sage" id="gb${k}">Send beacon now</button></div>
  <div class="row"><a class="btn" id="dl${k}" href="/api/logs/${k}.csv" download style="text-decoration:none">Download GPS log (CSV)</a><button class="btn" id="cc${k}">Clear chat history</button></div>`;
  card.appendChild(g);
  gel('gm'+k).onchange=e=>GP({action:'set_gps_mode',node:k,mode:e.target.value});
  gel('gr'+k).onchange=e=>GP({action:'set_route',node:k,name:e.target.value});
  gel('gs'+k).oninput=e=>{gel('gsv'+k).textContent=e.target.value+' km/h';GP({action:'set_gps_speed',node:k,value:+e.target.value});};
  gel('gl'+k).onclick=()=>GP({action:'toggle_gps_signal',node:k});
  gel('gp'+k).onclick=()=>GP({action:'set_position',node:k,lat:parseFloat(gel('glat'+k).value),lon:parseFloat(gel('glon'+k).value)});
  gel('gb'+k).onclick=()=>GP({action:'beacon_now',node:k});
  gel('cc'+k).onclick=()=>confirm('Delete the whole chat history of node '+k.toUpperCase()+'?')&&GP({action:'clear_chat',node:k});
}
async function pollGps(){
  try{const s=await (await fetch('/api/state')).json();
    for(const k of ['a','b']){const n=s.nodes[k],st=n.status||{},on=n.online&&st.gps_source==='simulated';
      for(const id of ['gm','gr','gs','gl','glat','glon','gp'])gel(id+k).disabled=!on;gel('gb'+k).disabled=!n.online;gel('cc'+k).disabled=!n.online;
      if(!n.online){gel('gi'+k).textContent='GPS: node window closed';continue;}
      const sel=gel('gm'+k);if(document.activeElement!==sel&&st.gps_mode)sel.value=st.gps_mode;
      const rs=gel('gr'+k),want=(st.routes||[]).join('|');if(rs.dataset.r!==want){rs.dataset.r=want;rs.innerHTML=(st.routes||[]).map(r=>'<option>'+r+'</option>').join('');}
      if(document.activeElement!==rs&&st.route)rs.value=st.route;
      const sp=gel('gs'+k);if(document.activeElement!==sp&&st.gps_speed!=null){sp.value=st.gps_speed;gel('gsv'+k).textContent=Math.round(st.gps_speed)+' km/h';}
      const gl=gel('gl'+k);gl.textContent='GPS signal: '+(st.signal_lost?'LOST':'ok');gl.classList.toggle('on',!!st.signal_lost);
      const f=x=>x==null?'--':x.toFixed(5);
      gel('gi'+k).innerHTML=`GPS <b>${st.gps_source}</b> &middot; true position <b>${f(st.true_lat)}, ${f(st.true_lon)}</b> &middot; reported <b>${st.gps?'fix':'no fix'}</b> &middot; speed <b>${(st.fix_speed||0).toFixed(0)} km/h</b> &middot; beacons sent <b>${st.beacons_sent}</b><br>Peer position <b>${f(st.peer_lat)}, ${f(st.peer_lon)}</b>`+(st.peer_pos_age!=null?` &middot; ${st.peer_pos_age}s old`:'')+'<br>Encryption <b class="'+(st.crypto_ok===false?'WARN':'')+'">'+(st.crypto||'--')+'</b> &middot; authentication failures <b>'+(st.auth_fail||0)+'</b> &middot; replays rejected <b>'+(st.replays||0)+'</b><br>Map <b>'+(st.map||'--')+'</b><br>Storage <b>'+(st.storage||'--')+'</b> &middot; GPS log rows written <b>'+(st.log_rows||0)+'</b> (buffered '+(st.log_buffered||0)+')'+(st.log_error?' <span class="tag err">'+st.log_error+'</span>':'');
    }
  }catch(e){}setTimeout(pollGps,800);}
pollGps();
</script>
</body></html>"""
