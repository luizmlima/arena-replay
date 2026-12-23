// Only preview requests use this helper. Never retry payments or ambiguous network failures.
/** @param {number} ms @param {AbortSignal|null|undefined} signal */
export function abortableDelay(ms, signal) {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) { reject(signal.reason); return; }
    const cancel = () => { clearTimeout(timer); reject(signal?.reason); };
    const timer = setTimeout(() => { signal?.removeEventListener('abort', cancel); resolve(undefined); }, ms);
    signal?.addEventListener('abort', cancel, {once:true});
  });
}
/** @param {string} path @param {RequestInit} init @param {typeof fetch} fetcher @param {typeof abortableDelay} wait @param {()=>number} random */
export async function fetchPreviewWithRetry(path, init, fetcher=fetch, wait=abortableDelay, random=Math.random) {
  const signal=init.signal;
  let budget=90000;
  for (let attempt=1;;attempt++) {
    signal?.throwIfAborted();
    const response=await fetcher(path, init);
    if (attempt>=5 || ![429,503].includes(response.status)) return response;
    const header=response.headers.get('Retry-After');
    // Only an explicit admission throttle is retryable; a processing/storage failure is not.
    if (header===null || !/^\d{1,3}$/.test(header)) return response;
    const delay=Math.max(1000,Number(header)*1000)+Math.floor(random()*1000);
    if (delay>budget) return response;
    budget-=delay;
    await response.body?.cancel();
    await wait(delay,signal);
  }
}
