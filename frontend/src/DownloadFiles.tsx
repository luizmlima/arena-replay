import {useEffect,useRef,useState} from 'react';
import {Notice} from './Feedback';
import {canBuffer,formatBytes,formatRemaining,transfer} from './download.mjs';
import {downloadError} from './feedback.mjs';
import {canPrepareShare,canShareFile,shareFile} from './share.mjs';
import {ticketExpiry,ticketExpired,expiryTime} from './library.mjs';
export type DownloadFile={name:string;url:string;size_bytes?:number};
type Progress={received:number;total:number;rate:number;remaining:number};
type Result={name:string;url:string;file:File};
type Writable={write:(data:Uint8Array)=>Promise<void>;close:()=>Promise<void>;abort:()=>Promise<void>};
type Picker=(options:{suggestedName:string;types:{description:string;accept:Record<string,string[]>}[]})=>Promise<{createWritable:()=>Promise<Writable>}>;
function diskPicker(){return (window as unknown as {showSaveFilePicker?:Picker}).showSaveFilePicker;}
const label=(name:string)=>name==='hora-completa.mp4'?'Hora completa':name==='melhores-momentos.mp4'?'Melhores momentos':name.replace(/jogada-(\d+)\.mp4/,'Jogada $1');
export default function DownloadFiles({files,onBusy}:{files:DownloadFile[];onBusy:(value:boolean)=>void}){
 const [current,setCurrent]=useState<string|null>(null),[progress,setProgress]=useState<Progress|null>(null),[message,setMessage]=useState(''),[error,setError]=useState(''),[result,setResult]=useState<Result|null>(null);
 const [sharing,setSharing]=useState(false),[now,setNow]=useState(()=>Date.now());
 const shareInProgress=useRef(false);
 const running=useRef<AbortController|null>(null),objectUrl=useRef<string|null>(null),mounted=useRef(true);
 useEffect(()=>{mounted.current=true;return()=>{mounted.current=false;running.current?.abort();if(objectUrl.current)URL.revokeObjectURL(objectUrl.current);};},[]);
 useEffect(()=>{setNow(Date.now());const timer=window.setInterval(()=>setNow(Date.now()),5000);return()=>window.clearInterval(timer);},[files]);
 const expiry=files.map(f=>ticketExpiry(f.url)).filter((v):v is number=>v!==null).sort((a,b)=>a-b)[0];
 const picker=typeof window!=='undefined'&&window.isSecureContext&&typeof diskPicker()==='function';
 async function begin(file:DownloadFile,toDisk:boolean,forShare=false){
   if(running.current||shareInProgress.current||!file.size_bytes||(!toDisk&&!canBuffer(file.size_bytes)))return;
   if(ticketExpired(file.url)){setError('Link expirado. Renove os links acima.');return;}
   const controller=new AbortController();running.current=controller;onBusy(true);setCurrent(file.name);setProgress({received:0,total:file.size_bytes,rate:0,remaining:Infinity});setError('');setMessage('');setResult(null);
   if(objectUrl.current){URL.revokeObjectURL(objectUrl.current);objectUrl.current=null;}
   let writable:Writable|undefined;
   const chunks:Uint8Array<ArrayBuffer>[]=[];
   try{
     if(toDisk){const choose=diskPicker();if(!choose)throw new Error('Use o download do navegador.');const handle=await choose.call(window,{suggestedName:file.name,types:[{description:'Vídeo MP4',accept:{'video/mp4':['.mp4']}}]});controller.signal.throwIfAborted();writable=await handle.createWritable();}
     await transfer(file.url,file.size_bytes,controller.signal,async chunk=>{if(writable)await writable.write(chunk);else chunks.push(new Uint8Array(chunk));},p=>{if(mounted.current)setProgress(p);});
     if(writable){await writable.close();writable=undefined;if(mounted.current)setMessage('Vídeo salvo com sucesso.');}
     else if(mounted.current){const prepared=new File(chunks,file.name,{type:'video/mp4'});const url=URL.createObjectURL(prepared);objectUrl.current=url;setResult({name:file.name,url,file:prepared});setMessage(forShare&&canShareFile(prepared,navigator)?'Vídeo pronto. Toque em Compartilhar vídeo.':'Transferência concluída. Toque em Salvar vídeo para finalizar.');}
   }catch(e){if(writable)await writable.abort().catch(()=>{});if(mounted.current){if(controller.signal.aborted||(e instanceof DOMException&&e.name==='AbortError'))setMessage('Download cancelado. Você pode tentar novamente.');else setError(downloadError(e));}}
   finally{running.current=null;if(mounted.current){setCurrent(null);setProgress(null);onBusy(false);}}
 }
 async function sharePrepared(file:File){
   if(running.current||shareInProgress.current)return;shareInProgress.current=true;setSharing(true);onBusy(true);setError('');setMessage('');
   try{await shareFile(file,navigator);if(mounted.current)setMessage('Compartilhamento concluído pelo sistema.');}
   catch(e){if(mounted.current){if(e instanceof DOMException&&e.name==='AbortError')setMessage('Compartilhamento cancelado.');else setError('Não foi possível compartilhar pelo site. Salve o vídeo e envie pelo aplicativo.');}}
   finally{shareInProgress.current=false;if(mounted.current){setSharing(false);onBusy(false);}}
 }
 return <div className="downloadFiles">
   {files.map(file=>{const active=current===file.name;const small=canBuffer(file.size_bytes);const managed=!!file.size_bytes&&(small||picker);const expired=ticketExpired(file.url,now);const prepared=result?.name===file.name?result:null;const shareable=canPrepareShare(file.size_bytes,navigator,window.isSecureContext);const blocked=!!current||sharing;return <article key={file.name} className="downloadCard">
     <div className="downloadHeading"><span className="downloadIcon" aria-hidden="true">↓</span><div><strong>{label(file.name)}</strong><small>MP4 · {file.size_bytes?formatBytes(file.size_bytes):'Tamanho indisponível'}</small></div></div>
     {active&&progress?<div className="transferProgress"><div className="transferLine"><strong>{progress.received===progress.total?'Finalizando…':'Baixando vídeo…'}</strong><b>{Math.min(100,Math.floor(progress.received/progress.total*100))}%</b></div><progress aria-label="Progresso do download" value={progress.received} max={progress.total}/><div className="transferLine"><small>{formatBytes(progress.received)} de {formatBytes(progress.total)}</small><small>Faltam {formatBytes(progress.total-progress.received)}</small></div><div className="transferLine"><small>{progress.rate>0?`${formatBytes(progress.rate)}/s`:'Calculando velocidade…'}</small><small>{formatRemaining(progress.remaining)}</small></div><button type="button" className="secondary" onClick={()=>running.current?.abort()}>Cancelar download</button></div>:<>
     {prepared?<a className="downloadFile" href={blocked?undefined:prepared.url} aria-disabled={blocked} download={file.name}>Salvar vídeo no aparelho</a>:managed?<button className="primary" type="button" disabled={blocked||expired} onClick={()=>void begin(file,picker)}>Baixar com progresso</button>:null}
     <a className="downloadFile nativeDownload" href={blocked||expired?undefined:file.url} download={file.name} aria-disabled={blocked||expired} referrerPolicy="no-referrer" onClick={e=>{if(blocked||ticketExpired(file.url)){e.preventDefault();if(!blocked)setError('Link expirado. Renove os links acima.');}}}>{managed?'Usar download do navegador':'Baixar vídeo'}</a>
     {!managed&&<small>O navegador mostra o progresso em Downloads. Para arquivos grandes, prefira Wi-Fi.</small>}
     {prepared&&canShareFile(prepared.file,navigator)?<button type="button" className="secondary shareVideo" disabled={blocked} onClick={()=>void sharePrepared(prepared.file)}>{sharing?'Abrindo compartilhamento…':'Compartilhar vídeo'}</button>:!prepared&&shareable?<button type="button" className="secondary shareVideo" disabled={blocked||expired} onClick={()=>void begin(file,false,true)}>Preparar para compartilhar</button>:<small>Para enviar pelo WhatsApp ou outro aplicativo, salve o vídeo no aparelho e compartilhe o arquivo.</small>}
     {expired&&<small role="status">Link temporário expirado. Renove acima para baixar novamente.</small>}</>}
   </article>;})}
   {message&&<Notice kind="info">{message}</Notice>}{error&&<Notice kind="error">{error}</Notice>}
   <small>{expiry!==undefined?(expiry<=now?'Links temporários expirados.':`Links temporários até ${expiryTime(expiry)} (horário da arena).`):'Links temporários válidos por até 10 minutos.'} Renove se necessário. Não é preciso pagar novamente enquanto o pedido estiver disponível.</small>
 </div>;
}
