
(function(){
  var v=document.getElementById('v'), bar=document.getElementById('seekbar');
  var base=v.getAttribute('data-base');

  // ---- 走哪条通道 ---------------------------------------------------------
  // iOS 的 Safari 用 AVFoundation 做渐进式下载播放，只认「完整 moov + 普通 mp4」。
  // /b/ 吐的是 empty_moov 的 fMP4（样表散在每个 moof 里），Chrome 吃得下，
  // iOS 一律 MEDIA_ERR_SRC_NOT_SUPPORTED —— 这就是「手机上任何格式都播不了、
  // 连 mp4 也不行」的根因，跟 mkv/编码都没关系。fMP4 在 iOS 只有 HLS 与 MSE
  // 两个入口（MSE 要 iOS 17.1+ 的 ManagedMediaSource），所以 iOS 走 HLS。
  var IS_IOS=/iPad|iPhone|iPod/.test(navigator.userAgent)
      || (navigator.platform==='MacIntel'&&navigator.maxTouchPoints>1);
  var MODE=IS_IOS?'hls':'mp4';

  // ---- 当前文件的可播性标记：判完就知道要不要提示用户切转码
  var badge=document.getElementById('badge');
  function mark(d){
    // 页面冷启动时服务端还没 ffprobe 完，VH 是 0；探测结果回来就补上，
    // error 处理里靠它决定「要不要自动转码」（4K 转不动，不自动做）。
    if(d&&d.h) VH=d.h;
    var x=verdict(d);
    setBadge(badge,x);
    if(x.c==='bad'&&badge){
      badge.title=x.tip+'\n\n（可以点下面那条「画面也不兼容？转码播放」试试，只是会很卡）';
    }
  }

  // ---- 种子里每个文件的标记：整包一个结论会误导，4K 和 1080p 经常混装
  (function(){
    var els=[].slice.call(document.querySelectorAll('[data-pv2]'));
    if(!els.length) return;
    var pend=els.slice(), tries={};
    function poll(){
      if(!pend.length) return;
      var batch=pend.splice(0,15);
      var items=batch.map(function(e){return e.getAttribute('data-pv2')}).join(',');
      fetch('/api/playable?items='+items).then(function(r){return r.json()}).then(function(rs){
        var by={};
        rs.forEach(function(d){ by[d.hash+':'+d.index]=d });
        var again=[];
        batch.forEach(function(e){
          var k=e.getAttribute('data-pv2'), d=by[k];
          if(d){ if(d.h) VH=d.h; setBadge(e,verdict(d)) }
          if(d&&d.state==='pending'){
            tries[k]=(tries[k]||0)+1;
            if(tries[k]<40) again.push(e);
          }
        });
        pend=pend.concat(again);
        if(pend.length) setTimeout(poll,1500);
      }).catch(function(){ setTimeout(poll,3000) })
    }
    poll();
  })();
  // ---- 播放控制 -----------------------------------------------------------
  // 为什么要自己画进度条：/b/ 吐的是不分片的 fMP4 流（empty_moov），既没有
  // Content-Length 也没有 duration，Chrome 会把原生进度条画成「活着」的样子——
  // 灰的、拖不动。拖动的本质是「带 ?t=秒 重新起一个 ffmpeg 从那里接着吐」，
  // 所以必须自己维护 baseTime：新流的 currentTime 永远从 0 开始，
  // 真实位置 = baseTime + currentTime。
  var pl=document.getElementById('pl'), pp=document.getElementById('pp');
  var seek=document.getElementById('seek'), buf=document.getElementById('buf');
  var tcur=document.getElementById('tcur'), tdur=document.getElementById('tdur');
  var vol=document.getElementById('vol'), muteBtn=document.getElementById('mute');
  var fsBtn=document.getElementById('fs'), toast=document.getElementById('toast');
  var dur=0, headSec=-1, baseTime=0, dragging=false, toastT=0;
  // 老地址里的 ?tc=1（老书签、别人分享的链接）仍然要能播：等价于「原画转码」。
  // 2026-11-18 起不再单独有「转码开关」这个概念，一切都由清晰度下拉表达。
  var legacyTC=0;
  try{ legacyTC=location.search.indexOf('tc=1')>=0?1:0 }catch(e){}

  function fmtT(s){
    s=Math.max(0,Math.floor(s||0));
    var h=Math.floor(s/3600), m=Math.floor(s%3600/60), x=s%60;
    return h ? h+':'+(m<10?'0':'')+m+':'+(x<10?'0':'')+x : m+':'+(x<10?'0':'')+x;
  }
  var retryFn=null;
  function say(msg, ms){
    if(!toast) return;
    retryFn=null; toast.style.cursor='';
    toast.textContent=msg; toast.className='on';
    clearTimeout(toastT); toastT=setTimeout(function(){ toast.className='' }, ms||3600);
  }
  // 需要用户动手的提示（流断了 / 这段还没下完 / 编码解不了）：toast 本身当按钮用。
  // 以前一律只能干等或刷新页面 —— 黑屏时用户根本不知道是「在下载」还是「坏了」。
  function sayRetry(msg, fn){
    say(msg+'（点这里重试）', 15000);
    retryFn=fn||function(){ restart(baseTime, true) };
    if(toast) toast.style.cursor='pointer';
  }
  if(toast) toast.onclick=function(){
    if(!retryFn) return;
    var f=retryFn; retryFn=null;
    this.style.cursor=''; this.className='';
    f();
  };
  // 画面已经出来了，就把「正在定位…」这类提示收掉；但需要用户动手的提示
  // （点这里重试）不能自己消失，否则用户刚看到就没了。
  function hush(){ if(!retryFn && toast && toast.className==='on') toast.className='' }
  // 现问「现在能连续播到第几秒」。qB 在顺序下载，这个值一直在涨，
  // 缓存下来的旧值会把「刚下到的」误判成「还没下到」。
  var headErr='';      // 服务端给的「为什么现在放不了」原话（没下 / 没勾选 / 索引在尾部）
  function fetchHead(cb){
    fetch('/api/head?hash='+H+'&index='+I).then(function(r){return r.json()}).then(function(d){
      headErr=(d&&d.err)?String(d.err):'';
      if(d&&d.ok&&d.dur>0){
        headSec=(d.head_sec==null)?-1:d.head_sec; dur=d.dur; drawBuf();
      }
      cb(headSec);
    }).catch(function(){ cb(headSec) });
  }
  function drawBuf(){
    if(!dur||!buf) return;
    // headSec = -1 表示「还没算出来」，此时按整条算，别画成 0%（那会让人以为一点都没下）
    var h=headSec<0?dur:headSec;
    buf.style.width=(Math.min(h,dur)/dur*100)+'%';
  }
  var IC_PLAY='<svg viewBox="0 0 24 24" width="16" height="16" fill="currentColor"><path d="M8 5v14l11-7z"/></svg>';
  var IC_PAUSE='<svg viewBox="0 0 24 24" width="16" height="16" fill="currentColor"><rect x="6" y="5" width="4" height="14" rx="1"/><rect x="14" y="5" width="4" height="14" rx="1"/></svg>';
  var IC_WAIT='<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><path d="M21 12a9 9 0 1 1-6.2-8.56"/></svg>';
  var IC_VOL='<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07"/><path d="M19.07 4.93a10 10 0 0 1 0 14.14"/></svg>';
  var IC_MUTE='<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><line x1="23" y1="9" x2="17" y2="15"/><line x1="17" y1="9" x2="23" y2="15"/></svg>';
  var IC_FS='<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="15 3 21 3 21 9"/><polyline points="9 21 3 21 3 15"/><line x1="21" y1="3" x2="14" y2="10"/><line x1="3" y1="21" x2="10" y2="14"/></svg>';
  var IC_UNFS='<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="4 14 10 14 10 20"/><polyline points="20 10 14 10 14 4"/><line x1="14" y1="10" x2="21" y2="3"/><line x1="3" y1="21" x2="10" y2="14"/></svg>';
  var IC_ROT='<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 1 1-9-9c2.52 0 4.93 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/></svg>';
  function setPP(ic){ if(pp) pp.innerHTML=ic }

  function upd(){
    if(!dur) return;
    var t=baseTime+v.currentTime;
    if(!dragging){
      seek.value=Math.round(Math.min(t,dur)/dur*1000);
      tcur.textContent=fmtT(t);
    }
    setPP(v.paused?IC_PLAY:IC_PAUSE);
  }
  // P4：音轨 / 清晰度。-1 音轨 = 交给服务端 pick_audio（默认轨、中文优先）。
  // 清晰度三档语义（2026-11-18 重做，见 hls.py 的 QUALITY 注释）：
  //   0  = 原画**直通**（copy，画质无损、起播最快）
  //   -1 = 原画**转码**（不缩放、换成 H.264；1080p 软转实测 1.3x 实时）
  //   >0 = 转码并缩到该高度
  // ★ 音轨必须用 -1 表示「自动」：用 0 的话和第 1 条音轨撞车。
  // ★ 以前「转码」是单独的 tcOn 开关 + 清晰度下拉两个控件，两者互相覆盖：
  //   点「画面不兼容，转码播放」后 tc=1，再选 720 时 tcOn 仍然=1，界面上写着 720
  //   实际发的是「转码但原分辨率」；反过来选回原画也还在转码。所以现在只留下拉。
  var AUD=-1, QUAL=0;
  var QUAL_TC=-1;
  if(legacyTC) QUAL=QUAL_TC;
  function srcAt(t){
    var q=[];
    if(t>0) q.push('t='+Math.floor(t));
    if(AUD>=0) q.push('a='+AUD);
    if(QUAL) q.push('q='+QUAL);
    var qs=q.length?'?'+q.join('&'):'';
    // HLS 也用 ?t= 重起一条流，语义和 /b/ 完全一致：拖动 = 换会话，不是 seek
    return MODE==='hls' ? ('/hls/'+H+'/'+I+'/index.m3u8'+qs) : (base+qs);
  }
  function restart(t, play){
    baseTime=Math.max(0,t);
    // 换 src 到第一帧出来要 1~3 秒（起 ffmpeg + 定位 + remux），这段时间是纯黑屏。
    // 不给一句话，用户的感觉就是「拖了没反应」，会连着拖好几次。
    if(baseTime>0.5) say('正在定位到 '+fmtT(baseTime)+'…', 8000);
    v.src=srcAt(baseTime);
    renderSub();                       // 字幕按绝对时间算，重起后立即刷新一次
    v.addEventListener('loadedmetadata', function(){
      v.playbackRate=RATES[rateIx];    // 换 src 会把倍速重置回 1，这里恢复
      if(play) v.play().catch(function(){});
      upd();
    }, {once:true});
  }
  function seekTo(t, play){
    if(!dur||!isFinite(dur)||dur<=0) return;    t=Math.max(0, Math.min(dur-0.5, t));
    // 拖之前现问「现在能连续播到第几秒」：qB 在顺序下载，head 一直在涨，
    // 用打开页面时的旧值会误判成「还没下到」
    fetchHead(function(head){
      if(head>=0 && head<dur-1 && t>head){
        say('只能拖到 '+fmtT(head)+'，再往后还没下载完（qB 正在顺着补）');
        return;
      }
      restart(t, play===undefined?true:play);
    });
  }

  // 服务端按 UA 给首屏地址；iPadOS 桌面模式的 UA 是 Macintosh，服务端认不出来，
  // 这里补一刀：MODE 已经是 hls 但地址还是 /b/，立刻换掉（免得白挨一次报错）。
  try{
    var _s0=v.getAttribute('src')||'';
    if(MODE==='hls'&&_s0&&_s0.indexOf('/hls/')<0) restart(0,false);
  }catch(e){}

  v.addEventListener('timeupdate', upd);
  v.addEventListener('play', function(){ setPP(IC_PAUSE) });
  v.addEventListener('pause', function(){ setPP(IC_PLAY) });
  // ---- 卡住 / 出错时，必须让用户知道「在等什么」 -------------------------
  // 以前 waiting 只把按钮变成「…」，error 一个监听都没有：流断了就是永久黑屏，
  // 用户只能刷新页面，还以为是我们的服务坏了。下面三种状态各有各的说法：
  var waitT=0, autoRetry=0, autoTcTried=false, blackTimer=0;
  function noWait(){ if(waitT){ clearTimeout(waitT); waitT=0 } }
  function clearBlackCheck(){ if(blackTimer){ clearTimeout(blackTimer); blackTimer=0 } }
  function triggerAutoTranscode(reason){
    if(autoTcTried || QUAL) return false;
    autoTcTried=true;
    if(VH>1080){
      QUAL=720; syncQual();
      say(reason+'（4K 源自动切 720p H.264 转码播放…）', 10000);
    } else {
      QUAL=QUAL_TC; syncQual();
      say(reason+'（已自动切原画 H.264 转码播放…）', 9000);
    }
    restart(baseTime+(v.currentTime||0), true);
    return true;
  }
  function scheduleBlackCheck(){
    clearBlackCheck();
    if(autoTcTried || QUAL) return;
    // 浏览器解码音频成功但视频轨解不了时，不会触发 error 事件，而是出现：
    // readyState >= 2、声音在放、videoWidth === 0 && videoHeight === 0（典型有声黑屏）。
    blackTimer=setTimeout(function(){
      if(autoTcTried || QUAL) return;
      if(!v.paused && v.readyState>=2 && v.videoWidth===0 && v.videoHeight===0){
        triggerAutoTranscode('检测到有声音但画面黑屏（浏览器无法硬解该视频轨）');
      }
    }, 1800);
  }
  function whyStuck(){
    fetchHead(function(head){
      if(head>=0 && head<dur-1 && baseTime+v.currentTime > head+2){
        say('这一段还没下载完（现在只能连续播到 '+fmtT(head)+'），'
            +'qB 正在顺着补，补到这儿会自动继续', 12000);
      }
    });
  }
  v.addEventListener('waiting', function(){
    setPP(IC_WAIT);
    noWait();
    // 起 ffmpeg 正常也就 1~3 秒，超过 6 秒就不是「正常起播」了
    waitT=setTimeout(whyStuck, 6000);
  });
  v.addEventListener('loadeddata', scheduleBlackCheck);
  v.addEventListener('playing', function(){
    noWait(); autoRetry=0; hush();
    scheduleBlackCheck();
  });
  // 浏览器把它判成「网络停了」：BT 抖动 / 分片就绪慢都走这儿
  v.addEventListener('stalled', function(){ noWait(); waitT=setTimeout(whyStuck, 8000) });
  v.addEventListener('error', function(){
    noWait();
    if(!v.getAttribute('src')) return;
    var code=(v.error&&v.error.code)||0;    // 1中止 2网络 3解码 4格式不支持
    fetchHead(function(head){
      // 服务端已经说清「为什么放不了」（文件没勾选下载 / 开头还没下到 / MP4 索引
      // 在尾部）—— 浏览器只会给一个 error 事件，正文是读不到的，所以由这里转述。
      if(headErr){ sayRetry(headErr); return }
      if(head===0 && code!==3 && code!==4){
        sayRetry('这一集还没有可播的数据（开头还没下到）：等 qB 补上来，或回列表点「⤒ 优先」');
        return;
      }
      if(head>=0 && head<dur-1 && baseTime>head+2){
        sayRetry('这一段还没下载完（能连续播到 '+fmtT(head)+'），等 qB 补上来再点');
        return;
      }
      if(code===3||code===4){
        // ★ 先查一次真实 HTTP 状态：iOS Safari 收到 /hls/ 503（并发忙/分片未就绪）时也会报 code=4，
        //   绝不能把服务端 503 误判成「格式不支持」然后盲目切 720p！
        if(MODE==='hls'){
          var curSrc=v.getAttribute('src')||'';
          if(curSrc){
            fetch(curSrc,{cache:'no-store'}).then(function(r){
              if(r.status>=400){
                return r.text().then(function(txt){
                  sayRetry((txt||'播放通道暂时繁忙（HTTP '+r.status+'）').slice(0,120),
                    function(){ restart(baseTime, true) });
                });
              }
              fallbackCodec();
            }).catch(function(){ fallbackCodec() });
            return;
          }
        }
        fallbackCodec();
        return;
      }
      function fallbackCodec(){
        if(MODE==='mp4'){
          MODE='hls'; say('这个浏览器不认直切流，换 HLS 通道重试…', 4000);
          restart(baseTime, true); return;
        }
        if(!QUAL && VH>1080){
          QUAL=720; syncQual();
          say('4K 源浏览器解不了，已自动切到 720p 转码播放（软解吃 CPU）；想要更清晰可在下面「清晰度」里手动选', 10000);
          restart(baseTime, true); return;
        }
        if(!QUAL && VH>0){
          QUAL=QUAL_TC; syncQual();
          say('浏览器解不了这个编码（'+X+'），已切成原画转码：分辨率不变，只把编码换成 H.264…', 9000);
          restart(baseTime, true); return;
        }
        sayRetry('这个格式浏览器还是解不了（'+X+'）。可以换一档清晰度再试，或用 Jellyfin 客户端播',
          function(){ restart(baseTime, true) });
      }
      if(!autoRetry){ autoRetry=1; say('连接断了，正在自动重试…', 4000);
        setTimeout(function(){ restart(baseTime, true) }, 1200); return }
      sayRetry('播放中断了');
    });
  });
  v.addEventListener('click', function(){ v.paused?v.play().catch(function(){}):v.pause() });
  // 不是流的时候（比如后面改成直接播 mp4）duration 会自己出来，兜一下
  v.addEventListener('durationchange', function(){
    if(!dur&&isFinite(v.duration)&&v.duration>0){
      dur=v.duration; headSec=dur; seek.disabled=false;
      tdur.textContent=fmtT(dur); drawBuf();
    }
  });

  if(pp) pp.onclick=function(){ v.paused?v.play().catch(function(){}):v.pause() };
  var rwBtn=document.getElementById('rw'), fwBtn=document.getElementById('fw'), rotBtn=document.getElementById('rot');
  if(rwBtn) rwBtn.onclick=function(){ seekTo(baseTime+v.currentTime-10, true) };
  if(fwBtn) fwBtn.onclick=function(){ seekTo(baseTime+v.currentTime+10, true) };
  var ROT=0;
  function applyRot(){
    if(!v) return;
    if(ROT===90||ROT===270){
      v.style.transform='rotate('+ROT+'deg)';
      if(pl && pl.classList.contains('fsfake')){
        v.style.width='100dvh'; v.style.height='100dvw';
      } else {
        v.style.width=''; v.style.height='';
      }
    } else if(ROT===180){
      v.style.transform='rotate(180deg)'; v.style.width=''; v.style.height='';
    } else {
      v.style.transform=''; v.style.width=''; v.style.height='';
    }
    if(rotBtn) rotBtn.innerHTML=IC_ROT+(ROT?('<span style="font-size:10px">'+ROT+'°</span>'):'');
  }
  if(rotBtn) rotBtn.onclick=function(){
    ROT=(ROT+90)%360;
    if((ROT===90||ROT===270) && pl && !pl.classList.contains('fsfake') && !document.fullscreenElement){
      fakeFs();
    }
    applyRot();
  };
  seek.addEventListener('input', function(){
    dragging=true;
    tcur.textContent=fmtT(seek.value/1000*dur);
  });
  seek.addEventListener('change', function(){
    dragging=false;
    var t=seek.value/1000*dur;
    tcur.textContent=fmtT(t);
    seekTo(t, true);
  });
  function syncMute(){ if(muteBtn) muteBtn.innerHTML=(v.muted||v.volume===0)?IC_MUTE:IC_VOL }
  if(vol) vol.oninput=function(){ v.volume=this.value/100; v.muted=this.value==0; syncMute() };
  if(muteBtn) muteBtn.onclick=function(){
    v.muted=!v.muted;
    if(!v.muted&&v.volume===0){ v.volume=0.5; if(vol) vol.value=50 }
    syncMute();
  };
  if(fsBtn) fsBtn.onclick=function(){
    if(document.fullscreenElement){ document.exitFullscreen(); return }
    if(pl&&pl.requestFullscreen){ pl.requestFullscreen().catch(function(){ fakeFs() }); return }
    // ★ iPhone Safari 没有元素级 requestFullscreen，`video.webkitEnterFullscreen()`
    //   会切到**原生播放器**：字幕是 DOM 层（#subline / #subimg），会整条消失，
    //   控制条、倍速、选集也全没了。所以这里改成 CSS 伪全屏：把播放器铺满视口，
    //   视频和字幕层都还在页面里。
    fakeFs();
  };
  function fakeFs(){
    if(!pl) return;
    pl.classList.toggle('fsfake');
    document.documentElement.classList.toggle('fslock');
    if(!pl.classList.contains('fsfake')) ROT=0;
    applyRot();
    if(fsBtn) fsBtn.innerHTML = pl.classList.contains('fsfake') ? IC_UNFS : IC_FS;
  }
  // 真·全屏退出时也把按钮图标复原（伪全屏走 fakeFs 自己那段）
  document.addEventListener('fullscreenchange', function(){
    if(fsBtn) fsBtn.innerHTML = document.fullscreenElement ? IC_UNFS : IC_FS;
  });
  // iOS 横屏后视口高度会变，伪全屏靠 fixed+inset:0 自适应，不用额外处理
  // 倍速：点按钮弹上拉菜单选档，键盘 > 升 / < 降。浏览器默认 preservesPitch
  // （保音调），3× 音频会有点快进感但可听。换 src（拖动/转码切换）后由 restart 恢复。
  var RATES=[0.5,0.75,1,1.25,1.5,2,3], rateIx=2, rateBtn=document.getElementById('rate');
  var ratePop=null;
  function applyRate(){ v.playbackRate=RATES[rateIx]; if(rateBtn) rateBtn.textContent=RATES[rateIx]+'×' }
  function bumpRate(d){
    var n=Math.max(0,Math.min(RATES.length-1,rateIx+d));
    if(n===rateIx) return;
    rateIx=n; applyRate(); say(RATES[rateIx]+' 倍速');
  }
  function closeRate(){ if(ratePop){ ratePop.remove(); ratePop=null } }
  if(rateBtn) rateBtn.onclick=function(e){
    if(ratePop){ closeRate(); return }               // 再点一次收起
    var pop=document.createElement('div');
    pop.className='ratepop';
    RATES.forEach(function(r,i){
      var it=document.createElement('div');
      it.className='rateit'+(i===rateIx?' on':'');
      it.textContent=r+'×';
      it.onclick=function(ev){
        rateIx=i; applyRate(); closeRate();
        ev.stopPropagation();
      };
      pop.appendChild(it);
    });
    document.body.appendChild(pop);
    ratePop=pop;
    // 定位到按钮上方（上拉）
    var rc=rateBtn.getBoundingClientRect();
    pop.style.left=Math.max(8,rc.left+rc.width/2-pop.offsetWidth/2)+'px';
    pop.style.bottom=(window.innerHeight-rc.top+6)+'px';
    e.stopPropagation();
  };
  document.addEventListener('click', function(e){
    if(ratePop && !ratePop.contains(e.target) && e.target!==rateBtn) closeRate();
  });
  document.addEventListener('keydown', function(e){
    var tg=(e.target.tagName||'').toUpperCase();
    if(tg==='INPUT'||tg==='SELECT'||tg==='TEXTAREA') return;
    if(e.code==='Space'){ e.preventDefault(); v.paused?v.play().catch(function(){}):v.pause() }
    else if(e.code==='ArrowLeft'){ seekTo(baseTime+v.currentTime-10, true) }
    else if(e.code==='ArrowRight'){ seekTo(baseTime+v.currentTime+10, true) }
    else if(e.key==='>'){ bumpRate(1) }
    else if(e.key==='<'){ bumpRate(-1) }
    else if(e.key==='Escape'){ closeRate() }
  });
  // 字幕 ---------------------------------------------------------------------
  // 不用浏览器原生 <track>，自己画一层。三个理由都是踩出来的：
  // ① 我们的视频是「带 ?t= 重起的新流」，currentTime 从 0 算，而 VTT 是全片绝对时间。
  //    要对齐只能改 VTTCue 的时间，可 VTTCue 不接受负值 —— 改不动的那批 cue 会卡在
  //    [0, 原end]，一拖就糊出几十条（实测拖到 700 秒时 149 条同时 active）。
  // ② 换 <track src> 时旧 cue 不一定被清掉，多个 track 同时 showing 是「叠加渲染」
  //    而不是替换，drag 几次就能叠出好几层。
  // ③ 自己画之后，拖动完全不用重新请求字幕：时间永远用 baseTime+currentTime 的绝对
  //    秒数比对，拖多少次都对，也省掉了 ?off= 那套服务端切片。
  // 字幕按段拿：服务端把时间轴切成 SUB_SEG 秒一段，点开只解当前这一段（约 0.7 秒，
  // 冷盘 4 秒），拖到哪再解哪，剩下的由后台慢慢补。所以再也没有「等整片读完」。
  var subCues=[], subOn=false, subKey='', subFull=false, subBmp=false, SUBMETA={};
  var subSegCues={}, subSegSt={};            // 段号 -> cue 数组 / {at,done}
  var subLine=document.getElementById('subline');
  function subMsg(t){ var m=document.getElementById('submsg'); if(m) m.textContent=t }
  function segOf(t){ return Math.max(0, Math.floor(t/SSEG)) }

  // 段与段前后各多抽了 SUB_LEAD 秒，接缝处有 10 秒重叠，按 (起,止,内容) 去重。
  // 位图 cue 的 img 是全片唯一的文件名（含绝对秒），重叠区同帧天然同签名。
  function rebuild(){
    var all=[], seen={}, ks=Object.keys(subSegCues);
    for(var i=0;i<ks.length;i++){
      var a=subSegCues[ks[i]]||[];
      for(var j=0;j<a.length;j++){
        var c=a[j], sig=c.s+'|'+c.e+'|'+(c.img||c.t);
        if(!seen[sig]){ seen[sig]=1; all.push(c) }
      }
    }
    all.sort(function(x,y){ return x.s-y.s });
    subCues=all;
  }

  var TSRE=/^(?:(\d+):)?(\d{2}):(\d{2})[.,](\d{3})\s*-->\s*(?:(\d+):)?(\d{2}):(\d{2})[.,](\d{3})/;
  function tsec(h,m,s,ms){ return (+(h||0))*3600+(+m)*60+(+s)+(+ms)/1000 }
  function escSub(x){ return String(x).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;') }

  function parseVtt(txt){
    var out=[], blocks=txt.replace(/\r/g,'').split('\n\n');
    for(var i=0;i<blocks.length;i++){
      var lines=blocks[i].split('\n'), at=-1;
      for(var j=0;j<lines.length;j++){ if(lines[j].indexOf('-->')>=0){ at=j; break } }
      if(at<0) continue;                       // WEBVTT 头 / NOTE / STYLE
      var m=lines[at].match(TSRE); if(!m) continue;
      var body=lines.slice(at+1).join('\n').replace(/<[^>]*>/g,'').trim();
      if(body) out.push({s:tsec(m[1],m[2],m[3],m[4]), e:tsec(m[5],m[6],m[7],m[8]), t:body});
    }
    out.sort(function(a,b){ return a.s-b.s });
    return out;
  }

  // 位图事件清单 [[绝对秒, png|null], ...] → cue 区间。img=null 是清屏事件
  // （渲染时显示为空）；最后一条的终点给到无穷远，等下一段的事件接上。
  function ev2cues(ev, seg){
    var out=[];
    for(var i=0;i<ev.length;i++){
      out.push({s:ev[i][0], e:(i+1<ev.length?ev[i+1][0]:1e9), img:ev[i][1], seg:seg});
    }
    return out;
  }

  // 同一时刻可能真有多条（双语字幕、角色名+台词各一条 cue），全画出来会叠成好几行，
  // 所以合并成一个块按开始时间排列，最多 3 行。源字幕时间轴错乱时也不至于铺满屏。
  function renderSub(){
    if(!subLine) return;
    var t=baseTime+v.currentTime, hit=null;
    // 顺着播放位置要段：当前段 + 下一段预取。ensureSeg 自己节流，250ms 一调没关系。
    if(subOn&&!subFull){ var ks=segOf(t); ensureSeg(ks,0); ensureSeg(ks+1,1) }
    // 位图轨：取 <=t 的最近一个事件（清单本身就是变化点序列），img=null 即空。
    // 只换 src 不重建节点：同一字幕显示期间 URL 不变，浏览器内存缓存，不闪。
    if(subBmp){
      var bm=null;
      for(var i=0;i<subCues.length;i++){
        var c=subCues[i];
        if(c.s>t) break;
        if(t<c.e){ bm=c }
      }
      var url=(subOn&&bm&&bm.img)?('/sub/'+H+'/'+I+'/'+subKey+'?seg='+bm.seg+'&png='+bm.img):'';
      var si=document.getElementById('subimgel'), sw=document.getElementById('subimg');
      if(sw&&url!==sw._u){ sw._u=url;
        if(url){ si.src=url; sw.style.display='block' } else { sw.style.display='none' } }
      return;
    }
    for(var i=0;i<subCues.length;i++){
      var c=subCues[i];
      if(c.s>t) break;                         // cues 已按开始时间排序
      if(t<c.e){ hit=hit||[]; hit.push(c.t) }
    }
    var html='';
    if(subOn&&hit&&hit.length){
      html=hit.slice(-3).map(function(x){ return '<span>'+escSub(x)+'</span>' }).join('');
    }
    if(html!==subLine._h){
      subLine._h=html; subLine.innerHTML=html;
      subLine.style.display=html?'block':'none';
    }
  }
  // 250ms 一次就够（人对字幕切换的容忍度约 200ms），比 rAF 省电，暂停时也不动
  setInterval(renderSub, 250);
  v.addEventListener('timeupdate', renderSub);

  // 同一段最多每 1.2 秒问一次。服务端是边抽边给的（X-Sub-Done:0），拿到多少先画
  // 多少 —— 观众看片头那几十秒里，后台早就把这一段写完了。
  function ensureSeg(k, prio){
    if(!subOn||subFull||k<0) return;
    var st=subSegSt[k], now=Date.now();
    if(st&&st.done) return;
    if(st&&now-(st.at||0)<1200) return;
    st=subSegSt[k]={at:now,done:false};
    var key=subKey;
    fetch('/sub/'+H+'/'+I+'/'+key+'?seg='+k+(prio?'&p=1':''),{cache:'no-store'})
      .then(function(r){
        if(subKey!==key) return;               // 用户已经换了别的轨，别写回旧的
        if(r.status>=400){ st.done=true; subMsg('这一段字幕解不出来（片源里可能没有可用的字幕块）'); return }
        if(r.status!==200){ subMsg('正在解这一段字幕…'); return }   // 202
        var done=r.headers.get('X-Sub-Done')==='1';
        var full=r.headers.get('X-Sub-Full')==='1';
        var bmp=r.headers.get('X-Sub-Bitmap')==='1';
        var take = bmp ? function(cb){ return r.json().then(function(d){
                          cb(ev2cues(d.ev||d, k)) }) }       // v2 是 {v,ev}，兼容旧裸数组
                       : function(cb){ return r.text().then(function(txt){ cb(parseVtt(txt)) }) };
        return take(function(cues){
          if(subKey!==key) return;
          if(full){ subFull=true; subCues=cues; subSegCues={}; subSegSt={} }
          else { subSegCues[k]=cues; rebuild() }
          if(done) st.done=true;
          renderSub();
          subMsg((subBmp?'图形字幕 ':'字幕 ')+subCues.length+' 段'+(done?'':' · 这一段还在解，边看边补'));
        });
      }).catch(function(){});
  }

  function loadSub(key){
    var same=(subKey===key);
    subKey=key;
    subBmp=key && /pgs|dvd_subtitle|dvb_sub/i.test(SUBMETA[parseInt(key.slice(1),10)]||'');
    if(!key){ subOn=false; subCues=[]; subSegCues={}; subSegSt={}; subFull=false;
              renderSub(); subMsg('已关闭字幕'); return }
    subOn=true;
    if(!same){ subCues=[]; subSegCues={}; subSegSt={}; subFull=false; subMsg('加载中…') }
    ensureSeg(segOf(baseTime+v.currentTime),0);
  }
  // 探测信息（编码 / 时长）
  // 每分钟问一次后台版本：对不上说明页面还是旧代码，直接给一条能点的提示
  setInterval(function(){
    fetch('/api/ver',{cache:'no-store'}).then(function(r){return r.json()}).then(function(d){
      if(d.v&&d.v!==VER){ var b=document.getElementById('verbar'); if(b) b.style.display='block' }
    }).catch(function(){})
  }, 60000);

  // tries：还会重试几次。边下边播起播时文件头可能还没下到，ffprobe 什么也读不到，
  // 这时候干等或刷新页面都没用 —— 60 秒后再探一次（服务端失败结果只缓存 60 秒），
  // 探到就自动把进度条解锁。
  function loadProbe(tries){
  fetch('/api/probe?hash='+H+'&index='+I).then(function(r){return r.json()}).then(function(d){
    var el=document.getElementById('codec');
    if(!el) return;
    if(!d.ok){
      if(tries>0){
        el.textContent='还没读到文件头（qB 正在补开头），稍等…';
        setTimeout(function(){ loadProbe(tries-1) }, 6000);
        return;
      }
      el.textContent='编码探测失败'+(d.err?'：'+d.err:'');
      mark({state:'fail'}); return
    }
    // progress 传真实值：未下完的 TS 顶部必须和下面那条红框说同一件事
    var probeObj={state:'ok', v:d.v, pix:d.pix, w:d.w, h:d.h, a:d.a, name:'', ext:X, progress:P};
    mark(probeObj);
    // 探测结果明确显示当前浏览器无法直通解码时（如 10bit H.264 / 不支持 HEVC 的桌面浏览器），
    // 提前主动切转码，避免等用户对着黑屏干等
    try{
      var vd=verdict(probeObj);
      if(!QUAL && !autoTcTried && (vd.c==='slow' || (vd.c==='bad' && !(TS_EXT.test(X||'') && P<0.999)))){
        if(v.videoWidth===0){
          triggerAutoTranscode('当前浏览器无法原生硬解 '+(d.v||'此编码').toUpperCase());
        }
      }
    }catch(e){}
    el.textContent='视频 '+(d.v||'?')+' '+(d.w||'')+'x'+(d.h||'')+' ('+(d.pix||'?')+')'
      +' · 音频 '+(d.a||'无')+(d.ch?' '+d.ch+'ch':'')
      +(d.auds&&d.auds.length>1?'（共'+d.auds.length+'轨，已选第'+((d.aai||0)+1)+'轨）':'');
    // 总时长只有 ffprobe 知道（流里没有），进度条全靠它
    if(d.dur){
      dur=parseFloat(d.dur)||0;
      if(dur>0){
        headSec=(d.head_sec!=null&&d.head_sec>=0)?d.head_sec:dur;
        seek.disabled=false; tdur.textContent=fmtT(dur); drawBuf(); upd();
        // 链接尾巴带 #t=秒 就直接跳过去（分享「从这一段开始看」用）
        var m=0;
        try{ m=(location.hash.match(/t=(\d+)/)||[])[1] }catch(e){}
        if(m) setTimeout(function(){ seekTo(parseInt(m,10), true) }, 250);
      }
    }
    var box=document.getElementById('subbox');
    var opts=[];
    // 原盘常见 30+ 条全语言字幕，中文/默认排前面，否则下拉里根本找不到
    function lv(x){var l=(x.lang||'').toLowerCase();
      return /^(zh|chi|zho|cmn|chs|cht|zh-|cn|sc|tc)/.test(l)?0:(x.default?1:2)}
    // 外挂字幕排最前：file 直接读、ffmpeg 转一次几百毫秒，内嵌要顺序读完整个文件
    (d.files||[]).forEach(function(f){
      opts.push('<option value="'+f.key+'">外挂 '+f.name+'（秒开）</option>')
    });
    var subs=(d.subs||[]).slice().sort(function(a,b){return lv(a)-lv(b) || a.i-b.i});
    SUBMETA={};
    (d.subs||[]).forEach(function(s){ SUBMETA[s.i]=s.codec||'' });
    subs.forEach(function(s){
      var tag=lv(s)===0?' · 中文':(s.default?' · 默认':'');
      // PGS/DVD/DVB 是位图字幕（字幕是图不是文字），提取走的是解帧不是转文本
      var bmp=/pgs|dvd_subtitle|dvb_sub/i.test(SUBMETA[s.i]||'')?' · 图形':'';
      opts.push('<option value="s'+s.i+'">内嵌 #'+(s.i+1)+(s.lang?' '+s.lang:'')+(s.title?' '+s.title:'')+tag+bmp+'</option>')
    });
    if(opts.length){ box.innerHTML='<select id=subs><option value="">字幕：关</option>'+opts.join('')+'</select> <span class=meta id=submsg></span>' }
    else if(box){ box.innerHTML='<span class=meta>这个文件没有字幕轨，也没有同目录外挂字幕</span>' }
    var s=document.getElementById('subs');
    if(s) s.addEventListener('change', function(){ loadSub(this.value) });
    fillTracks(d);
    // 续播：位置是服务端记的（跨设备、跨重启），有就接着播。
    // 链接带了 #t= 的话以链接为准（分享「从这一段开始看」优先）。
    var hasHash=false;
    try{ hasHash=!!(location.hash.match(/t=(\d+)/)||[])[1] }catch(e){}
    if(!hasHash && dur>0) tryResume();
  }).catch(function(){
    var el=document.getElementById('codec');
    if(el&&tries>0) setTimeout(function(){ loadProbe(tries-1) }, 6000);
  });
  }
  // ---- P4：音轨 / 清晰度 / 续播 / 连播 ------------------------------------
  // 这些都用「换 ?a= / ?q= 重起一条流」实现，和拖动完全同一个机制：
  // 服务端只认「起点 + 音轨 + 清晰度」三个参数，不需要为每个功能另开一个接口。
  // 自动降档（4K 源压到 720 / 1080 源原画转码）之后让下拉跟着走，
  // 别让界面写着「原画」而实际在转码 —— 之前两个控件各说各话，这里一并修掉。
  function syncQual(){
    var qs=document.getElementById('qualsel');
    if(qs) { try{ qs.value=String(QUAL) }catch(e){} }
  }
  function fillTracks(d){
    var as=document.getElementById('audsel'), qs=document.getElementById('qualsel'),
        hint=document.getElementById('trkhint');
    if(!as||!qs) return;
    var auds=(d&&d.auds)||[];
    // 只有一条音轨时不给选择：选了也只有那一条，白占地方还让人以为能换
    if(auds.length>1){
      // 「自动」= -1，与后面的 0/1/2… 区分开（见上面 AUD 的注释）
      var h0=['<option value="-1">音轨：自动（推荐）</option>'];
      auds.forEach(function(a,i){
        var nm='#'+(i+1)+(a.lang?' '+a.lang:'')+(a.title?' '+a.title:'')
              +(a.ch?' '+a.ch+'ch':'')+(a.codec?' '+a.codec:'');
        h0.push('<option value="'+i+'">'+nm+'</option>');
      });
      as.innerHTML=h0.join(''); as.style.display='';
    } else { as.style.display='none' }
    // 清晰度：比源还高的档位没有意义（放大只会更糊更慢）。
    // 「原画转码」这一档是给「浏览器不认这个编码、但又不想降分辨率」的情况准备的。
    var sh=parseInt((d&&d.h)||VH||0,10)||0;
    var tiers=[[0,'画质：原画（能直通就直通，最快）'],
               [-1,'画质：原画转码（不用降分辨率，只换 H.264）'],
               [480,'画质：480p'], [720,'画质：720p'], [1080,'画质：1080p']];
    var qo=[];
    tiers.forEach(function(t){
      if(t[0]===0 || t[0]===-1 || !sh || t[0]<=sh) qo.push('<option value="'+t[0]+'">'+t[1]+'</option>');
    });
    if(qo.length>1){ qs.innerHTML=qo.join(''); qs.style.display=''; qs.value=String(QUAL) }
    else { qs.style.display='none' }
    if(hint) hint.textContent=(as.style.display===''||qs.style.display==='')?'':'单音轨 · 源已够清晰，无需转码';
  }
  (function bindTracks(){
    var as=document.getElementById('audsel'), qs=document.getElementById('qualsel');
    if(as) as.addEventListener('change', function(){
      var n=parseInt(this.value,10);
      AUD=isNaN(n)?-1:n;
      say('切换音轨，正在重起这条流…', 8000);
      restart(baseTime+v.currentTime, true);
    });
    if(qs) qs.addEventListener('change', function(){
      var n=parseInt(this.value,10);
      QUAL=isNaN(n)?0:n;
      var msg = QUAL===QUAL_TC ? '正在按原画分辨率转码（H.264，不降清晰度），首帧慢几秒…'
              : (QUAL ? ('切到 '+QUAL+'p，正在转码（首帧慢几秒）…')
                      : '切回原画直通（不转码），正在重起…');
      say(msg, 8000);
      restart(baseTime+v.currentTime, true);
    });
  })();

  var resumeTried=false;
  function tryResume(){
    if(resumeTried) return; resumeTried=true;
    fetch('/api/resume?hash='+H+'&index='+I).then(function(r){return r.json()}).then(function(d){
      var t=(d&&d.t)||0, dd=(d&&d.dur)||0;
      if(!t||!dd) return;
      if(t<20 || t>dd-15) return;      // 刚开头 / 快看完，都不值得续
      say('上次看到 '+fmtT(t)+'，接着播…', 6000);
      seekTo(t, true);
    }).catch(function(){});
  }

  var saveAt=0;
  function saveProgress(force){
    if(!dur||!isFinite(dur)||dur<=0) return;
    var t=baseTime+v.currentTime;
    if(!force && t<15) return;         // 片头几秒不算「看过了」
    var now=Date.now();
    if(!force && now-saveAt<9000) return;
    saveAt=now;
    try{
      fetch('/api/resume',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({hash:H,index:I,t:Math.floor(t),dur:Math.floor(dur)})});
    }catch(e){}
  }
  setInterval(function(){ if(!v.paused) saveProgress(false) }, 5000);
  window.addEventListener('beforeunload', function(){ saveProgress(true) });
  window.addEventListener('pagehide', function(){
    saveProgress(true);
    try{ v.pause(); v.removeAttribute('src'); v.load(); }catch(e){}
  });

  function autoNext(){
    var cb=document.getElementById('autonext');
    if(cb&&!cb.checked) return;
    saveProgress(true);
    fetch('/api/next?hash='+H+'&index='+I).then(function(r){return r.json()}).then(function(d){
      var n=d&&d.next;
      if(!n) return;
      say('下一集：'+String(n.name||'').split('/').pop(), 4000);
      setTimeout(function(){ location.href='/play/'+n.hash+'/'+n.index }, 1500);
    }).catch(function(){});
  }
  v.addEventListener('ended', autoNext);

  loadProbe(8);
})();
