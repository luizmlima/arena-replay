// All selection offsets are whole seconds within a continuous recording window.
const clamp=(n,min,max)=>Math.min(max,Math.max(min,Math.round(n)));
export function moveMarker(range,which,value,duration){
  const limit=Math.max(1,Math.floor(duration));
  const start=clamp(range.start,0,limit-1),end=clamp(range.end,start+1,limit);
  if(!Number.isFinite(value))return {start,end};
  if(which==='start'){
    const next=clamp(value,0,limit-1);
    return {start:next,end:Math.max(end,next+1)};
  }
  const next=clamp(value,1,limit);
  return {start:Math.min(start,next-1),end:next};
}
export function quickRange(start,seconds,duration){
  const limit=Math.max(1,Math.floor(duration));
  const from=clamp(start,0,limit-1);
  return {start:from,end:Math.min(limit,from+Math.max(1,Math.round(seconds)))};
}
export function previewRange(cursor,duration){
  const limit=Math.max(1,Math.floor(duration));
  const start=clamp(cursor,0,limit-1);
  return {start,end:Math.min(start+60,limit)};
}
export function playbackOffset(preview,currentTime){
  return clamp(preview.start+Math.max(0,Number.isFinite(currentTime)?currentTime:0),preview.start,preview.end);
}
export function trackSpan(range,window){
  const start=Math.max(range.start,window.start),end=Math.min(range.end,window.end);
  if(end<=start||window.end<=window.start)return null;
  const duration=window.end-window.start;
  return {left:100*(start-window.start)/duration,width:100*(end-start)/duration};
}

// Dragging a trim handle must never move the opposite handle.
export function trimMarker(range,which,value,window){
  if(!Number.isFinite(value))return range;
  const min=Math.ceil(window.start),max=Math.floor(window.end);
  if(max-min<1||range.start<min||range.end>max||range.end-range.start<1)return range;
  return which==='start'
    ? {start:clamp(value,min,range.end-1),end:range.end}
    : {start:range.start,end:clamp(value,range.start+1,max)};
}
export function trimOffset(fraction,window){
  return clamp(window.start+Math.max(0,Math.min(1,fraction))*(window.end-window.start),Math.ceil(window.start),Math.floor(window.end));
}
