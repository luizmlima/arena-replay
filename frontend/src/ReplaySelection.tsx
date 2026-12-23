import {useEffect,useRef,useState} from 'react';
import {clock} from './timeline.mjs';
import TrimSlider from './TrimSlider';
import {Notice} from './Feedback';
import {friendlyError} from './feedback.mjs';
import {clipBounds,createClipPlayback} from './clipPlayback.mjs';
import {moveMarker,quickRange,previewRange,playbackOffset,trackSpan} from './selection.mjs';
type Range={start:number;end:number};
type Props={court:string;window:Range;range:Range;cart:Range[];onRange:(range:Range)=>void;requestPreview:(court:string,start:number,end:number,signal:AbortSignal)=>Promise<{url:string}>};
type Preview=Range&{url:string};
const elapsed=(s:number)=>`${Math.floor(s/60)}:${String(Math.floor(s%60)).padStart(2,'0')}`;
export default function ReplaySelection({court,window:recording,range,cart,onRange,requestPreview}:Props){
 const duration=(recording.end-recording.start)/1000;
 const [cursor,setCursor]=useState(0),[preview,setPreview]=useState<Preview|null>(null),[busy,setBusy]=useState(false),[player,setPlayer]=useState<'loading'|'ready'|'buffering'|'error'>('loading'),[metadata,setMetadata]=useState(false),[position,setPosition]=useState(0),[error,setError]=useState('');
 const [wholeScale,setWholeScale]=useState(false);
 const [cancelled,setCancelled]=useState(false);
 const [selectionMode,setSelectionMode]=useState(false);
 const video=useRef<HTMLVideoElement>(null),pending=useRef<AbortController|null>(null);
 const mode=useRef(false),playback=useRef(createClipPlayback());
 useEffect(()=>()=>{pending.current?.abort();pending.current=null;},[]);
 const time=(offset:number)=>clock(recording.start+offset*1000);
 const absolute={start:recording.start+range.start*1000,end:recording.start+range.end*1000};
 const selectedSpan=trackSpan(absolute,recording);
 const loadedSpan=preview&&trackSpan({start:recording.start+preview.start*1000,end:recording.start+preview.end*1000},recording);
 const canMark=!!preview&&metadata&&player!=='error';
 const inPreview=!!preview&&range.start>=preview.start&&range.end<=preview.end;
 const shortSelection=range.end-range.start<=60;
 const availableBounds=canMark&&video.current?clipBounds(range,preview,video.current.duration):null;
 const closeScale=!!preview&&inPreview&&!wholeScale;
 const scope=closeScale&&preview?{start:preview.start,end:preview.end}:{start:0,end:duration};
 const savedOffsets=cart.map(r=>({start:(r.start-recording.start)/1000,end:(r.end-recording.start)/1000}));
 function seekTo(offset:number){const v=video.current;if(!v||!canMark||!preview||offset<preview.start||offset>preview.end||!Number.isFinite(v.duration))return;v.currentTime=Math.min(v.duration,Math.max(0,offset-preview.start));sync();}
 function switchMode(selected:boolean){mode.current=selected;setSelectionMode(selected);playback.current.reset();}
 function updateRange(next:Range){
   if(next.start===range.start&&next.end===range.end)return;
   video.current?.pause();switchMode(next.end-next.start<=60);onRange(next);
 }
 function change(which:'start'|'end',n:number){updateRange(moveMarker(range,which,n,duration));}
 function currentBounds(v:HTMLVideoElement){return clipBounds(range,preview,v.duration);}
 function checkPlayback(){const v=video.current;if(v&&mode.current)playback.current.tick(v,currentBounds(v));}
 function handlePlay(){const v=video.current;if(v&&mode.current)playback.current.start(v,currentBounds(v));}
 // timeupdate is intentionally retained as a fallback when animation frames are throttled.
 useEffect(()=>{
   const v=video.current;if(!v||!selectionMode||!preview)return;
   let frame:number|null=null;
   function stop(){if(frame!==null){cancelAnimationFrame(frame);frame=null;}}
   function loop(){frame=null;if(!v||v.paused||!mode.current)return;playback.current.tick(v,clipBounds(range,preview,v.duration));if(!v.paused)frame=requestAnimationFrame(loop);}
   function run(){stop();frame=requestAnimationFrame(loop);}
   v.addEventListener('play',run);v.addEventListener('pause',stop);v.addEventListener('ended',stop);
   if(!v.paused)run();
   return()=>{stop();v.removeEventListener('play',run);v.removeEventListener('pause',stop);v.removeEventListener('ended',stop);};
 },[preview,range.start,range.end,selectionMode]);
 function playSelection(){
   if(!shortSelection||busy)return;
   const v=video.current,bounds=v&&canMark?currentBounds(v):null;
   if(!v||!bounds){void load(range.start,true);return;}
   switchMode(true);playback.current.start(v,bounds);
   void v.play().catch(()=>{/* Native play remains available if autoplay is blocked. */});
 }
 async function load(at=cursor,selected=false){
   if(pending.current)return;
   const next=previewRange(at,duration),controller=new AbortController();pending.current=controller;
   video.current?.pause();switchMode(selected);setCursor(next.start);setWholeScale(false);setBusy(true);setError('');setCancelled(false);setPreview(null);setMetadata(false);setPlayer('loading');setPosition(next.start);
   try{const result=await requestPreview(court,recording.start+next.start*1000,recording.start+next.end*1000,controller.signal);
     if(!controller.signal.aborted)setPreview({...next,url:result.url});
   }catch(e){if(!controller.signal.aborted)setError(friendlyError(e,'preview'));}
   finally{if(pending.current===controller){pending.current=null;setBusy(false);}}
 }
 function cancel(){pending.current?.abort();pending.current=null;setBusy(false);setCancelled(true);setError('');}
 function sync(){if(video.current&&preview)setPosition(playbackOffset(preview,video.current.currentTime));}
 function seek(delta:number){const v=video.current;if(!v||!canMark||!preview||!Number.isFinite(v.duration))return;v.currentTime=Math.max(0,Math.min(v.duration,preview.end-preview.start,v.currentTime+delta));sync();}
 function mark(which:'start'|'end'){if(video.current&&preview&&canMark)change(which,playbackOffset(preview,video.current.currentTime));}
 return <div className="replaySelection selectionCompact">
   <div className="previewPicker">
     <label htmlFor="preview-cursor">Assistir a partir de <strong>{time(cursor)}</strong></label>
     <input id="preview-cursor" type="range" min="0" max={Math.max(0,duration-1)} step="1" value={cursor} disabled={busy||duration<=1} aria-valuetext={time(cursor)} onChange={e=>setCursor(Number(e.target.value))}/>
     {busy?<button type="button" className="secondary" onClick={cancel}>Parar de esperar</button>:<button type="button" className="secondary" onClick={()=>void load()}>{preview?'Assistir neste horário':'Assistir prévia'}</button>}
     {error&&<Notice kind="error">{error}</Notice>}{cancelled&&<Notice kind="info">Espera interrompida neste aparelho. O servidor pode continuar preparando a prévia.</Notice>}
   </div>
   <div className="player replayPlayer">
     {preview?<><video key={preview.url} ref={video} src={preview.url} controls playsInline preload="metadata"
       onLoadStart={()=>{setMetadata(false);setPlayer('loading');}}
       onLoadedMetadata={()=>{setMetadata(true);const v=video.current;if(v&&mode.current){const bounds=currentBounds(v);if(bounds)v.currentTime=bounds.start;}sync();}}
       onCanPlay={()=>setPlayer('ready')} onPlaying={()=>setPlayer('ready')} onWaiting={()=>setPlayer('buffering')}
       onPlay={handlePlay} onEnded={()=>{if(mode.current)playback.current.ended();sync();}}
       onTimeUpdate={()=>{checkPlayback();sync();}} onSeeked={()=>{checkPlayback();sync();}} onError={()=>{setPlayer('error');setMetadata(false);}}/>
       {(player==='loading'||player==='buffering')&&<div className="playerOverlay" role="status"><span className="replaySpinner" aria-hidden="true"/>Carregando vídeo…</div>}</>:
       <div className="placeholder" role="status">{busy?<><span className="replaySpinner" aria-hidden="true"/><p>Preparando prévia…</p><small>Se o servidor estiver ocupado, tentaremos novamente.</small></>:<><span aria-hidden="true">▶</span><p>Escolha um horário e assista.</p><small>Prévia protegida de até 60 segundos.</small></>}</div>}
   </div>
   {preview&&<div className="previewNow"><small>Prévia: {time(preview.start)} – {time(preview.end)}</small><strong>{time(position)}</strong></div>}
   {preview&&player==='error'&&<Notice kind="error" onRetry={()=>void load(preview.start,mode.current)}>Não foi possível reproduzir esta prévia.</Notice>}
   <h3 className="compactHeading">Selecione sua jogada</h3>
   <div className="trimScale"><small>{closeScale?'Ajustando na prévia':'Gravação completa'}</small>{preview&&(inPreview?<button type="button" className="quiet" onClick={()=>setWholeScale(closeScale)}>{closeScale?'Ver bloco inteiro':'Ajustar na prévia'}</button>:<button type="button" className="quiet" onClick={()=>{updateRange(quickRange(preview.start,Math.min(30,preview.end-preview.start),duration));switchMode(true);setWholeScale(false);}}>Selecionar nesta prévia</button>)}</div>
   <TrimSlider range={range} scope={scope} saved={savedOffsets} position={preview?position:null} labelTime={time} onRange={updateRange} onDragStart={()=>video.current?.pause()} onSeek={seekTo}/>
   <small className="trimHint">Arraste as duas pontas para escolher a jogada.</small>
   <div className="selectionSummary" aria-live="polite"><div><small>Trecho selecionado</small><strong>{time(range.start)} – {time(range.end)}</strong></div><b>{elapsed(range.end-range.start)}</b></div>
   {shortSelection?<div className="clipPlaybackControls">
     <button type="button" className="secondary clipPlayButton" disabled={busy||!!preview&&inPreview&&!metadata&&player!=='error'} onClick={playSelection}>{availableBounds?'▶ Reproduzir jogada':'Carregar prévia da jogada'}</button>
     {preview&&selectionMode&&<button type="button" className="quiet clipFullButton" onClick={()=>{video.current?.pause();switchMode(false);}}>Voltar à prévia completa</button>}
     {selectionMode&&<small role="status">{availableBounds?'Modo jogada · reprodução limitada ao recorte.':'Carregue a prévia da jogada para conferir o trecho selecionado.'}</small>}
   </div>:<small className="trimHint">A prévia permite conferir até 60 segundos por vez. Você pode selecionar e comprar trechos maiores.</small>}
   <details className="fineSelection">
     <summary>Ajuste fino</summary>
     <div className="fineContents">
       <small>Altere o trecho mesmo sem abrir uma prévia.</small>
   <div className="markControls"><button type="button" className="markPosition" disabled={!canMark} onClick={()=>mark('start')}>Marcar início</button><button type="button" className="markPosition" disabled={!canMark} onClick={()=>mark('end')}>Marcar fim</button></div>
       <div className="selectionTrack" aria-hidden="true">
         {cart.map(r=>{const span=trackSpan(r,recording);return span&&<span key={r.start} className="trackSaved" style={{left:`${span.left}%`,width:`${span.width}%`}}/>;})}
         {loadedSpan&&<span className="trackPreview" style={{left:`${loadedSpan.left}%`,width:`${loadedSpan.width}%`}}/>}
         {selectedSpan&&<span className="trackCurrent" style={{left:`${selectedSpan.left}%`,width:`${selectedSpan.width}%`}}/>}
       </div>
       <div className="rangeLabels"><span>{time(0)}</span><span>{time(duration)}</span></div>
       <div className="trackLegend"><span><i className="legendCurrent"/>Seleção atual</span>{cart.some(r=>trackSpan(r,recording))&&<span><i className="legendSaved"/>Adicionadas</span>}{preview&&<span><i className="legendPreview"/>Prévia</span>}</div>
       {preview&&<div className="seekButtons"><button type="button" disabled={!canMark} onClick={()=>seek(-5)}>Vídeo −5 s</button><button type="button" disabled={!canMark} onClick={()=>seek(5)}>Vídeo +5 s</button></div>}
       <div className="seekButtons"><button type="button" disabled={busy||cursor===0} onClick={()=>setCursor(Math.max(0,cursor-60))}>Horário −1 min</button><button type="button" disabled={busy||cursor>=duration-1} onClick={()=>setCursor(Math.min(duration-1,cursor+60))}>Horário +1 min</button></div>
       <div className="quickClips" aria-label="Duração rápida da jogada">{[15,30,60].map(s=><button key={s} type="button" aria-pressed={range.end-range.start===s} disabled={duration-range.start<s} onClick={()=>updateRange(quickRange(range.start,s,duration))}>{s===60?'1 min':`${s} s`}</button>)}</div>
       <div className="preciseMarkers">{(['start','end'] as const).map(which=>{const isStart=which==='start',value=range[which],min=isStart?0:1,max=isStart?duration-1:duration,label=isStart?'Início':'Fim';return <div key={which} className="markerCard">
         <label htmlFor={`marker-${which}`}>{label}<strong>{time(value)}</strong></label>
         <input id={`marker-${which}`} type="range" min={min} max={max} step="1" value={value} disabled={min===max} aria-valuetext={time(value)} onChange={e=>change(which,Number(e.target.value))}/>
         <div className="markerSteps">{[-5,-1,1,5].map(delta=><button type="button" key={delta} disabled={delta<0?value<=min:value>=max} aria-label={`${label}: ${delta<0?'voltar':'avançar'} ${Math.abs(delta)} segundo${Math.abs(delta)===1?'':'s'}`} onClick={()=>change(which,value+delta)}>{delta>0?'+':'−'}{Math.abs(delta)} s</button>)}</div>
       </div>;})}</div>
     </div>
   </details>
 </div>;
}
