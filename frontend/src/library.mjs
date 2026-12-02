// Only display metadata already held by this browser. Never persist signed URLs.
const dateFormat = new Intl.DateTimeFormat('pt-BR',{timeZone:'America/Fortaleza',day:'2-digit',month:'2-digit',year:'numeric'});
const clockFormat = new Intl.DateTimeFormat('pt-BR',{timeZone:'America/Fortaleza',hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
const statuses = {pending_payment:'Aguardando pagamento',paid:'Pagamento confirmado',processing:'Preparando vídeos',ready:'Vídeos preparados',failed:'Falha no processamento',expired:'Pedido expirado'};
/** @param {any} entry */
export function historyDetails(entry){
 const ranges = entry.body.ranges.map(r=>[Date.parse(r.start),Date.parse(r.end)]).filter(([a,b])=>Number.isFinite(a)&&Number.isFinite(b)&&b>a).sort((a,b)=>a[0]-b[0]);
 const days = [...new Set(ranges.flatMap(([a,b])=>[dateFormat.format(a),dateFormat.format(b-1)]))];
 const date = !days.length?'Data indisponível':days.length===1?days[0]:`${days[0]} – ${days.at(-1)}`;
 const seconds = Math.floor(ranges.reduce((sum,[a,b])=>sum+(b-a)/1000,0));
 const duration = seconds>=3600?`${Math.floor(seconds/3600)} h ${Math.floor(seconds%3600/60)} min`:seconds>=60?`${Math.floor(seconds/60)} min ${seconds%60} s`:`${seconds} s`;
 const status = !entry.id?'Envio pendente':(Object.hasOwn(statuses,entry.lastStatus)?statuses[entry.lastStatus]:'Consultar disponibilidade');
 return {date,duration,status,count:ranges.length};
}
/** Update metadata only when the server response matches an existing order. @param {any[]} entries @param {string} token @param {any} order */
export function rememberStatus(entries,token,order){
 if(!order||!Object.hasOwn(statuses,order.status))return entries;
 const existing=entries.find(e=>e.token===token&&e.id===order.id);
 if(!existing||existing.lastStatus===order.status)return entries;
 return entries.map(e=>e===existing?{...e,lastStatus:order.status}:e);
}
/** @param {string} url */
export function ticketExpiry(url){
 try{const value=new URL(url,'https://arena.invalid').searchParams.get('expires');if(!value||!/^\d+$/.test(value))return null;const ms=Number(value)*1000;return Number.isSafeInteger(ms)&&ms>0&&ms<=8640000000000000?ms:null;}catch{return null;}
}
/** @param {string} url @param {number} now */
export function ticketExpired(url,now=Date.now()){const expiry=ticketExpiry(url);return expiry!==null&&expiry<=now;}
/** @param {number} ms */
export function expiryTime(ms){return clockFormat.format(ms);}
