import {useEffect,useRef,useState} from 'react';
import {canBuffer,formatBytes,formatRemaining,transfer} from './download.mjs';
export type DownloadFile={name:string;url:string;size_bytes?:number};
type Progress={received:number;total:number;rate:number;remaining:number};
type Result={name:string;url:string};
type Writable={write:(data:Uint8Array)=>Promise<void>;close:()=>Promise<void>;abort:()=>Promise<void>};
type Picker=(options:{suggestedName:string;types:{description:string;accept:Record<string,string[]>}[]})=>Promise<{createWritable:()=>Promise<Writable>}>;
function diskPicker(){return (window as unknown as {showSaveFilePicker?:Picker}).showSaveFilePicker;}
const label=(name:string)=>name==='hora-completa.mp4'?'Hora completa':name==='melhores-momentos.mp4'?'Melhores momentos':name.replace(/jogada-(\d+)\.mp4/,'Jogada $1');
export default function DownloadFiles({files,onBusy}:{files:DownloadFile[];onBusy:(value:boolean)=>void}){
 const [current,setCurrent]=useState<string|null>(null),[progress,setProgress]=useState<Progress|null>(null),[message,setMessage]=useState(''),[error,setError]=useState(''),[result,setResult]=useState<Result|null>(null);
 const running=useRef<AbortController|null>(null),objectUrl=useRef<string|null>(null),mounted=useRef(true);
 useEffect(()=>{mounted.current=true;return()=>{mounted.current=false;running.current?.abort();if(objectUrl.current)URL.revokeObjectURL(objectUrl.current);};},[]);
 const picker=typeof window!=='undefined'&&window.isSecureContext&&typeof diskPicker()==='function';
 async function begin(file:DownloadFile,toDisk:boolean){
   if(running.current||!file.size_bytes||(!toDisk&&!canBuffer(file.size_bytes)))return;
   const controller=new AbortController();running.current=controller;onBusy(true);setCurrent(file.name);setProgress({received:0,total:file.size_bytes,rate:0,remaining:Infinity});setError('');setMessage('');setResult(null);
   if(objectUrl.current){URL.revokeObjectURL(objectUrl.current);objectUrl.current=null;}
   let writable:Writable|undefined;
   const chunks:Uint8Array<ArrayBuffer>[]=[];
   try{
     if(toDisk){const choose=diskPicker();if(!choose)throw new Error('Use o download do navegador.');const handle=await choose.call(window,{suggestedName:file.name,types:[{description:'Vídeo MP4',accept:{'video/mp4':['.mp4']}}]});controller.signal.throwIfAborted();writable=await handle.createWritable();}
     await transfer(file.url,file.size_bytes,controller.signal,async chunk=>{if(writable)await writable.write(chunk);else chunks.push(new Uint8Array(chunk));},p=>{if(mounted.current)setProgress(p);});
     if(writable){await writable.close();writable=undefined;if(mounted.current)setMessage('Vídeo salvo com sucesso.');}
     else if(mounted.current){const url=URL.createObjectURL(new Blob(chunks,{type:'video/mp4'}));objectUrl.current=url;setResult({name:file.name,url});setMessage('Transferência concluída. Toque em Salvar vídeo para finalizar.');}
   }catch(e){if(writable)await writable.abort().catch(()=>{});if(mounted.current){if(controller.signal.aborted||(e instanceof DOMException&&e.name==='AbortError'))setMessage('Download cancelado. Você pode tentar novamente.');else setError(e instanceof Error?e.message:'Não foi possível baixar o vídeo.');}}
   finally{running.current=null;if(mounted.current){setCurrent(null);setProgress(null);onBusy(false);}}
 }
 return <div className="downloadFiles">
   {files.map(file=>{const active=current===file.name;const small=canBuffer(file.size_bytes);const managed=!!file.size_bytes&&(small||picker);return <article key={file.name} className="downloadCard">
     <div className="downloadHeading"><span className="downloadIcon" aria-hidden="true">↓</span><div><strong>{label(file.name)}</strong><small>MP4 · {file.size_bytes?formatBytes(file.size_bytes):'Tamanho indisponível'}</small></div></div>
     {active&&progress?<div className="transferProgress"><div className="transferLine"><strong>{progress.received===progress.total?'Finalizando…':'Baixando vídeo…'}</strong><b>{Math.min(100,Math.floor(progress.received/progress.total*100))}%</b></div><progress aria-label="Progresso do download" value={progress.received} max={progress.total}/><div className="transferLine"><small>{formatBytes(progress.received)} de {formatBytes(progress.total)}</small><small>Faltam {formatBytes(progress.total-progress.received)}</small></div><div className="transferLine"><small>{progress.rate>0?`${formatBytes(progress.rate)}/s`:'Calculando velocidade…'}</small><small>{formatRemaining(progress.remaining)}</small></div><button type="button" className="secondary" onClick={()=>running.current?.abort()}>Cancelar download</button></div>:<>
     {result?.name===file.name?<a className="downloadFile" href={result.url} download={file.name}>Salvar vídeo no aparelho</a>:managed?<button className="primary" type="button" disabled={!!current} onClick={()=>void begin(file,picker)}>Baixar com progresso</button>:null}
     <a className="downloadFile nativeDownload" href={current?undefined:file.url} download={file.name} aria-disabled={!!current} referrerPolicy="no-referrer">{managed?'Usar download do navegador':'Baixar vídeo'}</a>
     {!managed&&<small>O navegador mostra o progresso em Downloads. Para arquivos grandes, prefira Wi-Fi.</small>}</>}
   </article>;})}
   {message&&<p className="selectionHint" role="status">{message}</p>}{error&&<p className="error" role="alert">{error}</p>}
   <small>Links válidos por 10 minutos. Se expirarem, renove acima. Não é necessário pagar novamente enquanto o pedido estiver disponível.</small>
 </div>;
}
