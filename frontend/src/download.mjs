// Keep memory bounded on mobile; large downloads go to the browser or a disk writer.
export const MAX_BUFFER_BYTES = 32 * 1024 * 1024;
/** @param {number|undefined} size */
export const canBuffer = size => typeof size === 'number' && Number.isSafeInteger(size) && size > 0 && size <= MAX_BUFFER_BYTES;
/** @param {number} bytes */
export function formatBytes(bytes) {
  if (!Number.isFinite(bytes) || bytes < 0) return '—';
  const [value, unit] = bytes >= 1e9 ? [bytes / 1e9, 'GB'] : bytes >= 1e6 ? [bytes / 1e6, 'MB'] : bytes >= 1e3 ? [bytes / 1e3, 'KB'] : [bytes, 'B'];
  return `${new Intl.NumberFormat('pt-BR', {maximumFractionDigits: unit === 'B' ? 0 : 1}).format(value)} ${unit}`;
}
/** @param {number} seconds */
export function formatRemaining(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return 'Calculando…';
  const s = Math.ceil(seconds);
  return s < 60 ? `${s} s` : s < 3600 ? `${Math.floor(s / 60)} min ${s % 60} s` : `${Math.floor(s / 3600)} h ${Math.floor(s % 3600 / 60)} min`;
}
/** Read a complete response with backpressure. The sink owns persistence.
 * @param {string} url @param {number} size @param {AbortSignal} signal
 * @param {(chunk:Uint8Array)=>Promise<void>} write @param {(p:{received:number,total:number,rate:number,remaining:number})=>void} progress
 * @param {typeof fetch} fetcher
 */
export async function transfer(url, size, signal, write, progress, fetcher = fetch) {
  if (!Number.isSafeInteger(size) || size <= 0) throw new Error('Tamanho do arquivo indisponível.');
  const response = await fetcher(url, {signal, cache:'no-store', referrerPolicy:'no-referrer'});
  if (response.status !== 200 || !response.ok) throw new Error(response.status === 404 ? 'Link indisponível ou expirado. Renove os links e tente novamente.' : 'Não foi possível iniciar o download. Tente novamente.');
  if (!(response.headers.get('content-type')||'').toLowerCase().startsWith('video/mp4')) { await response.body?.cancel(); throw new Error('Resposta de vídeo inválida.'); }
  const length = response.headers.get('content-length');
  if (length !== null && Number(length) !== size) { await response.body?.cancel(); throw new Error('O tamanho do vídeo mudou. Renove os links.'); }
  if (!response.body) throw new Error('Este navegador não oferece transferência incremental. Use o download do navegador.');
  const reader = response.body.getReader();
  let received = 0, last = performance.now();
  const start = last;
  try {
    while (true) {
      signal.throwIfAborted();
      const {done,value} = await reader.read();
      if (done) break;
      signal.throwIfAborted();
      if (received + value.byteLength > size) throw new Error('Arquivo maior que o informado pelo servidor.');
      await write(value);
      received += value.byteLength;
      const now = performance.now();
      if (now - last >= 250 || received === size) {
        const rate = received / Math.max((now - start) / 1000, .001);
        progress({received,total:size,rate,remaining:(size-received)/rate});
        last = now;
      }
    }
    signal.throwIfAborted();
    if (received !== size) throw new Error('Transferência incompleta. Tente novamente.');
  } catch (error) {
    await reader.cancel().catch(()=>{});
    throw error;
  } finally { reader.releaseLock(); }
}
