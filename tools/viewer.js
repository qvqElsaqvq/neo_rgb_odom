/* 本地静态资源，无 CDN。JS 数学函数可通过 node 单独测试。 */
(function () {
  'use strict';
  function worldFromImu(q) {
    const norm = Math.hypot(...q);
    if (!Number.isFinite(norm) || norm < 1e-12) return null;
    const [x,y,z,w] = q.map(v => v / norm);
    // Hamilton xyzw 对应从 IMU 坐标系到世界系的主动旋转。
    return [[1-2*(y*y+z*z), 2*(x*y-z*w), 2*(x*z+y*w)],
            [2*(x*y+z*w), 1-2*(x*x+z*z), 2*(y*z-x*w)],
            [2*(x*z-y*w), 2*(y*z+x*w), 1-2*(x*x+y*y)]];
  }
  function floorIndex(points, t) {
    let lo=0, hi=points.length;
    while (lo<hi) { const mid=(lo+hi)>>>1; if (points[mid][0] <= t) lo=mid+1; else hi=mid; }
    return lo-1;
  }
  if (typeof module !== 'undefined' && module.exports) module.exports={worldFromImu,floorIndex};
  if (typeof document === 'undefined') return;
  window.DebugViewerMath={worldFromImu,floorIndex};
  const $=id=>document.getElementById(id), canvas=$('scene'), ctx=canvas.getContext('2d');
  const image=$('camera');
  let mode='live', info=null, points=[], pose=null, frame=null, lastSeq=0, selectedTime=0, end=0, start=0;
  let yaw=-0.8, elevation=0.65, scale=145, center=[0,0,0], follow=false, view='3d';
  let playing=false, anchorWall=0, anchorTime=0, seekVersion=0, lastSample=-Infinity;
  let initializedView=false, lastImageFile='', shownFrame=null, historyLimited=false, frameError=false;
  let exportBusy=false;
  let imageBusy=false, pendingImage=null, imageGeneration=0;
  const colors=['#f57575','#79d3a3','#7daef5'];
  const fmt=(v,n=3)=>Number.isFinite(v)?v.toFixed(n):'—';
  const dot=(a,b)=>a[0]*b[0]+a[1]*b[1]+a[2]*b[2];
  const add=(a,b)=>a.map((v,i)=>v+b[i]);
  async function get(url) {
    const abort=new AbortController(), timeout=setTimeout(()=>abort.abort(),5000);
    try { const r=await fetch(url,{cache:'no-store',signal:abort.signal});
      const data=await r.json(); if(!r.ok)throw Error(data.error||r.status); return data;
    } finally {clearTimeout(timeout);}
  }
  function selectedPoints() {return mode==='replay'?points.slice(0,floorIndex(points,selectedTime)+1):points;}
  function fit() {
    const list=selectedPoints(); if(!list.length)return;
    const lower=[Infinity,Infinity,Infinity], upper=[-Infinity,-Infinity,-Infinity];
    for(const p of list)for(let i=0;i<3;i++){lower[i]=Math.min(lower[i],p[i+1]);upper[i]=Math.max(upper[i],p[i+1]);}
    center=lower.map((v,i)=>(v/2+upper[i]/2));
    const span=Math.max(1,...upper.map((v,i)=>v-lower[i]));
    scale=Math.max(1,Math.min(1600,Math.min(canvas.clientWidth,canvas.clientHeight)/(span*1.5)));
    follow=false; $('follow').classList.remove('active'); draw();
  }
  function project(p,w,h,settings) {
    const {view,yaw,elevation,scale,center}=settings;
    let right,up;
    if(view==='xy'){right=[1,0,0];up=[0,1,0];}
    else if(view==='xz'){right=[1,0,0];up=[0,0,1];}
    else if(view==='yz'){right=[0,1,0];up=[0,0,1];}
    else {right=[-Math.sin(yaw),Math.cos(yaw),0];up=[-Math.sin(elevation)*Math.cos(yaw),-Math.sin(elevation)*Math.sin(yaw),Math.cos(elevation)];}
    const relative=p.map((v,i)=>v-center[i]);
    return [w/2+scale*dot(relative,right),h/2-scale*dot(relative,up)].map(v=>Number.isNaN(v)?-1000000:Math.max(-1000000,Math.min(1000000,v)));
  }
  // 页面与导出共用绘图函数；不读写 DOM，也不改变回放状态。
  function paintScene(ctx,w,h,drawPose,drawPoints,settings) {
    let {scale,center,follow}=settings;
    if(follow&&drawPose?.pose_valid)center=[drawPose.px,drawPose.py,drawPose.pz];
    settings={...settings,center};
    ctx.fillStyle='#101b24';ctx.fillRect(0,0,w,h);
    const pr=p=>project(p,w,h,settings);
    function line(a,b,color,width=1){const A=pr(a),B=pr(b);if(![...A,...B].every(Number.isFinite))return;
      ctx.strokeStyle=color;ctx.lineWidth=width;ctx.beginPath();ctx.moveTo(...A);ctx.lineTo(...B);ctx.stroke();}
    function axes(origin,R,length,suffix){for(let i=0;i<3;i++){
      const tip=add(origin,R.map(row=>row[i]*length));line(origin,tip,colors[i],2);
      const a=pr(origin),b=pr(tip),angle=Math.atan2(b[1]-a[1],b[0]-a[0]);
      ctx.fillStyle=colors[i];ctx.beginPath();ctx.moveTo(...b);ctx.lineTo(b[0]-7*Math.cos(angle-.45),b[1]-7*Math.sin(angle-.45));ctx.lineTo(b[0]-7*Math.cos(angle+.45),b[1]-7*Math.sin(angle+.45));ctx.fill();ctx.font='12px system-ui';ctx.fillText('XYZ'[i]+'_'+suffix,b[0]+5,b[1]-5);
    }}
    const identity=[[1,0,0],[0,1,0],[0,0,1]];
    const step=scale>280?.25:scale>100?.5:scale>40?1:scale>10?5:20;
    const base=center.map(v=>Math.floor(v/step)*step), radius=12*step;
    for(let k=-12;k<=12;k++){
      if(view==='xz'){line([base[0]+k*step,0,base[2]-radius],[base[0]+k*step,0,base[2]+radius],'#243543');line([base[0]-radius,0,base[2]+k*step],[base[0]+radius,0,base[2]+k*step],'#243543');}
      else if(view==='yz'){line([0,base[1]+k*step,base[2]-radius],[0,base[1]+k*step,base[2]+radius],'#243543');line([0,base[1]-radius,base[2]+k*step],[0,base[1]+radius,base[2]+k*step],'#243543');}
      else {line([base[0]+k*step,base[1]-radius,0],[base[0]+k*step,base[1]+radius,0],'#243543');line([base[0]-radius,base[1]+k*step,0],[base[0]+radius,base[1]+k*step,0],'#243543');}
    }
    axes([0,0,0],identity,.7,'G');
    const list=drawPoints;ctx.strokeStyle='#78cfc0';ctx.lineWidth=2;ctx.beginPath();
    list.forEach((p,i)=>{const a=pr(p.slice(1,4));if(a.every(Number.isFinite)){if(i===0)ctx.moveTo(...a);else ctx.lineTo(...a);}});ctx.stroke();
    if(drawPose?.pose_valid){
      const p=[drawPose.px,drawPose.py,drawPose.pz],R=worldFromImu([drawPose.qx,drawPose.qy,drawPose.qz,drawPose.qw]);
      if(R){
        for(const motor of [[.17,.17,0],[.17,-.17,0],[-.17,.17,0],[-.17,-.17,0]]){
          const tip=add(p,R.map(row=>dot(row,motor)));line(p,tip,'#d8e4ec',2);const a=pr(tip);ctx.strokeStyle='#d8e4ec';ctx.beginPath();ctx.arc(...a,Math.min(10,Math.max(3,.035*scale)),0,Math.PI*2);ctx.stroke();
        }
        axes(p,R,.38,'I');const c=pr(p);ctx.fillStyle='#e5edf3';ctx.beginPath();ctx.arc(...c,3,0,Math.PI*2);ctx.fill();
      }
    }
    return {step,pointCount:list.length};
  }
  function viewSettings(){return {view,yaw,elevation,scale,center:center.slice(),follow,referenceHeight:canvas.clientHeight};}
  function draw() {
    const w=canvas.clientWidth,h=canvas.clientHeight,dpr=window.devicePixelRatio||1;
    if(canvas.width!==Math.round(w*dpr)||canvas.height!==Math.round(h*dpr)){canvas.width=Math.round(w*dpr);canvas.height=Math.round(h*dpr);}
    ctx.setTransform(dpr,0,0,dpr,0,0);
    if(follow&&pose?.pose_valid)center=[pose.px,pose.py,pose.pz];
    const result=paintScene(ctx,w,h,pose,selectedPoints(),viewSettings());
    $('gridscale').textContent='网格 '+result.step+' m';
    $('pointcount').textContent=result.pointCount.toLocaleString()+' 点'+(mode==='live'?' / 最近窗口':'');
  }
  function updateTimeDifference() {
    $('timedelta').textContent=pose?.state_t!=null&&shownFrame?.device_t!=null?fmt(pose.state_t-shownFrame.device_t,6):'—';
  }
  function showFrame(next) {
    frame=next;
    if(!next){imageGeneration++;imageBusy=false;pendingImage=null;image.hidden=true;$('imagehint').hidden=false;$('imagehint').textContent=info?.meta?.record_images===false?'图像录制已关闭':'等待采样图像';lastImageFile='';shownFrame=null;updateTimeDifference();image.removeAttribute('src');$('frametime').textContent='当前时刻尚无已记录图像';return;}
    // 慢链路只保留最新待显示目标，不反复取消正在下载的 JPEG，避免长期无图。
    if(imageBusy){pendingImage=next.file===lastImageFile?null:next;return;}
    if(lastImageFile===next.file)return;
    lastImageFile=next.file;imageBusy=true;frameError=false;
    const imageMeta=next,ticket=++imageGeneration;
    function complete(){imageBusy=false;const newest=pendingImage;pendingImage=null;if(newest)showFrame(newest);}
    image.onload=()=>{if(ticket!==imageGeneration)return;
      image.hidden=false;$('imagehint').hidden=true;$('imagedim').textContent=image.naturalWidth+' × '+image.naturalHeight;
      $('frametime').textContent='曝光时间 '+fmt(imageMeta.device_t,6)+' s · seq '+imageMeta.source_seq;
      image.dataset.seq=String(imageMeta.seq);shownFrame=imageMeta;updateTimeDifference();complete();};
    image.onerror=()=>{if(ticket!==imageGeneration)return;frameError=true;shownFrame=null;updateTimeDifference();image.hidden=true;$('imagehint').hidden=false;$('imagehint').textContent='图像文件暂不可用';$('frametime').textContent=imageMeta.file+' · 读取失败';lastImageFile='';complete();};
    image.src='/'+next.file+'?session='+encodeURIComponent(info?.session||'');
  }
  function showPose(next,age=null) {
    pose=next;
    for(const [id,key] of [['px','px'],['py','py'],['pz','pz']])$(id).textContent=next?.pose_valid?fmt(next[key]):'—';
    $('speed').textContent=next?.source_seq || '—';
    $('statetime').textContent=fmt(next?.state_t,6);
    updateTimeDifference();
    $('quaternion').textContent='world_from_imu [x,y,z,w]  '+(next?[next.qx,next.qy,next.qz,next.qw].map(v=>fmt(v,5)).join('  '):'—')+(next?' · 位姿接收时间 '+fmt(next.camera_t,6)+' s':'');
    $('state').textContent=!next?'等待数据':!next.initialized?'等待初始化':!next.pose_valid?'位姿无效':age!==null&&age>2000?'输入已停止或处理停滞':'定位输出中';
    if(mode==='replay')$('state').textContent=next?(next.pose_valid?'回放中 · 有效位姿':'回放中 · 尚无有效位姿'):'此时刻无位姿';
    $('state').classList.toggle('error',!!(next?.initialized&&!next.pose_valid));
  }
  function notices(age=null) {
    const status=info?.status||{},messages=[];
    if(info?.meta?.demo)messages.push('当前为程序生成的演示数据，用于检查工具。');
    if(status.error)messages.push('录制错误：'+status.error);
    if(status.quota_reached)messages.push('本次录制已达到容量上限，定位可继续，但调试数据已停止新增。');
    if(status.dropped_poses||status.dropped_frames)messages.push('记录队列发生丢弃：位姿 '+(status.dropped_poses||0)+' 条，图像 '+(status.dropped_frames||0)+' 帧。');
    if(historyLimited)messages.push('实时窗口仅保留最近 10000 条记录；完整复盘请使用已保存文件。');
    if(info?.invalid_rows)messages.push('已跳过 '+info.invalid_rows+' 条无效或不完整记录。');
    if(mode==='live'&&status.closed)messages.push('记录器已关闭，当前显示最后一次输出。');
    if(mode==='live'&&age>2000)messages.push('已 '+fmt(age/1000,1)+' 秒没有新处理结果。');
    if(frameError)messages.push('当前图像读取失败，请检查复制是否完整。');
    $('notice').style.display=messages.length?'block':'none';$('notice').textContent=messages.join(' ');
    $('stats').textContent='已读取位姿 '+(info?.poses||0)+' 条 · 图像 '+(info?.frames||0)+' 帧 · 输入图像与状态分别显示时间戳 · 回放按板端接收时间配对';
  }
  function setPlaying(value){playing=value;anchorWall=performance.now();anchorTime=selectedTime;$('play').textContent=value?'暂停':'播放';}
  async function pump(){
    try{
      if(exportBusy){setTimeout(pump,100);return;}
      if(mode==='live'){
        const data=await get('/api/live?after='+lastSeq);info=data.info;historyLimited ||= data.history_limited;
        for(const p of data.poses){lastSeq=Math.max(lastSeq,p.seq);if(p.pose_valid){const previous=points.at(-1);if(!previous||p.seq!==previous[4])points.push([p.camera_t,p.px,p.py,p.pz,p.seq]);}}
        if(points.length>10000)points.splice(0,points.length-10000);
        // 绘图点只用前四列，第五列为会话内的位姿序号。
        showPose(data.latest_pose,data.packet_age_ms);showFrame(data.frame);notices(data.packet_age_ms);
      }else{
        if(playing){selectedTime=Math.min(end,anchorTime+(performance.now()-anchorWall)/1000*Number($('rate').value));if(selectedTime>=end)setPlaying(false);}
        $('seek').value=String(selectedTime);$('clock').textContent=fmt(selectedTime,3)+' / '+fmt(end,3)+' s';
        if(selectedTime!==lastSample){const version=seekVersion,target=selectedTime;const data=await get('/api/sample?t='+encodeURIComponent(target));
          if(version===seekVersion&&!exportBusy){showPose(data.pose);showFrame(data.frame);lastSample=target;notices();}}
      }
      if(!initializedView&&pose?.pose_valid&&points.length>2){fit();initializedView=true;}
      draw();
    }catch(error){$('state').textContent='连接中断 / '+error.message;$('state').classList.add('error');}
    setTimeout(pump,100);
  }
  let dragging=null;
  canvas.addEventListener('pointerdown',e=>{if(exportBusy)return;dragging=[e.clientX,e.clientY];canvas.setPointerCapture(e.pointerId);});
  canvas.addEventListener('pointermove',e=>{if(!dragging)return;yaw-=(e.clientX-dragging[0])*.008;elevation=Math.max(.03,Math.min(1.54,elevation+(e.clientY-dragging[1])*.008));dragging=[e.clientX,e.clientY];draw();});
  canvas.addEventListener('pointerup',()=>dragging=null);canvas.addEventListener('pointercancel',()=>dragging=null);
  canvas.addEventListener('wheel',e=>{e.preventDefault();if(exportBusy)return;scale=Math.max(1,Math.min(3000,scale*Math.exp(-e.deltaY*.001)));draw();},{passive:false});
  for(const name of ['3d','xy','xz','yz'])$('view'+name).onclick=()=>{view=name;for(const n of ['3d','xy','xz','yz'])$('view'+n).classList.toggle('active',n===name);draw();};
  $('fit').onclick=fit;$('follow').onclick=()=>{follow=!follow;$('follow').classList.toggle('active',follow);draw();};
  $('reset').onclick=()=>{yaw=-.8;elevation=.65;scale=145;center=[0,0,0];follow=false;$('follow').classList.remove('active');draw();};
  $('play').onclick=()=>{if(selectedTime>=end){selectedTime=start;seekVersion++;lastSample=-Infinity;showPose(null);showFrame(null);}setPlaying(!playing);};
  $('rate').onchange=()=>{anchorWall=performance.now();anchorTime=selectedTime;};
  $('seek').oninput=()=>{setPlaying(false);selectedTime=Number($('seek').value);seekVersion++;lastSample=-Infinity;showPose(null);showFrame(null);$('imagehint').textContent='正在加载所选时刻';draw();};
  new ResizeObserver(draw).observe(canvas);
  (async()=>{
    try{info=await get('/api/info');mode=info.mode;$('mode').textContent=mode.toUpperCase();$('session').textContent=info.session;
      if(mode==='replay'){
        start=info.start;end=info.end;selectedTime=start;$('timeline').hidden=false;$('seek').min=start;$('seek').max=end;$('seek').value=start;
        const data=await get('/api/trajectory');points=data.points;
      }
      window.NeoReplay={
        getInfo:()=>info,
        currentTime:()=>selectedTime,
        snapshot:()=>({settings:viewSettings(),points:points.slice()}),
        paintScene,
        lockForExport:()=>{
          setPlaying(false);seekVersion++;dragging=null;exportBusy=true;
          for(const id of ['view3d','viewxy','viewxz','viewyz','fit','follow','reset','play','rate','seek'])$(id).disabled=true;
        },
        unlockAfterExport:()=>{
          exportBusy=false;lastSample=-Infinity;
          for(const id of ['view3d','viewxy','viewxz','viewyz','fit','follow','reset','play','rate','seek'])$(id).disabled=false;
          draw();
        }
      };
      pump();
    }catch(error){$('state').textContent='无法打开记录 / '+error.message;$('state').classList.add('error');}
  })();
})();
