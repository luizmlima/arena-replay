import test from 'node:test';
import assert from 'node:assert/strict';
import {contentState,friendlyError,downloadError} from './feedback.mjs';
test('loading, failure, empty and ready are mutually exclusive',()=>{
 assert.equal(contentState(true,'',0),'loading');
 assert.equal(contentState(true,'old error',4),'loading');
 assert.equal(contentState(false,'network failure',0),'error');
 assert.equal(contentState(false,'network failure',4),'error');
 assert.equal(contentState(false,'',0),'empty');
 assert.equal(contentState(false,'',4),'ready');
});
test('transport failure has a friendly Portuguese recovery message',()=>assert.match(friendlyError(new TypeError('Failed to fetch'),'recordings'),/conexão|conectar/));
test('rate limit, unavailable selection and expired files have distinct feedback',()=>{
 assert.match(friendlyError(new Error('429: busy'),'preview'),/Aguarde/);
 assert.match(friendlyError(new Error('422: invalid range'),'quote'),/trecho/);
 assert.match(friendlyError(new Error('410: expired'),'files'),/prazo/);
 assert.match(friendlyError(new Error('Prazo de download encerrado.'),'files'),/prazo/);
});
test('unknown server errors never expose internal details',()=>{
 const error=new Error('503: /private/video?token=secret');
 for(const context of ['courts','recordings','quote','preview','order','payment','files','storage'])assert.doesNotMatch(friendlyError(error,context),/private|secret|503/);
});
test('order retry reminds customer not to create another order',()=>{
 assert.match(friendlyError(new Error('503: unavailable'),'order'),/sem criar outro pedido/);
 assert.match(friendlyError(new Error('409: conflict'),'order'),/pedido salvo/);
});
test('download preserves known recovery hints and sanitizes unknown browser errors',()=>{
 assert.equal(downloadError(new Error('Transferência incompleta. Tente novamente.')),'Transferência incompleta. Tente novamente.');
 assert.match(downloadError(new DOMException('disk path','QuotaExceededError')),/Espaço insuficiente/);
 assert.doesNotMatch(downloadError(new Error('/private/path secret')), /private|secret/);
});
