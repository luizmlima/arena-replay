import test from 'node:test';
import assert from 'node:assert/strict';
import {moveMarker,quickRange,previewRange,playbackOffset,trackSpan} from './selection.mjs';
test('one-second marker precision and minimum length',()=>{
 assert.deepEqual(moveMarker({start:10,end:20},'start',11,3600),{start:11,end:20});
 assert.deepEqual(moveMarker({start:10,end:20},'start',25,3600),{start:25,end:26});
 assert.deepEqual(moveMarker({start:10,end:20},'end',5,3600),{start:4,end:5});
});
test('marker bounds preserve final second and full-hour selection',()=>{
 assert.deepEqual(moveMarker({start:0,end:30},'end',4000,3600),{start:0,end:3600});
 assert.deepEqual(moveMarker({start:0,end:30},'start',4000,3600),{start:3599,end:3600});
 assert.deepEqual(moveMarker({start:0,end:1},'end',-10,1),{start:0,end:1});
});
test('quick durations are anchored to selection and clipped to window',()=>{
 assert.deepEqual(quickRange(55,15,60),{start:55,end:60});
 assert.deepEqual(quickRange(15,30,3600),{start:15,end:45});
});
test('preview never crosses available recording',()=>{
 assert.deepEqual(previewRange(3599,3600),{start:3599,end:3600});
 assert.deepEqual(previewRange(-1,40),{start:0,end:40});
 assert.deepEqual(previewRange(20,3600),{start:20,end:80});
});
test('marking uses actual loaded preview, not requested cursor',()=>{
 assert.equal(playbackOffset({start:120,end:180},12.6),133);
 assert.equal(playbackOffset({start:120,end:180},100),180);
 assert.equal(playbackOffset({start:120,end:180},NaN),120);
});
test('track clips ranges to selected recording window',()=>{
 assert.deepEqual(trackSpan({start:50,end:150},{start:100,end:200}),{left:0,width:50});
 assert.deepEqual(trackSpan({start:150,end:250},{start:100,end:200}),{left:50,width:50});
 assert.equal(trackSpan({start:0,end:100},{start:100,end:200}),null);
});

test('trim handles clamp without moving the opposite edge',async()=>{
 const {trimMarker}=await import('./selection.mjs');
 const scope={start:100,end:160};
 assert.deepEqual(trimMarker({start:110,end:140},'start',150,scope),{start:139,end:140});
 assert.deepEqual(trimMarker({start:110,end:140},'end',90,scope),{start:110,end:111});
 assert.deepEqual(trimMarker({start:110,end:140},'start',0,scope),{start:100,end:140});
 assert.deepEqual(trimMarker({start:110,end:140},'end',500,scope),{start:110,end:160});
});
test('trim offset uses the visible scale and clamps at its boundaries',async()=>{
 const {trimOffset}=await import('./selection.mjs');
 const scope={start:100,end:160};
 assert.equal(trimOffset(.25,scope),115);
 assert.equal(trimOffset(-1,scope),100);
 assert.equal(trimOffset(2,scope),160);
});
