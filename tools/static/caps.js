
// ---- 解码能力自检（列表页和播放页共用）--------------------------------------
// 同一个文件在不同机器上结论不同：HEVC 要先装系统 HEVC 扩展、还得 GPU 能解；
// 10bit 又是另一档。所以「能不能播」只能问浏览器自己，服务端只说「是什么编码」。
// MediaSource.isTypeSupported 最准（Chrome 会真去问平台解码器），
// canPlayType 只在没有 MSE 的环境兜底。
var CAPS=(function(){
  var v=document.createElement('video'), ms=window.MediaSource||window.ManagedMediaSource;
  function t(m){
    try{ if(ms&&ms.isTypeSupported) return !!ms.isTypeSupported(m) }catch(e){}
    try{ return !!v.canPlayType(m) }catch(e){}
    return false
  }
  return {
    h264  : t('video/mp4; codecs="avc1.640028"'),
    hevc8 : t('video/mp4; codecs="hvc1.1.6.L120.B0"'),   // Main 8bit
    hevc10: t('video/mp4; codecs="hvc1.2.4.L153.B0"'),   // Main10（4K 常见）
    av1   : t('video/mp4; codecs="av01.0.08M.08"'),
    vp9   : t('video/mp4; codecs="vp09.00.10.08"')
  }
})();

var TS_EXT=/^\.(m2ts|mts|ts|mpg|mpeg)$/i;

// 三档：good=零转码直接放；slow=服务端转 H.264 能看；bad=转了也放不了
function verdict(d){
  if(!d) return {c:'wait',t:'—',tip:''};
  if(d.state==='pending') return {c:'wait',t:'检测中…',tip:'正在读文件头识别编码，通常几秒'};
  if(d.state==='none') return {c:'bad',t:'没有视频',tip:'这个种子里没有可播放的视频文件'};
  if(d.state==='nodata') return {c:'wait',t:'未下载',tip:'文件还没下到能探测头部的位置，下一点才能判断'};
  if(d.state==='fail') return {c:'wait',t:'探测失败',tip:'读不到文件头：可能还没下完，或文件本身有问题'};
  if(d.state==='err') return {c:'wait',t:'查询失败',tip:'qB 没有响应'};

  var v=(d.v||'').toLowerCase(), pix=(d.pix||'').toLowerCase(), h=d.h||0;
  // pix 探不出来时对 HEVC 按 10bit 处理：乐观判断的代价是用户点开就黑屏，
  // 保守判断最多是多走一次转码。
  var ten=/p010|10le|10be|12le/.test(pix)||(v==='hevc'&&!pix);
  var nm=(d.name||'').split('/').pop();
  var tag=nm+(nm?'\n':'')+'编码 '+(v?v.toUpperCase():'未知')+(ten?' 10bit':'')
          +(h?' · '+(d.w||'?')+'x'+h:'')+(d.a?' · 音频 '+d.a.toUpperCase():'');

  // TS/M2TS 没下完必然黑屏：这两个格式没有全局索引，先读文件尾才能算时长
  if(TS_EXT.test(d.ext||'')&&(d.progress==null||d.progress<0.999))
    return {c:'bad',t:'TS 不能边播',
      tip:tag+'\n\nTS/M2TS 要先读到文件尾才能算时长，没下完这一步必然失败、一个包都吐不出来。等它下完再看。'};

  var direct = v==='h264' ? (!ten && CAPS.h264)
             : v==='hevc' ? (ten?CAPS.hevc10:CAPS.hevc8)
             : v==='av1'  ? CAPS.av1
             : (v==='vp9'||v==='vp8') ? CAPS.vp9
             : false;
  if(direct) return {c:'good',t:'可直接播放',
    tip:tag+'\n\n这个浏览器能原生解码 → 零转码、秒开、可随意拖。'};

  if(h>1080) return {c:'bad',t:'放不了',
    tip:tag+'\n\n浏览器解不了这个编码，只能软转 x264 并降到 1080p；4K 实测只有 0.3~0.6x，追不上播放速度，会一直缓冲。'};

  return {c:'slow',t:'需要转码',
    tip:tag+'\n\n浏览器解不了这个编码，服务端会实时转成 H.264/AAC。1080p 以内一般能流畅，但会吃 CPU。'};
}

function setBadge(el,x){
  if(!el) return;
  el.className='bdg '+x.c; el.textContent=x.t; el.title=x.tip||'';
}
