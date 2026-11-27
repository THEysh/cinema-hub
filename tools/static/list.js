function fmt(n){var u=['B','KB','MB','GB','TB'],i=0;while(n>=1024&&i<4){n/=1024;i++}return n.toFixed(1)+' '+u[i]}
function esc(s){return (s||'').replace(/[&<>"']/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]})}
function eta(s){if(s>=8640000)return'--';var h=Math.floor(s/3600),m=Math.floor(s%3600/60);return h?h+'h '+m+'m':m+'m'}

function showCaps(){
  var el=document.getElementById('caps'); if(!el) return;
  var names=[['h264','H.264'],['hevc8','HEVC 8bit'],['hevc10','HEVC 10bit'],['av1','AV1'],['vp9','VP9']];
  el.innerHTML='<div class="cap-bar"><span class="meta" style="margin-right:4px">本机硬解能力</span>'+
    names.map(function(p){
      var on=CAPS[p[0]];
      return '<span class="cap '+(on?'on':'off')+'">'+p[1]+' <i>'+(on?'✓':'✗')+'</i></span>'
    }).join('')+'</div>'
}

var _all=[], _flt='all', _q='', _pvMap={}, _pend=[], _tries={};

function applyBadges(){
  Object.keys(_pvMap).forEach(function(h){
    var el=document.querySelector('[data-pv="'+h+'"]');
    var d=_pvMap[h];
    if(!el||!d) return;
    var x=verdict(d);
    setBadge(el,x);
    if(d.nmedia>1) el.title=(x.tip||'')+'\n\n这个种子有 '+d.nmedia+' 个视频文件，标记按最大的那个算；点「立即播放」可切换选集。';
  });
}

function pvPoll(){
  if(!_pend.length) return;
  var batch=_pend.splice(0,15);
  fetch('/api/playable?hash='+batch.join(',')).then(function(r){return r.json()}).then(function(rs){
    var again=[];
    rs.forEach(function(d){
      _pvMap[d.hash]=d;
      if(d.state==='pending'){
        _tries[d.hash]=(_tries[d.hash]||0)+1;
        if(_tries[d.hash]<40) again.push(d.hash);
      }
    });
    applyBadges();
    _pend=_pend.concat(again);
    if(_pend.length) setTimeout(pvPoll,1500);
  }).catch(function(){ setTimeout(pvPoll,3000) })
}

function renderList(){
  var box=document.getElementById('list');
  var cnt=document.getElementById('tcnt');
  var q=_q.trim().toLowerCase();
  var shown=_all.filter(function(t){
    var done=(t.progress||0)>=0.9999;
    if(_flt==='dl' && done) return false;
    if(_flt==='done' && !done) return false;
    if(q && String(t.name||'').toLowerCase().indexOf(q)<0 && String(t.save_path||'').toLowerCase().indexOf(q)<0) return false;
    return true;
  });
  if(cnt) cnt.textContent=shown.length+' / '+_all.length+' 项';
  if(!shown.length){
    box.innerHTML='<div class="empty">'+(_all.length?'没有匹配筛选条件的任务':'qB 里暂无可播放的任务')+'</div>';
    return;
  }
  box.innerHTML=shown.map(function(t){
    var p=Math.min(100,(t.progress||0)*100).toFixed(1), done=(t.progress||0)>=0.9999;
    return '<div class="card tcard">'+
      '<div class="hdr"><div class="nm">'+esc(t.name)+'</div>'+
      '<span class="bdg wait" data-pv="'+t.hash+'" title="正在探测编码">检测中…</span></div>'+
      '<div class="bar'+(done?' done':'')+'"><i style="width:'+p+'%"></i></div>'+
      '<div class="row"><div class="meta" style="flex:1;min-width:0">'+
      (done?'<span style="color:#34D399;font-weight:600">已完成</span>':'<b style="color:#60A5FA">'+p+'%</b>')+' · '+fmt(t.size)+' · '+
      (done?'做种中':(fmt(t.dlspeed)+'/s · 剩余 '+eta(t.eta)))+
      (t.save_path?('<div class="path-txt" style="margin-top:2px">'+esc(t.save_path)+'</div>'):'')+
      '</div>'+
      '<a class="btn p" href="/play/'+t.hash+'">▶ 立即播放</a></div></div>';
  }).join('');
  applyBadges();
}

[].slice.call(document.querySelectorAll('.tab[data-f]')).forEach(function(btn){
  btn.onclick=function(){
    _flt=this.getAttribute('data-f')||'all';
    [].slice.call(document.querySelectorAll('.tab[data-f]')).forEach(function(b){
      b.classList.toggle('on', b===btn);
    });
    renderList();
  };
});
var qinp=document.getElementById('q');
if(qinp) qinp.oninput=function(){ _q=this.value||''; renderList() };

fetch('/api/list').then(function(r){return r.json()}).then(function(ts){
  _all=ts||[];
  renderList();
  _pend=_all.map(function(t){return t.hash});
  pvPoll();
});
showCaps();
