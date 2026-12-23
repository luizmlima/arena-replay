import {useEffect,useRef,useState} from 'react';
import TrimSlider from './TrimSlider';
import {Notice,Skeleton} from './Feedback';
import {friendlyError} from './feedback.mjs';
import {clock,dateKey,lengthSeconds} from './timeline.mjs';
import {editCart,previewClip} from './cart.mjs';
type Range={start:number;end:number};
type Props={court:string;cart:Range[];recordings:Range[];mode:'replay'|'full_hour';onChange:(ranges:Range[])=>void;requestPreview:(court:string,start:number,end:number,signal:AbortSignal)=>Promise<{url:string}>};
const elapsed=(s:number)=>`${Math.floor(s/60)}:${String(Math.floor(s%60)).padStart(2,'0')}`;
export default function Cart({court,cart,recordings,mode,onChange,requestPreview}:Props){
 const [open,setOpen]=useState<number|null>(null),[editing,setEditing]=useState<number|null>(null),[draft,setDraft]=useState<Range|null>(null),[editScope,setEditScope]=useState<Range|null>(null),[preview,setPreview]=useState<string|null>(null),[busy,setBusy]=useState(false),[error,setError]=useState('');
 const pending=useRef<AbortController|null>(null);
 function close(){pending.current?.abort();pending.current=null;setOpen(null);setEditing(null);setDraft(null);setEditScope(null);setPreview(null);setBusy(false);setError('');}
 useEffect(()=>()=>pending.current?.abort(),[]);
 const key=JSON.stringify(cart);
 useEffect(()=>{close();},[key,court]);
 async function watch(r:Range){
   close();setOpen(r.start);setBusy(true);const controller=new AbortController();pending.current=controller;
   const range=previewClip(r);
   try{const result=await requestPreview(court,range.start,range.end,controller.signal);if(!controller.signal.aborted)setPreview(result.url);}
   catch(e){if(!controller.signal.aborted)setError(friendlyError(e,'preview'));}
   finally{if(pending.current===controller){pending.current=null;setBusy(false);}}
 }
 if(!cart.length)return <Notice>Seu carrinho está vazio. Selecione uma jogada para começar.</Notice>;
 return <><div className="cartIntro"><strong>{mode==='full_hour'?'1 hora completa':`${cart.length} ${cart.length===1?'jogada':'jogadas'}`}</strong><small>{elapsed(lengthSeconds(cart))} de vídeo</small></div><div className="cartClips">{cart.map((r,i)=>{
   const recording=recordings.find(w=>w.start<=r.start&&w.end>=r.end);
   const candidate=editing===r.start&&draft&&recording?editCart(cart,i,draft,recording):null;
   // The editor uses seconds relative to a local window, not epoch milliseconds.
   const scope=recording&&editScope?{start:(editScope.start-recording.start)/1000,end:(editScope.end-recording.start)/1000}:null;
   const offset=draft&&recording?{start:(draft.start-recording.start)/1000,end:(draft.end-recording.start)/1000}:null;
   return <article className="cartClip" key={r.start}><div className="cartClipHeading"><div><strong>{mode==='full_hour'?'Hora completa':`Jogada ${i+1}`}</strong><small>{dateKey(r.start).split('-').reverse().join('/')} · {clock(r.start)} – {clock(r.end)}</small></div><b>{elapsed((r.end-r.start)/1000)}</b></div>
   <div className="cartClipActions"><button type="button" className="quiet" aria-expanded={open===r.start} onClick={()=>open===r.start?close():void watch(r)}>{open===r.start?'Fechar':'▶ Conferir'}</button>{mode==='replay'&&<button type="button" className="quiet" disabled={!recording} aria-expanded={editing===r.start} onClick={()=>{if(editing===r.start){close();return;}close();setEditing(r.start);setDraft({...r});if(recording)setEditScope({start:Math.max(recording.start,r.start-30000),end:Math.min(recording.end,r.end+30000)});}}>Editar</button>}<button type="button" className="quiet cartRemove" aria-label={`Remover ${mode==='full_hour'?'hora completa':`jogada ${i+1}`}`} onClick={()=>{close();onChange(cart.filter((_,j)=>i!==j));}}>Remover</button></div>
   {open===r.start&&<div className="cartPreview">{busy&&<><Skeleton kind="video" label="Preparando prévia…"/><small>Se o servidor estiver ocupado, tentaremos novamente.</small></>}{error&&<Notice kind="error" onRetry={()=>void watch(r)}>{error}</Notice>}{preview&&!error&&<video src={preview} controls playsInline preload="metadata" onError={()=>setError('Não foi possível reproduzir esta prévia.')}/>} {r.end-r.start>60000&&<small>Prévia dos primeiros 60 segundos deste trecho.</small>}</div>}
   {editing===r.start&&draft&&recording&&scope&&offset&&editScope&&<div className="cartEdit">{(editScope.start!==recording.start||editScope.end!==recording.end)&&<button type="button" className="quiet" onClick={()=>setEditScope(recording)}>Ver bloco inteiro</button>}<TrimSlider range={offset} scope={scope} saved={cart.filter((_,j)=>j!==i).map(x=>({start:(x.start-recording.start)/1000,end:(x.end-recording.start)/1000}))} position={null} labelTime={n=>clock(recording.start+n*1000)} onRange={x=>setDraft({start:recording.start+x.start*1000,end:recording.start+x.end*1000})} onDragStart={()=>{}} onSeek={()=>{}}/><small>{clock(draft.start)} – {clock(draft.end)} · {elapsed((draft.end-draft.start)/1000)}</small><div className="cartFine">{(['start','end'] as const).map(which=><div key={which}><span>{which==='start'?'Início':'Fim'}</span>{[-1,1].map(d=><button type="button" key={d} aria-label={`${which==='start'?'Início':'Fim'} ${d>0?'+':'−'}1 segundo`} disabled={draft[which]+d*1000<editScope.start||draft[which]+d*1000>editScope.end|| (which==='start'?draft.start+d*1000>=draft.end:draft.end+d*1000<=draft.start)} onClick={()=>setDraft({...draft,[which]:draft[which]+d*1000})}>{d>0?'+':'−'}1 s</button>)}</div>)}</div>{candidate?.error&&<p className="error" role="alert">{candidate.error}</p>}<div className="cartEditActions"><button type="button" className="secondary" onClick={close}>Cancelar</button><button type="button" className="primary" disabled={!candidate?.ranges} onClick={()=>{if(candidate?.ranges){close();onChange(candidate.ranges);}}}>Salvar ajuste</button></div></div>}
   </article>;
 })}</div><button className="quiet" type="button" onClick={()=>{if(window.confirm('Remover todas as jogadas desta quadra?')){close();onChange([]);}}}>Limpar seleção</button></>;
}
