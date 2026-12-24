import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readSaved,saveEntry,requestOrder,STORAGE_KEY} from './checkout.mjs';
const memory=()=>{const map=new Map();return {getItem:k=>map.get(k)??null,setItem:(k,v)=>map.set(k,v)};};
const entry={token:'token-for-test',court:'court01',id:null,body:{mode:'replay',delivery:'both',ranges:[{start:'2026-11-26T03:00:00Z',end:'2026-11-26T03:00:10Z'}]}};
const result={id:'order-1',price_cents:500,status:'pending_payment'};
test('empty storage and durable retry entry',()=>{const s=memory();assert.deepEqual(readSaved(s),[]);saveEntry(s,[],entry);assert.deepEqual(readSaved(s),[entry]);});
test('update preserves token and other orders',()=>{const s=memory();const other={...entry,token:'other'};let entries=saveEntry(s,[other],entry);entries=saveEntry(s,entries,{...entry,id:result.id});assert.deepEqual(readSaved(s),[{...entry,id:result.id},other]);});
test('invalid storage fails closed',()=>{const s=memory();s.setItem(STORAGE_KEY,'{}');assert.throws(()=>readSaved(s));});
test('POST uses private token header and exact selection without price',async()=>{const send=async(url,opts)=>{assert.equal(url,'/api/courts/court01/orders');assert.equal(opts.method,'POST');assert.equal(opts.headers['X-Order-Token'],entry.token);assert.deepEqual(JSON.parse(opts.body),entry.body);return {ok:true,json:async()=>result};};assert.deepEqual(await requestOrder(entry,send),result);});
test('GET retrieves order with token only in header',async()=>{const send=async(url,opts)=>{assert.equal(url,'/api/orders/order-1');assert.equal(opts.headers['X-Order-Token'],entry.token);assert.equal(opts.method,undefined);return {ok:true,json:async()=>result};};assert.deepEqual(await requestOrder({...entry,id:result.id},send),result);});
test('server failure propagates without inventing success',async()=>{await assert.rejects(requestOrder(entry,async()=>({ok:false,status:422,json:async()=>({detail:'Unavailable range'})})),/422: Unavailable range/);});

import {paymentConfig,simulatePayment,requestFiles} from './checkout.mjs';
test('test payment is explicit and requires order token',async()=>{const e={...entry,id:result.id};const send=async(url,opts)=>{assert.equal(url,'/api/orders/order-1/simulate-payment');assert.equal(opts.method,'POST');assert.equal(opts.headers['X-Order-Token'],entry.token);return {ok:true,json:async()=>({...result,status:'paid'})};};assert.equal((await simulatePayment(e,send)).status,'paid');});
test('payment config disabled unless explicitly true',async()=>{assert.equal(await paymentConfig(async()=>({ok:true,json:async()=>({test_payments:false})})),false);});
test('download request uses token only in header',async()=>{const e={...entry,id:result.id};const files=[{name:'clip.mp4',url:'/api/downloads/a/clip.mp4?signature=x'}];assert.deepEqual(await requestFiles(e,async(url,opts)=>{assert.equal(url,'/api/orders/order-1/files');assert.equal(opts.headers['X-Order-Token'],entry.token);return {ok:true,json:async()=>files};}),files);});
test('download rejects unexpected URL',async()=>{await assert.rejects(requestFiles({...entry,id:result.id},async()=>({ok:true,json:async()=>[{name:'x',url:'https://example.com/x'}]})));});
test('download metadata accepts actual positive integer bytes and rejects invalid sizes',async()=>{const e={...entry,id:result.id},file={name:'clip.mp4',url:'/api/downloads/a/clip.mp4?signature=x',size_bytes:1800000000};assert.deepEqual(await requestFiles(e,async()=>({ok:true,json:async()=>[file]})),[file]);for(const size of [0,-1,1.5,'100'])await assert.rejects(requestFiles(e,async()=>({ok:true,json:async()=>[{...file,size_bytes:size}]})),/inválida/);});

import {matchingEntry,reserveEntry,newOrderToken} from './checkout.mjs';
test('identical selection reuses pending token after ambiguous failure and reload',()=>{const s=memory();let n=0;const token=()=>`token-${++n}`;const first=reserveEntry(s,entry.court,entry.body,token);const retry=reserveEntry(s,entry.court,entry.body,token);assert.equal(retry.entry.token,first.entry.token);assert.equal(n,1);assert.equal(readSaved(s).length,1);});
test('known order id is recovered without creating a second order',()=>{const s=memory();saveEntry(s,[],{...entry,id:'existing-order'});const recovered=reserveEntry(s,entry.court,entry.body,()=>{throw Error('should not mint');});assert.equal(recovered.entry.id,'existing-order');});
test('different court, delivery or range is not silently matched',()=>{assert.equal(matchingEntry([entry],'court02',entry.body),undefined);assert.equal(matchingEntry([entry],entry.court,{...entry.body,delivery:'combined'}),undefined);assert.equal(matchingEntry([entry],entry.court,{...entry.body,ranges:[{...entry.body.ranges[0],end:'2026-11-26T03:00:20Z'}]}),undefined);});
test('matching tolerates ISO spelling and range ordering',()=>{const second={start:'2026-11-26T03:01:00Z',end:'2026-11-26T03:01:10Z'};const e={...entry,body:{...entry.body,ranges:[...entry.body.ranges,second]}};const reordered={...e.body,ranges:[second,{start:'2026-11-26T03:00:00.000Z',end:'2026-11-26T03:00:10.000Z'}]};assert.equal(matchingEntry([e],e.court,reordered),e);});
test('explicit replacement of expired token creates new attempt once',()=>{const s=memory();saveEntry(s,[],{...entry,id:'expired-order'});const next=reserveEntry(s,entry.court,entry.body,()=> 'replacement',entry.token);assert.equal(next.entry.token,'replacement');assert.equal(reserveEntry(s,entry.court,entry.body,()=>{throw Error('duplicate');},entry.token).entry.token,'replacement');assert.equal(readSaved(s).length,2);});
test('HTTP pilot fallback generates a cryptographically sourced version 4 UUID',()=>{const token=newOrderToken({getRandomValues:b=>{b.fill(255);return b;}});assert.equal(token,'ffffffff-ffff-4fff-bfff-ffffffffffff');});

import {checkoutConfig,startPix} from './checkout.mjs';
test('Pix is opt-in with exact sandbox fixture',async()=>{
 for(const c of [{pix_sandbox:true},{pix_sandbox:true,pix_fixture_cents:500},{pix_fixture_cents:5000}]){
  assert.equal((await checkoutConfig(async()=>({ok:true,json:async()=>c}))).pix_sandbox,false);
 }
 assert.equal((await checkoutConfig(async()=>({ok:true,json:async()=>({pix_sandbox:true,pix_fixture_cents:5000})}))).pix_sandbox,true);
});
test('Pix POST sends only order token, no client amount or approval',async()=>{
 const e={...entry,id:result.id};
 await startPix(e,async(url,opts)=>{assert.equal(url,'/api/orders/order-1/pix');assert.equal(opts.method,'POST');assert.equal(opts.headers['X-Order-Token'],entry.token);assert.equal(opts.body,undefined);return {ok:true,json:async()=>result};});
 await assert.rejects(startPix(e,async()=>({ok:false})),/mesmo pedido/);
});
