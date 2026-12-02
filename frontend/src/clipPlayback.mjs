// Convert recording offsets into the current protected preview's media time.
// A tiny end tolerance covers container/frame rounding, never a missing second.
export function clipBounds(range,preview,duration){
 if(!preview||!Number.isFinite(duration)||duration<=0||!Number.isFinite(range.start)||!Number.isFinite(range.end)||range.end<=range.start||range.start<preview.start||range.end>preview.end)return null;
 const start=range.start-preview.start,end=range.end-preview.start;
 if(start>=duration||end>duration+0.1)return null;
 return {start,end:Math.min(end,duration)};
}

// Independent of React and the native control bar. A manual pause may resume;
// an edited or completed selection must start at its beginning on the next play.
export function createClipPlayback(){
 let restart=true;
 return {
   reset(){restart=true;},
   start(video,bounds){
     if(!bounds){video.pause();return false;}
     if(restart||video.currentTime<bounds.start||video.currentTime>=bounds.end){
       video.currentTime=bounds.start;
     }
     restart=false;
     return true;
   },
   tick(video,bounds){
     if(video.paused||video.seeking)return;
     if(!bounds){video.pause();restart=true;return;}
     if(video.currentTime>=bounds.end){
       video.pause();restart=true;video.currentTime=bounds.end;
     }else if(video.currentTime<bounds.start){video.currentTime=bounds.start;}
   },
   ended(){restart=true;},
 };
}
