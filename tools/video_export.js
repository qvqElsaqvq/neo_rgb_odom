/* 离线逐帧导出：共享页面轨迹渲染器，固定源时间取样，提交合成 PNG 给本机 FFmpeg。
   无 CDN、无屏幕录制权限，导出速度不会改变输出视频的时间轴。 */
(function () {
  'use strict';
  const $=id=>document.getElementById(id);
  const fmt=(v,n=3)=>Number.isFinite(v)?v.toFixed(n):'—';
  const C={bg:'#0d151c',panel:'#141f29',line:'#293946',text:'#e5edf3',muted:'#9aafbd',accent:'#79d3bd'};
  let bridge,info,active=null,capabilities=null;

  async function request(url,body,signal,timeoutMs=20000){
    const controller=new AbortController(),abort=()=>controller.abort();
    if(signal?.aborted)controller.abort();
    signal?.addEventListener('abort',abort,{once:true});
    const timer=setTimeout(abort,timeoutMs);
    try{
      const options={cache:'no-store',signal:controller.signal};
      if(body!==undefined){options.method='POST';options.headers={'Content-Type':body instanceof Blob?'image/png':'application/json'};options.body=body instanceof Blob?body:JSON.stringify(body);}
      const response=await fetch(url,options),data=await response.json();
      if(!response.ok)throw Error(data.error||('HTTP '+response.status));
      return data;
    }finally{clearTimeout(timer);signal?.removeEventListener('abort',abort);}
  }
  function message(text,error=false){$('export-status').textContent=text;$('export-status').classList.toggle('error',error);}
  function options(){
    const [width,height]=$('export-size').value.split('x').map(Number);
    const result={start:Number($('export-start').value),end:Number($('export-end').value),
      fps:Number($('export-fps').value),speed:Number($('export-speed').value),width,height};
    if(!$('export-start').value||!$('export-end').value||!Object.values(result).every(Number.isFinite))throw Error('请输入有效的开始和结束时间。');
    if(result.start<info.start-1e-6||result.end>info.end+1e-6||result.end<=result.start)throw Error('时间范围必须在本次记录内，且结束时间大于开始时间。');
    result.start=Math.max(info.start,result.start);result.end=Math.min(info.end,result.end);
    const count=Math.max(1,Math.ceil((result.end-result.start)*result.fps/result.speed-1e-9))+1;
    if(count>capabilities.max_frames)throw Error('超过 54000 帧，请缩短范围、降低帧率或提高视频倍率。');
    return result;
  }
  function estimate(){
    if(active||!capabilities?.available)return;
    try{const v=options(),count=Math.max(1,Math.ceil((v.end-v.start)*v.fps/v.speed-1e-9))+1;
      message('预计视频 '+fmt(count/v.fps,2)+' 秒 · '+count+' 帧 · MP4 / H.264 · 无音频。');
    }catch(e){message(e.message,true);}
  }
  function fullRange(){for(const name of ['start','end'])$('export-'+name).value=fmt(info[name],6);estimate();}
  function checkCancelled(task){if(task.cancelled)throw new DOMException('导出已取消','AbortError');}
  async function loadImage(task,frame){
    if(!frame){task.imageKey='';task.image=null;return null;}
    if(task.imageKey===frame.file)return task.image;
    task.imageKey=frame.file;
    const image=new Image();
    try{
      await new Promise((resolve,reject)=>{
        const stop=()=>{cleanup();image.src='';reject(new DOMException('导出已取消','AbortError'));};
        const timer=setTimeout(()=>{cleanup();image.src='';reject(Error('加载图像超时：'+frame.file));},15000);
        function cleanup(){clearTimeout(timer);task.abort.signal.removeEventListener('abort',stop);image.onload=null;image.onerror=null;}
        image.onload=()=>{cleanup();resolve();};
        image.onerror=()=>{cleanup();reject(Error('图像文件缺失或无法读取：'+frame.file+'。请确认数据复制完整后重试。'));};
        task.abort.signal.addEventListener('abort',stop,{once:true});
        if(task.cancelled){stop();return;}
        image.src='/'+frame.file+'?session='+encodeURIComponent(info.session);
      });
      task.image=image;return image;
    }catch(e){task.imageKey='';task.image=null;throw e;}
  }
  function text(ctx,value,x,y,size=14,color=C.muted,mono=false,maxWidth){
    ctx.fillStyle=color;ctx.font=size+'px '+(mono?'ui-monospace,monospace':'system-ui,"Noto Sans CJK SC",sans-serif');
    if(maxWidth===undefined)ctx.fillText(value,x,y);else ctx.fillText(value,x,y,maxWidth);
  }
  function panel(ctx,x,y,w,h,title,right=''){
    ctx.fillStyle=C.panel;ctx.fillRect(x,y,w,h);ctx.strokeStyle=C.line;ctx.lineWidth=1;ctx.strokeRect(x+.5,y+.5,w-1,h-1);
    ctx.beginPath();ctx.moveTo(x,y+44);ctx.lineTo(x+w,y+44);ctx.stroke();
    text(ctx,title,x+16,y+28,16,C.text);
    if(right){ctx.textAlign='right';text(ctx,right,x+w-16,y+28,13);ctx.textAlign='left';}
  }
  function render(task,sample,camera,timestamp){
    const canvas=task.canvas,ctx=task.ctx,{width,height}=task.job.options;
    // 固定 16:9 版式；不依赖浏览器窗口或系统缩放比例。
    ctx.setTransform(width/1600,0,0,height/900,0,0);ctx.fillStyle=C.bg;ctx.fillRect(0,0,1600,900);
    text(ctx,'RoboBaton Neo / 离线回放',16,30,22,C.text);
    text(ctx,info.session,16,52,12,C.muted,false,1120);
    ctx.textAlign='right';text(ctx,fmt(timestamp,3)+' s  /  '+fmt(task.job.options.end,3)+' s',1584,30,18,C.accent,true);
    text(ctx,task.job.options.speed+'× · '+task.job.options.fps+' FPS'+(info.meta?.demo?' · DEMO 合成数据':''),1584,52,12);ctx.textAlign='left';
    const x=16,y=68,gap=16,h=782,lw=900,rx=x+lw+gap,rw=1600-16-rx;
    const pose=sample.pose,valid=!!pose?.pose_valid;
    const points=task.snapshot.points.slice(0,window.DebugViewerMath.floorIndex(task.snapshot.points,timestamp)+1);
    panel(ctx,x,y,lw,h,'轨迹与 IMU 坐标轴',points.length.toLocaleString()+' 点 · '+task.snapshot.settings.view.toUpperCase());
    const sceneH=h-44-72;
    ctx.save();ctx.translate(x+1,y+44);ctx.beginPath();ctx.rect(0,0,lw-2,sceneH);ctx.clip();
    const settings={...task.snapshot.settings,scale:task.snapshot.settings.scale*sceneH/Math.max(1,task.snapshot.settings.referenceHeight)};
    const scene=bridge.paintScene(ctx,lw-2,sceneH,pose,points,settings);
    text(ctx,'X 红',14,sceneH-18,13,'#f57575');text(ctx,'Y 绿',66,sceneH-18,13,'#79d3a3');text(ctx,'Z 蓝',118,sceneH-18,13,'#7daef5');
    text(ctx,'网格 '+scene.step+' m',177,sceneH-18,13);ctx.restore();
    text(ctx,'局部世界系，原点取自 Neo 初始化。',x+16,y+h-43,13);
    text(ctx,'IMU → 世界系 · '+(valid?'有效位姿':pose?.initialized?'位姿无效':'等待初始化')+(settings.follow?' · 跟随机体':''),x+16,y+h-19,13,valid?C.muted:'#ddc592');

    panel(ctx,rx,y,rw,h,'Neo 彩色图像',camera?camera.naturalWidth+' × '+camera.naturalHeight:'无采样图像');
    const iy=y+44,ih=rw/1.6;
    ctx.fillStyle='#080e13';ctx.fillRect(rx+1,iy,rw-2,ih);
    if(camera){const ratio=Math.min((rw-2)/camera.naturalWidth,ih/camera.naturalHeight),iw=camera.naturalWidth*ratio,ch=camera.naturalHeight*ratio;
      ctx.drawImage(camera,rx+(rw-iw)/2,iy+(ih-ch)/2,iw,ch);
    }else{text(ctx,info.meta?.record_images===false?'本次记录未保存图像':'当前时刻尚无已记录图像',rx+22,iy+ih/2,18);}
    const f=sample.frame,fy=iy+ih;
    text(ctx,f?'曝光时间 '+fmt(f.device_t,6)+' s · seq '+f.source_seq:'曝光时间 — · seq —',rx+14,fy+24,13,C.muted,true,rw-28);
    const my=fy+38,cw=rw/3,rh=78;
    const values=[['X / m',valid?fmt(pose.px):'—'],['Y / m',valid?fmt(pose.py):'—'],['Z / m',valid?fmt(pose.pz):'—'],
      ['位姿源序号',pose?.source_seq || '—'],
      ['状态时间 / s',fmt(pose?.state_t,6)],['状态－显示图像 / s',pose?.state_t!=null&&f?.device_t!=null?fmt(pose.state_t-f.device_t,6):'—']];
    for(let k=0;k<6;k++){const xx=rx+(k%3)*cw,yy=my+Math.floor(k/3)*rh;ctx.strokeStyle=C.line;ctx.strokeRect(xx,yy,cw,rh);
      text(ctx,values[k][0],xx+12,yy+25,12,C.muted,false,cw-24);text(ctx,values[k][1],xx+12,yy+54,20,C.text,true,cw-24);}
    const qy=my+2*rh;
    text(ctx,'world_from_imu [x,y,z,w]',rx+14,qy+27,13);
    text(ctx,pose?[pose.qx,pose.qy,pose.qz,pose.qw].map(v=>fmt(v,5)).join('  '):'—',rx+14,qy+53,15,C.text,true,rw-28);
    text(ctx,'位姿接收时间 '+fmt(pose?.camera_t,6)+' s',rx+14,qy+79,13,C.muted,true,rw-28);
    text(ctx,'按记录时间取最近的历史状态与图像；未插值，未补拍。',16,879,13);
    ctx.textAlign='right';text(ctx,'轨迹来自估计器输出 · '+width+' × '+height,1584,879,13);ctx.textAlign='left';
    return new Promise((resolve,reject)=>canvas.toBlob(blob=>blob?resolve(blob):reject(Error('浏览器生成视频帧失败')),'image/png'));
  }
  async function cancel(){
    const task=active;if(!task||task.cancelled)return;
    task.cancelled=true;task.abort.abort();$('export-cancel').disabled=true;message('正在取消导出…');
    if(task.job)try{await request('/api/export/'+task.job.id+'/cancel',{});}catch(e){message('取消请求未完成：'+e.message+'。关闭查看服务也会清理临时导出。',true);}
  }
  async function start(){
    if(active)return;
    let settings;try{settings=options();}catch(e){message(e.message,true);return;}
    const task={abort:new AbortController(),cancelled:false,job:null,snapshot:bridge.snapshot(),imageKey:'',image:null};
    active=task;bridge.lockForExport();$('export-settings').disabled=true;$('export-go').disabled=true;
    $('export-cancel').hidden=false;$('export-cancel').disabled=false;$('export-progress').hidden=false;$('export-progress').value=0;
    // 上一次成功导出的链接一直保留，直到有新视频完成。
    let success=false;
    try{
      message('正在启动 MP4 导出…');
      // 开始请求不绑定取消信号，以便取消时仍能拿到作业 ID 并清理进程。
      task.job=await request('/api/export/start',settings);checkCancelled(task);
      task.canvas=document.createElement('canvas');task.canvas.width=settings.width;task.canvas.height=settings.height;task.ctx=task.canvas.getContext('2d',{alpha:false});
      await document.fonts?.ready;checkCancelled(task);
      const plan=task.job.options,started=performance.now();
      for(let i=0;i<plan.frame_count;i++){
        checkCancelled(task);
        const t=Math.min(plan.end,plan.start+i*plan.speed/plan.fps);
        const sample=await request('/api/sample?t='+encodeURIComponent(t),undefined,task.abort.signal);
        const image=await loadImage(task,sample.frame);checkCancelled(task);
        const blob=await render(task,sample,image,t);checkCancelled(task);
        await request('/api/export/'+task.job.id+'/frame?index='+i+'&t='+encodeURIComponent(t),blob,task.abort.signal,60000);
        const elapsed=(performance.now()-started)/1000,remaining=elapsed/(i+1)*(plan.frame_count-i-1);
        $('export-progress').value=(i+1)/plan.frame_count;
        message('生成 '+(i+1)+' / '+plan.frame_count+' 帧 · '+Math.floor((i+1)/plan.frame_count*100)+'% · 预计剩余 '+fmt(remaining,0)+' 秒');
      }
      checkCancelled(task);message('画面已全部生成，正在封装 MP4…');
      const done=await request('/api/export/'+task.job.id+'/finish',{},task.abort.signal,150000);checkCancelled(task);
      const link=$('export-download');link.href=done.download_url;link.download=done.file_name;link.hidden=false;link.textContent='下载 MP4（'+fmt(done.bytes/1048576,1)+' MB）';
      success=true;message('导出完成：'+fmt(plan.video_duration,2)+' 秒。已开始下载，也可点击“下载 MP4”再次保存。');link.click();
    }catch(e){
      message(task.cancelled?'已取消导出，回放仍停留在原时刻。':(e.name==='AbortError'?'请求超时或连接中断，请重试。':'导出失败：'+e.message),!task.cancelled);
    }finally{
      if(!success&&task.job)try{await request('/api/export/'+task.job.id+'/cancel',{});}catch(e){/* 服务退出时由后端清理；避免掩盖原错误。 */}
      task.canvas=null;active=null;bridge.unlockAfterExport();$('export-settings').disabled=false;$('export-go').disabled=!capabilities?.available;
      $('export-cancel').hidden=true;$('export-progress').hidden=true;
    }
  }
  async function initialize(){
    bridge=window.NeoReplay;if(!bridge){setTimeout(initialize,100);return;}
    info=bridge.getInfo();if(info.mode!=='replay')return;
    $('video-export').hidden=false;fullRange();
    $('export-mark-start').onclick=()=>{$('export-start').value=fmt(bridge.currentTime(),6);estimate();};
    $('export-mark-end').onclick=()=>{$('export-end').value=fmt(bridge.currentTime(),6);estimate();};
    $('export-full').onclick=fullRange;$('export-settings').addEventListener('input',estimate);$('export-settings').addEventListener('change',estimate);
    $('export-go').onclick=start;$('export-cancel').onclick=cancel;
    try{capabilities=await request('/api/export/capabilities');$('export-go').disabled=!capabilities.available;
      if(capabilities.available)estimate();else message(capabilities.error,true);
    }catch(e){message('无法检查导出功能：'+e.message,true);}
  }
  window.addEventListener('pagehide',()=>{
    if(active?.job)navigator.sendBeacon('/api/export/'+active.job.id+'/cancel',new Blob(['{}'],{type:'application/json'}));
  });
  initialize();
})();
