import test from 'node:test';
import assert from 'node:assert/strict';
import {fetchPreviewWithRetry,abortableDelay} from './previewRetry.mjs';
const path='/api/courts/court01/preview';
const res=(status,header)=>new Response('{}',{status,headers:header===undefined?{}:{'Retry-After':header}});
const run=async (responses,init={})=>{
  const waits=[];let calls=0;
  const result=await fetchPreviewWithRetry(path,init,async (p,options)=>{assert.equal(p,path);assert.equal(options,init);return responses[calls++];},async ms=>{waits.push(ms);},()=>0.5);
  return {status:result.status,waits,calls};
};
test('preview retries explicit busy responses, then succeeds',async()=>{
  assert.deepEqual(await run([res(429,'5'),res(503,'5'),res(200)]),{status:200,waits:[5500,5500],calls:3});
});
test('preview honors long rate limit and bounded wait budget',async()=>{
  assert.deepEqual(await run([res(429,'60'),res(429,'60')]),{status:429,waits:[60500],calls:2});
});
test('preview retry count is bounded',async()=>{
  assert.deepEqual(await run(Array.from({length:5},()=>res(503,'5'))),{status:503,waits:[5500,5500,5500,5500],calls:5});
});
test('processing failures, invalid selections and invalid retry headers are not retried',async()=>{
  for(const response of [res(503),res(422,'5'),res(429,'invalid'),res(503,'120')]){
    assert.deepEqual(await run([response]),{status:response.status,waits:[],calls:1});
  }
});
test('cancel interrupts retry wait without issuing another request',async()=>{
  const controller=new AbortController();let calls=0;
  await assert.rejects(fetchPreviewWithRetry(path,{signal:controller.signal},async()=>{calls++;return res(429,'5');},async(ms,signal)=>{controller.abort();await abortableDelay(ms,signal);}),{name:'AbortError'});
  assert.equal(calls,1);
});
test('network failure is not retried',async()=>{
  let calls=0;await assert.rejects(fetchPreviewWithRetry(path,{},async()=>{calls++;throw new TypeError('offline');}),TypeError);assert.equal(calls,1);
});
