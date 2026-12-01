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
