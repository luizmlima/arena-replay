import {useEffect,useRef,useState} from 'react';
import DownloadFiles,{type DownloadFile} from './DownloadFiles';
import {readSaved,saveEntry,requestOrder,paymentConfig,simulatePayment,requestFiles,reserveEntry} from './checkout.mjs';

type Mode='replay'|'full_hour';
type Delivery='combined'|'individual'|'both';
type Body={mode:Mode;delivery:Delivery;ranges:{start:string;end:string}[]};
type Entry={token:string;court:string;body:Body;id:string|null};
type Order={id:string;court:string;mode:Mode;delivery:Delivery;price_cents:number;duration_seconds:number;status:string};
type Props={court:string;mode:Mode;ranges:Body['ranges'];quote:{price_cents:number;duration_seconds:number}|null;onMobileAction:(state:{visible:boolean;enabled:boolean;busy:boolean})=>void};
const money=(cents:number)=>new Intl.NumberFormat('pt-BR',{style:'currency',currency:'BRL'}).format(cents/100);
const labels:Record<Delivery,string>={combined:'Vídeo compilado',individual:'Vídeos individuais',both:'Receber ambos'};
const descriptions:Record<Delivery,string>={combined:'Todas as jogadas em um único arquivo.',individual:'Um arquivo para cada jogada.',both:'Vídeo compilado e arquivos separados.'};
const statuses:Record<string,string>={pending_payment:'Aguardando pagamento',paid:'Pagamento confirmado',processing:'Processando vídeos',ready:'Disponível para download',failed:'Falha no processamento',expired:'Pedido expirado'};
export default function Checkout({court,mode,ranges,quote,onMobileAction}:Props){
 const [entries,setEntries]=useState<Entry[]>([]),[active,setActive]=useState<Entry|null>(null),[order,setOrder]=useState<Order|null>(null),[delivery,setDelivery]=useState<Delivery>('combined'),[busy,setBusy]=useState(false),[error,setError]=useState(''),[storageOk,setStorageOk]=useState(false),[showHistory,setShowHistory]=useState(false);
 const [testEnabled,setTestEnabled]=useState(false);
 const [loadingLinks,setLoadingLinks]=useState(false),[transferring,setTransferring]=useState(false);
 const downloading=loadingLinks||transferring;
 const [files,setFiles]=useState<DownloadFile[]>([]);
 const inFlight=useRef(false),creating=useRef(false);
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
 useEffect(()=>{void paymentConfig().then(setTestEnabled).catch(()=>setTestEnabled(false));},[]);
 useEffect(()=>{setFiles([]);},[active?.id]);
 useEffect(()=>{
   if(!active?.id||!order||!['paid','processing'].includes(order.status))return;
   let stopped=false,polling=false;
   const poll=async()=>{if(inFlight.current||polling)return;polling=true;try{const next:Order=await requestOrder(active);if(!stopped)setOrder(current=>current?.id===next.id?next:current);}catch{/* Manual refresh remains available. */}finally{polling=false;}};
   const timer=window.setInterval(()=>void poll(),2000);
   return()=>{stopped=true;window.clearInterval(timer);};
 },[active?.id,order?.status]);
 async function pay(entry:Entry){
   if(inFlight.current||!testEnabled)return;inFlight.current=true;setBusy(true);setError('');
   try{const next:Order=await simulatePayment(entry);setOrder(next);}
   catch(e){setError(e instanceof Error?e.message:'Pagamento de teste indisponível.');}
   finally{inFlight.current=false;setBusy(false);}
 }
 async function getFiles(entry:Entry){
   if(downloading)return;setLoadingLinks(true);setError('');
   try{setFiles(await requestFiles(entry));}
   catch(e){setError(e instanceof Error?e.message:'Não foi possível liberar os links.');}
   finally{setLoadingLinks(false);}
 }
 async function persist(entry:Entry){const write=()=>saveEntry(localStorage,readSaved(localStorage),entry);const next:Entry[]=typeof navigator.locks?.request==='function'?await navigator.locks.request('arena-replay-order-reserve',write):write();setEntries(next);}
 async function load(entry:Entry){
   if(inFlight.current||downloading)return;inFlight.current=true;setBusy(true);setError('');setActive(entry);setOrder(null);setFiles([]);
   try {const result:Order=await requestOrder(entry);const updated={...entry,id:result.id};setOrder(result);setActive(updated);await persist(updated);}
   catch(e){setError(e instanceof Error?e.message:'Não foi possível concluir.');}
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
   }catch(e){setError(e instanceof Error?e.message:'Não foi possível salvar o pedido neste navegador.');}
   finally{creating.current=false;setBusy(false);}
 }
 function newPurchase(){if(inFlight.current||downloading)return;setActive(null);setFiles([]);setOrder(null);setError('');setShowHistory(false);}
 return <div id="checkout" className="checkout" aria-busy={busy}>
   {entries.length>0&&<><button type="button" className="quiet historyToggle" aria-expanded={showHistory} onClick={()=>setShowHistory(v=>!v)}>Meus pedidos neste aparelho ({entries.length})</button>{showHistory&&<div className="orderHistory">{entries.map(e=><button type="button" key={e.token} disabled={busy||downloading} onClick={()=>{setShowHistory(false);if(e.id)void load(e);else{setActive(e);setOrder(null);setError('');}}}><span>{e.court.replace('court','Quadra ')} · {e.body.mode==='full_hour'?'Hora completa':'Replay'}</span><small>{e.id?`Pedido ${e.id.slice(0,8)}`:'Envio pendente'}</small></button>)}</div>}</>}
   {active?<section className="orderSummary" aria-label="Pedido">
     <p className="eyebrow">SEU PEDIDO</p><h3>{order?statuses[order.status]??order.status:busy?'Consultando pedido…':active.id?'Pedido salvo · consulta indisponível':'Pedido pendente de envio'}</h3>
     {order?<><p className="orderNumber">Pedido {order.id.slice(0,8)}</p><dl><dt>Quadra</dt><dd>{order.court.replace('court','')}</dd><dt>Entrega</dt><dd>{labels[order.delivery]}</dd><dt>Total confirmado</dt><dd>{money(order.price_cents)}</dd></dl>{order.status==='pending_payment'&&<><button className="primary" disabled={busy||!testEnabled} onClick={()=>void pay(active)}>{busy?'Confirmando…':testEnabled?'Simular pagamento':'Pagamento em breve'}</button><small>Ambiente de teste. Nenhuma cobrança real.</small></>}
     {['paid','processing','ready'].includes(order.status)&&<ol className="orderSteps" aria-label="Etapas do pedido"><li className="done">Pagamento confirmado</li><li className={order.status==='ready'?'done':order.status==='processing'?'working':'waiting'}>{order.status==='paid'?'Aguardando processamento':order.status==='ready'?'Vídeos preparados':'Preparando seus vídeos…'}</li><li className={order.status==='ready'?'done':'waiting'}>Disponível para download</li></ol>}{['paid','processing'].includes(order.status)&&<small role="status">Você pode sair e voltar pelo menu Meus pedidos.</small>}
     {order.status==='ready'&&<><button className="primary" disabled={downloading||busy} onClick={()=>void getFiles(active)}>{loadingLinks?'Carregando…':files.length?'Renovar links de download':'Liberar downloads'}</button>{files.length>0&&<DownloadFiles key={order.id} files={files} onBusy={setTransferring}/>}</>}
     {order.status==='expired'&&<p role="status">Este pedido expirou. Volte à seleção para escolher outros trechos.</p>}{order.status==='expired'&&quote&&active.court===court&&JSON.stringify(active.body.ranges)===JSON.stringify(ranges)&&active.body.mode===mode&&active.body.delivery===(mode==='full_hour'?'combined':delivery)&&<button type="button" className="primary" disabled={busy||downloading} onClick={()=>{if(window.confirm('Criar um novo pedido para esta seleção expirada?'))void create(active.token);}}>Criar novo pedido</button>}{order.status==='failed'&&<p className="error" role="alert">Não foi possível preparar os vídeos. Nenhuma cobrança real foi feita. Consulte os logs do servidor.</p>}</>:<><small>A seleção original foi guardada neste aparelho. Você pode tentar novamente sem duplicar o pedido.</small><button className="primary" disabled={busy} onClick={()=>void load(active)}>{busy?'Consultando…':active.id?'Consultar novamente':'Tentar envio'}</button></>}
     {order&&<button className="secondary" disabled={busy||downloading} onClick={()=>void load(active)}>Atualizar status</button>}
     <button className="quiet" disabled={busy||downloading} onClick={newPurchase}>Voltar à seleção / nova compra</button>
   </section>:<form id="arena-checkout-form" ref={formRef} className={formVisible?'checkoutForm mobileActionVisible':'checkoutForm'} onSubmit={e=>{e.preventDefault();void create();}}>
     {ranges.length>0&&<fieldset className="deliveryOptions"><legend>Como deseja receber?</legend>{(mode==='full_hour'?(['combined'] as Delivery[]):(['combined','individual','both'] as Delivery[])).map(option=><label key={option} className="deliveryOption"><input type="radio" name="delivery" value={option} checked={(mode==='full_hour'?'combined':delivery)===option} onChange={()=>setDelivery(option)}/><span><strong>{labels[option]}</strong><small>{descriptions[option]}</small></span></label>)}</fieldset>}
     <button type="submit" className="primary checkoutSubmit" disabled={!canSubmit}>{busy?'Criando pedido…':'Continuar para pagamento'}</button><small>O valor é confirmado pelo servidor. Pedidos idênticos salvos neste aparelho são recuperados automaticamente. Pagamento real ainda não disponível.</small>
   </form>}
   {error&&<p className="error" role="alert">{error}</p>}
   <small className="orderPrivacy">Acesso ao pedido salvo neste navegador. Não limpe os dados do site se quiser recuperá-lo.</small>
 </div>;
}
