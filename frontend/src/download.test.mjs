import {test} from 'node:test';
import assert from 'node:assert/strict';
import {canBuffer,formatBytes,formatRemaining,transfer,MAX_BUFFER_BYTES} from './download.mjs';
const url='/api/downloads/a/video.mp4?signature=x';
function response(chunks,total,options={}){return new Response(new ReadableStream({start(c){for(const chunk of chunks)c.enqueue(Uint8Array.from(chunk));c.close();}}),{headers:{'content-length':String(total),'content-type':'video/mp4'},...options});}
const signal=()=>new AbortController().signal;
test('mobile memory cap and real units',()=>{assert.equal(canBuffer(MAX_BUFFER_BYTES),true);assert.equal(canBuffer(MAX_BUFFER_BYTES+1),false);assert.equal(canBuffer(undefined),false);assert.equal(formatBytes(1800000000),'1,8 GB');assert.equal(formatBytes(27300000),'27,3 MB');assert.equal(formatRemaining(62),'1 min 2 s');});
test('incremental transfer reports actual bytes and no referrer',async()=>{const data=[],updates=[];await transfer(url,4,signal(),async c=>data.push(...c),p=>updates.push(p),async(u,o)=>{assert.equal(u,url);assert.equal(o.referrerPolicy,'no-referrer');return response([[1,2],[3,4]],4);});assert.deepEqual(data,[1,2,3,4]);assert.equal(updates.at(-1).received,4);assert.equal(updates.at(-1).remaining,0);});
test('rejects truncated response',async()=>{await assert.rejects(transfer(url,5,signal(),async()=>{},()=>{},async()=>response([[1,2]],5)),/incompleta/);});
test('rejects oversized response before writing',async()=>{let count=0;await assert.rejects(transfer(url,2,signal(),async c=>count+=c.length,()=>{},async()=>response([[1,2,3]],2)),/maior/);assert.equal(count,0);});
test('expired signed link and invalid media are rejected',async()=>{await assert.rejects(transfer(url,2,signal(),async()=>{},()=>{},async()=>new Response(null,{status:404})),/Renove/);await assert.rejects(transfer(url,2,signal(),async()=>{},()=>{},async()=>response([[1,2]],2,{headers:{'content-type':'text/html','content-length':'2'}})),/inválida/);});
test('cancellation stops subsequent writes',async()=>{const controller=new AbortController();let count=0;await assert.rejects(transfer(url,4,controller.signal,async c=>{count+=c.length;controller.abort();},()=>{},async()=>response([[1,2],[3,4]],4)),{name:'AbortError'});assert.equal(count,2);});
test('declared size mismatch fails',async()=>{await assert.rejects(transfer(url,3,signal(),async()=>{},()=>{},async()=>response([[1,2]],2)),/mudou/);});
