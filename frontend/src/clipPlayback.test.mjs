import test from 'node:test';
import assert from 'node:assert/strict';
import {clipBounds,createClipPlayback} from './clipPlayback.mjs';
const preview={start:120,end:180},range={start:135,end:165};
const bounds=clipBounds(range,preview,60);
function fakeVideo(currentTime=0){return {currentTime,paused:false,seeking:false,pause(){this.paused=true;}};}
test('maps recording time to a 30-second selection in the loaded preview',()=>{
 assert.deepEqual(bounds,{start:15,end:45});
 assert.deepEqual(clipBounds({start:120,end:180},preview,59.97),{start:0,end:59.97});
});
test('never silently plays an incomplete or unloaded selection',()=>{
 for(const r of [{start:110,end:150},{start:160,end:190},{start:150,end:150}])assert.equal(clipBounds(r,preview,60),null);
 assert.equal(clipBounds(range,preview,44),null);
 assert.equal(clipBounds(range,null,60),null);
 assert.equal(clipBounds(range,preview,NaN),null);
 const v=fakeVideo();assert.equal(createClipPlayback().start(v,null),false);assert.equal(v.paused,true);
});
test('first play after adjusting starts at the beginning even if the end handle was last moved',()=>{
 const c=createClipPlayback(),v=fakeVideo(45);assert.equal(c.start(v,bounds),true);assert.equal(v.currentTime,15);
 v.currentTime=28;c.reset();c.start(v,bounds);assert.equal(v.currentTime,15);
});
test('playback stops at the selected end and the next play repeats from the start',()=>{
 const c=createClipPlayback(),v=fakeVideo();c.start(v,bounds);
 v.currentTime=44.99;c.tick(v,bounds);assert.equal(v.paused,false);
 v.currentTime=45.04;c.tick(v,bounds);assert.equal(v.paused,true);assert.equal(v.currentTime,45);
 v.paused=false;c.start(v,bounds);assert.equal(v.currentTime,15);
});
test('manual pause resumes within selection, native seeks cannot play outside it',()=>{
 const c=createClipPlayback(),v=fakeVideo();c.start(v,bounds);v.currentTime=28;v.paused=true;c.tick(v,bounds);
 v.paused=false;c.start(v,bounds);assert.equal(v.currentTime,28);
 v.currentTime=5;c.tick(v,bounds);assert.equal(v.currentTime,15);
 v.currentTime=50;v.seeking=true;c.tick(v,bounds);assert.equal(v.paused,false);
 v.seeking=false;c.tick(v,bounds);assert.equal(v.paused,true);assert.equal(v.currentTime,45);
});
test('natural media end also resets replay',()=>{
 const c=createClipPlayback(),v=fakeVideo();c.start(v,bounds);c.ended();v.currentTime=30;c.start(v,bounds);assert.equal(v.currentTime,15);
});
