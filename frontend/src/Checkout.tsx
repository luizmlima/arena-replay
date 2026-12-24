import {useEffect,useRef,useState} from 'react';
import DownloadFiles,{type DownloadFile} from './DownloadFiles';
import {Notice,Skeleton} from './Feedback';
import {friendlyError} from './feedback.mjs';
import {readSaved,saveEntry,requestOrder,checkoutConfig,startPix,simulatePayment,requestFiles,reserveEntry,STORAGE_KEY} from './checkout.mjs';

import {historyDetails,rememberStatus} from './library.mjs';

type Mode='replay'|'full_hour';
type Delivery='combined'|'individual'|'both';
type Body={mode:Mode;delivery:Delivery;ranges:{start:string;end:string}[]};
type Entry={token:string;court:string;body:Body;id:string|null;lastStatus?:string};
type Pix={state:string;qr_code?:string|null;qr_code_base64?:string|null};
type Order={pix?:Pix|null;id:string;court:string;mode:Mode;delivery:Delivery;price_cents:number;duration_seconds:number;status:string;download_expires_at?:string|null;payment_expires_at?:string|null};
type Props={court:string;mode:Mode;ranges:Body['ranges'];quote:{price_cents:number;duration_seconds:number}|null;libraryRequest:number;onMobileAction:(state:{visible:boolean;enabled:boolean;busy:boolean})=>void};
const money=(cents:number)=>new Intl.NumberFormat('pt-BR',{style:'currency',currency:'BRL'}).format(cents/100);
const labels:Record<Delivery,string>={combined:'Vídeo compilado',individual:'Vídeos individuais',both:'Receber ambos'};
const descriptions:Record<Delivery,string>={combined:'Todas as jogadas em um único arquivo.',individual:'Um arquivo para cada jogada.',both:'Vídeo compilado e arquivos separados.'};
const statuses:Record<string,string>={pending_payment:'Aguardando pagamento',paid:'Pagamento confirmado',processing:'Processando vídeos',ready:'Disponível para download',failed:'Falha no processamento',expired:'Pedido expirado'};
export default function Checkout({court,mode,ranges,quote,libraryRequest,onMobileAction}:Props){
 const [entries,setEntries]=useState<Entry[]>([]),[active,setActive]=useState<Entry|null>(null),[order,setOrder]=useState<Order|null>(null),[delivery,setDelivery]=useState<Delivery>('combined'),[busy,setBusy]=useState(false),[error,setError]=useState(''),[storageOk,setStorageOk]=useState(false),[showHistory,setShowHistory]=useState(false);
 const [testEnabled,setTestEnabled]=useState(false),[pixEnabled,setPixEnabled]=useState(false);
 const [loadingLinks,setLoadingLinks]=useState(false),[transferring,setTransferring]=useState(false);
 const downloading=loadingLinks||transferring;
 const expiryLabel=order?.download_expires_at?new Intl.DateTimeFormat('pt-BR',{timeZone:'America/Fortaleza',day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).format(new Date(order.download_expires_at)):null;
 const paymentExpiryLabel=order?.payment_expires_at?new Intl.DateTimeFormat('pt-BR',{timeZone:'America/Fortaleza',day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).format(new Date(order.payment_expires_at)):null;
 const [files,setFiles]=useState<DownloadFile[]>([]);
 const inFlight=useRef(false),creating=useRef(false),filesInFlight=useRef(false);
 const historyRef=useRef<HTMLElement>(null);
 const formRef=useRef<HTMLFormElement>(null);
 const [formVisible,setFormVisible]=useState(false);
 const canSubmit=!!quote&&ranges.length>0&&!busy&&storageOk&&!active;
 useEffect(()=>{
   const form=formRef.current;
   if(!form||typeof IntersectionObserver==='undefined'){setFormVisible(false);return;}
   const observer=new IntersectionObserver(([entry])=>setFormVisible(entry.isIntersecting),{rootMargin:'0px 0px -100px 0px'});
   observer.observe(form);return()=>{observer.disconnect();setFormVisible(false);};
 },[!!active,ranges.length>0]);
 useEffect(()=>{onMobileAction({visible:formVisible&&!active&&ranges.length>0,enabled:canSubmit,busy});},[formVisible,!!active,ranges.length>0,canSubmit,busy,onMobileAction]);
 const selectionKey=JSON.stringify([court,mode,ranges]);
 const previousSelection=useRef(selectionKey);
 // Selecting new clips returns to checkout; saved orders remain in history.
 useEffect(()=>{
   if(previousSelection.current===selectionKey||busy||downloading)return;
   previousSelection.current=selectionKey;
   if(ranges.length&&active){setActive(null);setOrder(null);setFiles([]);setError('');setShowHistory(false);}
 },[selectionKey,busy,downloading,active,ranges.length]);
 useEffect(()=>{void checkoutConfig().then(c=>{setTestEnabled(c.test_payments);setPixEnabled(c.pix_sandbox);}).catch(()=>{setTestEnabled(false);setPixEnabled(false);});},[]);
 useEffect(()=>{setFiles([]);},[active?.id]);
 useEffect(()=>{if(libraryRequest){setShowHistory(true);historyRef.current?.scrollIntoView({block:'start'});}},[libraryRequest]);
 // Keep only the last server-confirmed status. The actual order is always rechecked on open.
 useEffect(()=>{if(!active?.id||order?.id!==active.id)return;const token=active.token;const write=()=>{const saved=readSaved(localStorage);const next=rememberStatus(saved,token,order);if(next!==saved){localStorage.setItem(STORAGE_KEY,JSON.stringify(next));setEntries(next);}};void Promise.resolve().then(()=>typeof navigator.locks?.request==='function'?navigator.locks.request('arena-replay-order-reserve',write):write()).catch(()=>{});},[active?.id,active?.token,order?.id,order?.status]);
 useEffect(()=>{if(active?.id&&order?.id===active.id&&order.status==='ready')void getFiles(active);},[active?.id,order?.id,order?.status]);
 useEffect(()=>{
   if(!active?.id||!order||!['pending_payment','paid','processing','ready'].includes(order.status)||downloading)return;
   let stopped=false,polling=false;
   const poll=async()=>{if(inFlight.current||polling)return;polling=true;try{const next:Order=await requestOrder(active);if(!stopped)setOrder(current=>current?.id===next.id?next:current);}catch{/* Manual refresh remains available. */}finally{polling=false;}};
   const timer=window.setInterval(()=>void poll(),order.status==='pending_payment'&&pixEnabled?5000:['ready','pending_payment'].includes(order.status)?15000:2000);
   return()=>{stopped=true;window.clearInterval(timer);};
 },[active?.id,order?.status,downloading,pixEnabled]);
 async function pay(entry:Entry){
   if(inFlight.current||!testEnabled)return;inFlight.current=true;setBusy(true);setError('');
   try{const next:Order=await simulatePayment(entry);setOrder(next);}
   catch(e){setError(friendlyError(e,'payment'));}
   finally{inFlight.current=false;setBusy(false);}
 }
 async function payPix(entry:Entry){
   if(inFlight.current||!pixEnabled)return;inFlight.current=true;setBusy(true);setError('');
   try{const next:Order=await startPix(entry);setOrder(next);}
   catch{try{setOrder(await requestOrder(entry));}catch{}setError('Não foi possível confirmar a criação do Pix. Consulte o mesmo pedido; não crie outra cobrança.');}
   finally{inFlight.current=false;setBusy(false);}
 }
 async function copyPix(value:string){try{await navigator.clipboard.writeText(value);}catch{setError('Não foi possível copiar automaticamente. Selecione o código para copiar.');}}
 async function getFiles(entry:Entry){
   if(downloading||filesInFlight.current)return;filesInFlight.current=true;setLoadingLinks(true);setError('');
   try{setFiles(await requestFiles(entry));}
   catch(e){setError(friendlyError(e,'files'));try{const next:Order=await requestOrder(entry);if(next.status==='expired'){setOrder(next);setFiles([]);setError('');}}catch{/* Atualização manual disponível. */}}
   finally{filesInFlight.current=false;setLoadingLinks(false);}
 }
 async function persist(entry:Entry){const write=()=>saveEntry(localStorage,readSaved(localStorage),entry);const next:Entry[]=typeof navigator.locks?.request==='function'?await navigator.locks.request('arena-replay-order-reserve',write):write();setEntries(next);}
 async function load(entry:Entry){
   if(inFlight.current||downloading)return;inFlight.current=true;setBusy(true);setError('');setActive(entry);setOrder(null);setFiles([]);
   try {const result:Order=await requestOrder(entry);const updated={...entry,id:result.id,lastStatus:result.status};setOrder(result);setActive(updated);await persist(updated);}
   catch(e){setError(friendlyError(e,'order'));}
   finally{inFlight.current=false;setBusy(false);}
 }
 useEffect(()=>{try{const saved:Entry[]=readSaved(localStorage);setEntries(saved);setStorageOk(true);}catch{setError('Não foi possível acessar os pedidos locais. Permita o armazenamento do navegador para comprar.');}},[]);
 async function create(replaceToken:string|null=null){
   if(!quote||!ranges.length||!court||inFlight.current||creating.current||!storageOk||(active&&!replaceToken))return;
   creating.current=true;setBusy(true);setError('');
   try {
     const body:Body={mode,delivery:mode==='full_hour'?'combined':delivery,ranges};
     const reserve=()=>reserveEntry(localStorage,court,body,undefined,replaceToken);
     const result=typeof navigator.locks?.request==='function'?await navigator.locks.request('arena-replay-order-reserve',reserve):reserve();
     setEntries(result.entries);await load(result.entry);
   }catch(e){setError(friendlyError(e,'storage'));}
   finally{creating.current=false;setBusy(false);}
 }
 function newPurchase(){if(inFlight.current||downloading)return;setActive(null);setFiles([]);setOrder(null);setError('');setShowHistory(false);}
 return <div id="checkout" className="checkout" aria-busy={busy}>
   <section id="meus-videos" ref={historyRef} className="videoLibrary" aria-label="Meus vídeos">
     <button type="button" className="libraryToggle" aria-expanded={showHistory} aria-controls="saved-videos" onClick={()=>setShowHistory(v=>!v)}><span>Meus vídeos <small>({entries.length})</small></span><span aria-hidden="true">{showHistory?'−':'+'}</span></button>
     {showHistory&&<div id="saved-videos" className="orderHistory"><small>Compras e pedidos deste navegador. Abra um pedido para consultar sua disponibilidade atual.</small>{entries.length===0?<Notice>Nenhum pedido salvo neste aparelho. Suas compras aparecerão aqui.</Notice>:entries.map(e=>{const info=historyDetails(e);return <button type="button" key={e.token} disabled={busy||downloading} onClick={()=>{setShowHistory(false);historyRef.current?.scrollIntoView({block:'start'});if(e.id)void load(e);else{setActive(e);setOrder(null);setFiles([]);setError('');}}}><span className="libraryItemTitle"><strong>{e.court.replace('court','Quadra ')} · {e.body.mode==='full_hour'?'Hora completa':'Replay'}</strong><span aria-hidden="true">›</span></span><small>{info.date} · {info.duration}</small><small>{e.id?'Último status: ':''}{info.status}</small></button>;})}</div>}
   </section>
   {active?<section className="orderSummary" aria-label="Pedido">
     <p className="eyebrow">SEU PEDIDO</p><h3>{order?statuses[order.status]??order.status:busy?'Consultando pedido…':active.id?'Pedido salvo · consulta indisponível':'Pedido pendente de envio'}</h3>
     {order?<><p className="orderNumber">Pedido {order.id.slice(0,8)}</p><dl><dt>Quadra</dt><dd>{order.court.replace('court','')}</dd><dt>Entrega</dt><dd>{labels[order.delivery]}</dd><dt>Total confirmado</dt><dd>{money(order.price_cents)}</dd></dl>{order.status==='pending_payment'&&<>{pixEnabled?<><Notice kind="info">Homologação Mercado Pago. Não pague o QR Code. A aprovação de teste é automática. Apenas pedidos de R$ 50,00 são aceitos nesta etapa.</Notice>{!order.pix?<button className="primary" disabled={busy||order.price_cents!==5000} onClick={()=>void payPix(active)}>{busy?'Consultando Pix…':'Gerar Pix de teste'}</button>:order.pix.state==='pending'?<><p role="status">Aguardando confirmação do Mercado Pago…</p>{order.pix.qr_code_base64&&<img alt="QR Code de teste, não pagar" src={'data:image/png;base64,'+order.pix.qr_code_base64} style={{width:180,maxWidth:'100%',height:'auto'}}/>}{order.pix.qr_code&&<><textarea aria-label="Pix Copia e Cola de teste" readOnly value={order.pix.qr_code} rows={3}/><button className="secondary" onClick={()=>void copyPix(order.pix!.qr_code!)}>Copiar código de teste</button></>}</>:<Notice kind="info">{order.pix.state==='review'?'Cobrança em revisão. Não crie outra cobrança.':'Consultando pagamento…'}</Notice>}</>:<><button className="primary" disabled={busy||!testEnabled} onClick={()=>void pay(active)}>{busy?'Confirmando…':testEnabled?'Simular pagamento':'Pagamento em breve'}</button><small>Ambiente de teste. Nenhuma cobrança real.</small>{paymentExpiryLabel&&<small>Prazo para pagamento: {paymentExpiryLabel} (horário da arena).</small>}</>}</>}
     {['paid','processing','ready'].includes(order.status)&&<ol className="orderSteps" aria-label="Etapas do pedido"><li className="done">Pagamento confirmado</li><li className={order.status==='ready'?'done':order.status==='processing'?'working':'waiting'}>{order.status==='paid'?'Aguardando processamento':order.status==='ready'?'Vídeos preparados':'Preparando seus vídeos…'}</li><li className={order.status==='ready'?'done':'waiting'}>Disponível para download</li></ol>}{['paid','processing'].includes(order.status)&&<small role="status">Você pode sair e voltar pelo menu Meus vídeos.</small>}
     {order.status==='ready'&&<><p className="selectionHint" role="status">{expiryLabel?`Baixe até ${expiryLabel} (horário da arena).`:'Disponível por 2 horas após a preparação.'} Salve o vídeo no seu aparelho.</p><button className="primary" disabled={downloading||busy} onClick={()=>void getFiles(active)}>{loadingLinks?'Consultando arquivos…':files.length?'Renovar links de download':'Consultar arquivos'}</button>{loadingLinks&&files.length===0&&<Skeleton kind="files" label="Consultando arquivos…"/>}{!loadingLinks&&files.length===0&&!error&&<small>Consulte os arquivos para baixar seus vídeos.</small>}{files.length>0&&<DownloadFiles key={order.id} files={files} onBusy={setTransferring}/>}</>}
     {order.status==='expired'&&<Notice kind="info">{order.download_expires_at?'O prazo de 2 horas para baixar este vídeo terminou. Arquivos já salvos no aparelho não são afetados.':'O prazo para pagamento terminou. Nenhum vídeo foi liberado. Você pode criar um novo pedido.'}</Notice>}{order.status==='expired'&&quote&&active.court===court&&JSON.stringify(active.body.ranges)===JSON.stringify(ranges)&&active.body.mode===mode&&active.body.delivery===(mode==='full_hour'?'combined':delivery)&&<button type="button" className="primary" disabled={busy||downloading} onClick={()=>{if(window.confirm('Criar um novo pedido para esta seleção expirada?'))void create(active.token);}}>Criar novo pedido</button>}{order.status==='failed'&&<Notice kind="error">Não foi possível preparar os vídeos. Atualize o status ou procure a administração da arena.</Notice>}</>:busy?<Skeleton kind="order" label="Consultando pedido…"/>:<><small>A seleção original foi guardada neste aparelho. Você pode tentar novamente sem duplicar o pedido.</small><button className="primary" disabled={busy} onClick={()=>void load(active)}>{busy?'Consultando…':active.id?'Consultar novamente':'Tentar envio'}</button></>}
     {order&&<button className="secondary" disabled={busy||downloading} onClick={()=>void load(active)}>Atualizar status</button>}
     <button className="quiet" disabled={busy||downloading} onClick={newPurchase}>Voltar à seleção / nova compra</button>
   </section>:<form id="arena-checkout-form" ref={formRef} className={formVisible?'checkoutForm mobileActionVisible':'checkoutForm'} onSubmit={e=>{e.preventDefault();void create();}}>
     {ranges.length>0&&<fieldset className="deliveryOptions"><legend>Como deseja receber?</legend>{(mode==='full_hour'?(['combined'] as Delivery[]):(['combined','individual','both'] as Delivery[])).map(option=><label key={option} className="deliveryOption"><input type="radio" name="delivery" value={option} checked={(mode==='full_hour'?'combined':delivery)===option} onChange={()=>setDelivery(option)}/><span><strong>{labels[option]}</strong><small>{descriptions[option]}</small></span></label>)}</fieldset>}
     <button type="submit" className="primary checkoutSubmit" disabled={!canSubmit}>{busy?'Criando pedido…':'Continuar para pagamento'}</button><small>Os vídeos ficam disponíveis para download por 2 horas após ficarem prontos. O valor é confirmado pelo servidor. Pedidos idênticos salvos neste aparelho são recuperados automaticamente. Pagamento real ainda não disponível.</small>
   </form>}
   {error&&<Notice kind="error">{error}</Notice>}
   <small className="orderPrivacy">Acesso ao pedido salvo neste navegador. Não limpe os dados do site se quiser recuperá-lo.</small>
 </div>;
}
