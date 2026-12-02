import {useRef} from 'react';
import type {KeyboardEvent,PointerEvent} from 'react';
import {trackSpan,trimMarker,trimOffset} from './selection.mjs';
type Range={start:number;end:number};
type Marker='start'|'end';
type Props={range:Range;scope:Range;saved:Range[];position:number|null;labelTime:(n:number)=>string;onRange:(r:Range)=>void;onDragStart:()=>void;onSeek:(n:number)=>void};
export default function TrimSlider({range,scope,saved,position,labelTime,onRange,onDragStart,onSeek}:Props){
 const rail=useRef<HTMLDivElement>(null);
 const drag=useRef<{which:Marker;pointer:number;grabOffset:number;scope:Range;range:Range}|null>(null);
 const span=trackSpan(range,scope);
 if(!span)return null;
 const pct=(n:number)=>100*(n-scope.start)/(scope.end-scope.start);
 function begin(e:PointerEvent<HTMLButtonElement>,which:Marker){
   if(!e.isPrimary||e.button!==0||!rail.current)return;
   const rect=rail.current.getBoundingClientRect();if(!rect.width)return;
   const anchor=rect.left+pct(range[which])*rect.width/100;
   drag.current={which,pointer:e.pointerId,grabOffset:e.clientX-anchor,scope:{...scope},range:{...range}};
   e.currentTarget.setPointerCapture(e.pointerId);onDragStart();
 }
 function move(e:PointerEvent<HTMLButtonElement>){
   const d=drag.current;if(!d||d.pointer!==e.pointerId||!rail.current)return;
   const rect=rail.current.getBoundingClientRect();if(!rect.width)return;
   d.range=trimMarker(d.range,d.which,trimOffset((e.clientX-d.grabOffset-rect.left)/rect.width,d.scope),d.scope);
   onRange(d.range);
 }
 function finish(e:PointerEvent<HTMLButtonElement>,cancel=false){
   const d=drag.current;if(!d||d.pointer!==e.pointerId)return;
   if(!cancel)move(e);drag.current=null;
   if(e.currentTarget.hasPointerCapture(e.pointerId))e.currentTarget.releasePointerCapture(e.pointerId);
   if(!cancel)onSeek(d.range[d.which]);
 }
 function keyboard(e:KeyboardEvent<HTMLButtonElement>,which:Marker){
   const step=e.shiftKey?5:1;
   let target:number;
   switch(e.key){
     case 'ArrowLeft':case 'ArrowDown':target=range[which]-step;break;
     case 'ArrowRight':case 'ArrowUp':target=range[which]+step;break;
     case 'Home':target=which==='start'?scope.start:range.start+1;break;
     case 'End':target=which==='start'?range.end-1:scope.end;break;
     default:return;
   }
   e.preventDefault();const next=trimMarker(range,which,target,scope);onDragStart();onRange(next);onSeek(next[which]);
 }
 return <div className="trimSlider" aria-label="Seletor de início e fim">
   <div className="trimRail" ref={rail}>
     <div className="trimStrip" aria-hidden="true">
       {saved.map((r,i)=>{const s=trackSpan(r,scope);return s&&<span key={i} className="trimSaved" style={{left:`${s.left}%`,width:`${s.width}%`}}/>;})}
       <span className="trimSelected" style={{left:`${span.left}%`,width:`${span.width}%`}}/>
       {position!==null&&position>=scope.start&&position<=scope.end&&<span className="trimPlayhead" style={{left:`${pct(position)}%`}}/>}
     </div>
     {(['start','end'] as const).map(which=><button key={which} type="button" role="slider" className={`trimHandle trimHandle-${which}`} style={{left:`${pct(range[which])}%`}}
       aria-label={which==='start'?'Início da jogada':'Fim da jogada'} aria-valuemin={which==='start'?scope.start:range.start+1} aria-valuemax={which==='start'?range.end-1:scope.end} aria-valuenow={range[which]} aria-valuetext={labelTime(range[which])} aria-orientation="horizontal"
       onPointerDown={e=>begin(e,which)} onPointerMove={move} onPointerUp={e=>finish(e)} onPointerCancel={e=>finish(e,true)} onLostPointerCapture={()=>{drag.current=null;}} onKeyDown={e=>keyboard(e,which)}><span aria-hidden="true"/></button>)}
   </div>
   <div className="trimLabels"><span>{labelTime(scope.start)}</span><span>{labelTime(scope.end)}</span></div>
 </div>;
}
