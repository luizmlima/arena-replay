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
