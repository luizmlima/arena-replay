'use strict';
const $ = (id) => document.getElementById(id);
let password = null, generation = 0;
const brl = new Intl.NumberFormat('pt-BR', {style: 'currency', currency: 'BRL'});
const number = new Intl.NumberFormat('pt-BR', {maximumFractionDigits: 1});
const gb = (n) => `${number.format(n / 1e9)} GB`;
const fmt = (v) => v ? new Date(v).toLocaleString('pt-BR', {timeZone:'America/Fortaleza'}) : 'Não registrado';
const court = (v) => `Quadra ${v.slice(-2)}`;
const statuses = {pending_payment:'Aguardando pagamento',paid:'Pagamento simulado',processing:'Processando',ready:'Pronto',failed:'Falha no processamento',expired:'Expirado'};
const deliveries = {combined:'Compilado',individual:'Individual',both:'Ambos'};
function el(tag, text, cls) { const n = document.createElement(tag); if (text !== undefined) n.textContent = text; if(cls) n.className=cls; return n; }
function render(d) {
  $('updated').textContent = `Atualizado: ${fmt(d.as_of)}`;
  $('total').textContent = number.format(Object.values(d.counts).reduce((a,b)=>a+b,0));
  $('revenue').textContent = brl.format(d.simulated_paid_cents/100);
  $('pending').textContent = d.counts.pending_payment;
  $('ready').textContent = d.counts.ready;
  $('courts').replaceChildren(...d.cameras.map(c=>{const node=el('article',undefined,'court');node.append(el('strong',court(c.court)),el('p',c.recent_segment?'Segmento recente':'Sem segmento recente',c.recent_segment?'recent':''),el('p',fmt(c.last_segment_at)));return node;}));
  $('diskText').textContent = `${gb(d.disk.free)} livres de ${gb(d.disk.total)}`;
  $('disk').value = d.disk.total ? 100*d.disk.used/d.disk.total : 0;
  $('maintenance').textContent = `Última manutenção concluída: ${d.last_maintenance ? d.last_maintenance.split('-').reverse().join('/') : 'Não registrada'}`;
  $('orderCount').textContent = `Exibindo ${d.orders.length} pedidos mais recentes. Todos em ambiente de teste.`;
  $('orders').replaceChildren(...d.orders.map(o=>{const node=el('article',undefined,'order'), top=el('div',undefined,'order-top');top.append(el('strong',court(o.court)),el('strong',brl.format(o.price_cents/100)));node.append(top,el('p',statuses[o.status]||o.status,'status'),el('p',`${o.mode==='full_hour'?'Hora completa':'Replay'} · ${deliveries[o.delivery]||o.delivery} · ${number.format(o.duration_seconds)} s`),el('p',fmt(o.created_at)),el('p',`Pedido ${o.id}`));return node;}));
  if(!d.orders.length) $('orders').append(el('p','Nenhum pedido registrado.','muted'));
  const rows=[['Gravação padrão',`${d.defaults.start} – ${d.defaults.end}`],['Retenção',`${d.defaults.retention_days} dias`],['Manutenção',d.defaults.maintenance]];
  $('defaults').replaceChildren(...rows.flatMap(([a,b])=>[el('dt',a),el('dd',b)]));
}
function logout() {
  ++generation; password=null; $('password').value=''; $('dashboard').hidden=true; $('logout').hidden=true; $('login').hidden=false;
  for(const id of ['courts','orders','defaults']) $(id).replaceChildren();
  for(const id of ['updated','total','revenue','pending','ready','diskText','maintenance','orderCount']) $(id).textContent='';
  $('disk').value=0; $('notice').textContent=''; $('refresh').disabled=false; $('loginForm').querySelector('button').disabled=false;
}
async function refresh() {
  const request=++generation, secret=password;
  $('refresh').disabled=true; $('loginForm').querySelector('button').disabled=true;
  $('notice').textContent='Consultando dados…';
  try {
    const res=await fetch('/api/admin/overview',{headers:{Authorization:`Bearer ${secret}`},cache:'no-store'});
    if(request!==generation) return;
    if(res.status===401||res.status===404){logout();$('notice').textContent='Senha inválida ou painel desativado.';return;}
    if(!res.ok) throw new Error(res.status===503?'Manutenção em andamento. Tente novamente.':'Não foi possível consultar o painel.');
    const data=await res.json();if(request!==generation)return;
    render(data);$('login').hidden=true;$('dashboard').hidden=false;$('logout').hidden=false;$('notice').textContent='';
  } catch(e) {if(request===generation) $('notice').textContent=e.message||'Falha de conexão.';}
  finally {if(request===generation){$('refresh').disabled=false;$('loginForm').querySelector('button').disabled=false;}}
}
$('loginForm').addEventListener('submit',e=>{e.preventDefault();password=$('password').value;$('password').value='';refresh();});
$('refresh').addEventListener('click',refresh);$('logout').addEventListener('click',logout);
