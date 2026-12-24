export const STORAGE_KEY = 'arena-replay.checkout.v1';
/** @param {Storage} storage */
export function readSaved(storage) {
  const raw = storage.getItem(STORAGE_KEY);
  if (raw === null) return [];
  const entries = JSON.parse(raw);
  if (!Array.isArray(entries) || entries.some(e => !e || typeof e.token !== 'string' || typeof e.court !== 'string' || !e.body || !Array.isArray(e.body.ranges) || (e.id !== null && typeof e.id !== 'string'))) throw new Error('Dados locais de pedidos inválidos.');
  return entries;
}
/** @param {Storage} storage @param {any[]} entries @param {any} entry */
export function saveEntry(storage, entries, entry) {
  const next = [entry, ...entries.filter(e => e.token !== entry.token)];
  storage.setItem(STORAGE_KEY, JSON.stringify(next));
  return next;
}
/** @param {any} entry @param {typeof fetch} fetcher */
export async function requestOrder(entry, fetcher = fetch) {
  const headers = {'X-Order-Token': entry.token};
  const response = await fetcher(entry.id ? `/api/orders/${encodeURIComponent(entry.id)}` : `/api/courts/${encodeURIComponent(entry.court)}/orders`, entry.id ? {headers, cache:'no-store'} : {method:'POST',headers:{...headers,'Content-Type':'application/json'},body:JSON.stringify(entry.body),cache:'no-store'});
  if (!response.ok) {
    let detail = 'Não foi possível consultar ou criar o pedido.';
    try { const data = await response.json(); if (typeof data.detail === 'string') detail = data.detail; } catch {}
    throw new Error(`${response.status}: ${detail}`);
  }
  const order = await response.json();
  if (!order || typeof order.id !== 'string' || typeof order.price_cents !== 'number' || typeof order.status !== 'string') throw new Error('Resposta inválida do servidor.');
  return order;
}

export async function paymentConfig(fetcher = fetch) {
  const response = await fetcher('/api/checkout/config', {cache:'no-store'});
  if (!response.ok) return false;
  return (await response.json()).test_payments === true;
}
/** @param {any} entry @param {typeof fetch} fetcher */
export async function simulatePayment(entry, fetcher = fetch) {
  if (!entry.id) throw new Error('Pedido ainda não foi criado.');
  const response = await fetcher(`/api/orders/${encodeURIComponent(entry.id)}/simulate-payment`, {method:'POST',headers:{'X-Order-Token':entry.token},cache:'no-store'});
  if (!response.ok) throw new Error('Não foi possível confirmar o pagamento de teste.');
  return response.json();
}
/** @param {any} entry @param {typeof fetch} fetcher */
export async function requestFiles(entry, fetcher = fetch) {
  if (!entry.id) throw new Error('Pedido ainda não foi criado.');
  const response = await fetcher(`/api/orders/${encodeURIComponent(entry.id)}/files`, {headers:{'X-Order-Token':entry.token},cache:'no-store'});
  if (response.status === 410) throw new Error('Prazo de download encerrado.');
  if (!response.ok) throw new Error('Arquivos ainda indisponíveis.');
  const files = await response.json();
  if (!Array.isArray(files) || files.some(f=>!f||typeof f.name!=='string'||typeof f.url!=='string'||!f.url.startsWith('/api/downloads/')||(f.size_bytes!==undefined&&(!Number.isSafeInteger(f.size_bytes)||f.size_bytes<=0)))) throw new Error('Resposta de download inválida.');
  return files;
}

// Match the original selection exactly, ignoring only ordering and ISO spelling.
// An ambiguous network failure must never silently mint a second token.
function selectionSignature(court,body){
 return JSON.stringify([court,body.mode,body.delivery,body.ranges.map(r=>[Date.parse(r.start),Date.parse(r.end)]).sort((a,b)=>a[0]-b[0]||a[1]-b[1])]);
}
export function matchingEntry(entries,court,body){
 const signature=selectionSignature(court,body);
 return entries.find(e=>selectionSignature(e.court,e.body)===signature);
}
export function newOrderToken(source=crypto){
 if(typeof source.randomUUID==='function')return source.randomUUID();
 // randomUUID requires HTTPS; getRandomValues also works on a local HTTP QR pilot.
 const bytes=source.getRandomValues(new Uint8Array(16));
 bytes[6]=(bytes[6]&15)|64;bytes[8]=(bytes[8]&63)|128;
 const hex=Array.from(bytes,b=>b.toString(16).padStart(2,'0')).join('');
 return `${hex.slice(0,8)}-${hex.slice(8,12)}-${hex.slice(12,16)}-${hex.slice(16,20)}-${hex.slice(20)}`;
}
/** @param {Storage} storage @param {string} court @param {any} body @param {()=>string} makeToken @param {string|null} replaceToken */
export function reserveEntry(storage,court,body,makeToken=newOrderToken,replaceToken=null){
 const entries=readSaved(storage),existing=matchingEntry(entries,court,body);
 if(existing&&existing.token!==replaceToken)return {entry:existing,entries};
 const entry={token:makeToken(),court,body,id:null};
 return {entry,entries:saveEntry(storage,entries,entry)};
}

// Only the explicit sandbox configuration can expose Pix in this pilot.
export async function checkoutConfig(fetcher = fetch) {
  const response = await fetcher('/api/checkout/config', {cache:'no-store'});
  if (!response.ok) return {test_payments:false,pix_sandbox:false};
  const config = await response.json();
  return {test_payments:config.test_payments===true,pix_sandbox:config.pix_sandbox===true && config.pix_fixture_cents===5000};
}
/** @param {any} entry @param {typeof fetch} fetcher */
export async function startPix(entry, fetcher = fetch) {
  if (!entry.id) throw new Error('Pedido ainda não foi criado.');
  const response = await fetcher(`/api/orders/${encodeURIComponent(entry.id)}/pix`, {method:'POST',headers:{'X-Order-Token':entry.token},cache:'no-store'});
  if (!response.ok) throw new Error('Não foi possível confirmar a criação do Pix. Consulte o mesmo pedido antes de tentar novamente.');
  return response.json();
}
