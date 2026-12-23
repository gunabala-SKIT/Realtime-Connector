import { useEffect, useRef, useState, type ReactNode } from 'react';
import { modules, groups, docCategories } from './kitchen';
import { api, recordFileUrl, usePoll, type HealthRecord, type RecordStatus, type Settings } from './api';
import { CameraSelect, DashboardMonitor, Evidence, LivePage, SystemPage, ViolationsPage, ZonesPage, type Ctx } from './monitoring';
import { card, Dialog, Icon, input, primary, softButton, Tag } from './ui';
import overviewStill from './assets/kitchen-stills/overview.webp';

const pending = 'Pending|Pendiente', good = 'Compliant|Conforme', attention = 'Attention required|Requiere atención', verified = 'Verified|Verificado';
type FollowUp = {action:string; owner:string; due:string; recorded:string; attempts:{by:string; notes:string; pass:boolean; at:string}[]};
type Item = {id:number|null; mod:string; name:string; status:string; values:Record<string,string>; fileName?:string|null; followUp?:FollowUp|null; createdAt?:number; updatedAt?:number};
const statusCode:Record<string,RecordStatus>={[pending]:'pending',[good]:'compliant',[attention]:'attention',[verified]:'verified'};
const statusText=Object.fromEntries(Object.entries(statusCode).map(([text,code])=>[code,text])) as Record<RecordStatus,string>;
const toItem=(r:HealthRecord):Item=>({id:r.id,mod:r.module,name:r.name,status:statusText[r.status],values:r.values,fileName:r.file_name,followUp:r.follow_up as FollowUp|null,createdAt:r.created_at,updatedAt:r.updated_at});
type Modal = {kind:'edit'|'view'; item:Item} | {kind:'quick'|'score'};
const observationTime = 'Recorded at|Registrado el', inspector = 'Observed by|Observado por', notes = 'Notes / findings|Notas o hallazgos';
const yes = 'Yes|Sí', no = 'No|No', na = 'Not applicable|No aplica';
const hygieneFields = modules[0].fields
  .replace('Hairnet and gloves (manual verification)|Red y guantes (verificación manual)@check','Hairnet worn|Red colocada@check;Gloves worn|Guantes colocados@check')
  .replace('Soap and paper towels stocked|Jabón y papel disponibles@check','Soap stocked|Jabón disponible@check;Paper towels stocked|Papel disponible@check')
  .split(';').map(f=>f.split('@'));
const required='Required internal temperature (°C)|Temperatura interna requerida (°C)', measured='Measured internal temperature (°C)|Temperatura interna medida (°C)';
const isSighting=(mod:string,f:string)=>mod==='pest'&&f.includes('observations');
/** Why a form cannot be saved as compliant: every answer that reports a problem. */
function problems(mod:string, values:Record<string,string>):string[] {
  const fields=mod==='hygiene'?hygieneFields:(modules.find(m=>m.id===mod)?.fields||'').split(';').map(f=>f.split('@'));
  const found=fields.filter(([f,kind])=>kind==='check'&&values[f]===(isSighting(mod,f)?'Observed|Observado':no)).map(([f])=>f);
  if(mod==='cooking'){
    if(!values[required]||!values[measured])found.push('Required and measured internal temperatures are both needed|Se necesitan la temperatura interna requerida y la medida');
    else if(Number(values[measured])<Number(values[required]))found.push('Measured temperature is below the required temperature|La temperatura medida es menor que la requerida');
  }
  return found;
}
/** Days until a record's expiry date; 0 or less once it has passed. */
const daysLeft=(i:Item)=>{const v=i.values['Expiry date|Fecha de caducidad'];return v?Math.ceil((new Date(`${v}T23:59:59`).getTime()-Date.now())/86400000):null;};
const localNow=()=>{const d=new Date();return new Date(d.getTime()-d.getTimezoneOffset()*60000).toISOString().slice(0,16);};
function CameraImage({alt,src,contain=false}:{alt:string;src:string;contain?:boolean}) {
  const [failedSrc,setFailedSrc]=useState<string>();
  return !src||failedSrc===src
    ? <div className="absolute inset-0 grid place-items-center bg-soft p-2" role="img" aria-label={alt||undefined}><Icon name="camera" size={22}/></div>
    : <img src={src} onError={()=>setFailedSrc(src)} alt={alt} className={`absolute inset-0 h-full w-full ${contain?'object-contain':'object-cover'}`}/>;
}
function FilePreview({item,label}:{item:Item;label:string}) {
  const url=recordFileUrl(item.id!,item.updatedAt||0), ext=(item.fileName||'').toLowerCase().split('.').pop()||'';
  return <div className="my-4 rounded-lg border border-soft p-3">
    {['png','jpg','jpeg','webp','gif'].includes(ext)&&<img src={url} alt={label} className="mb-3 max-h-64 w-full object-contain"/>}
    {ext==='pdf'&&<iframe src={url} title={label} className="mb-3 h-72 w-full"/>}
    <a href={url} download={item.fileName||''} className="inline-block break-all font-bold underline">{item.fileName}</a>
  </div>;
}
export default function App() {
  const [lang,setLang]=useState('en');
  const t=(s:string)=>{const [en,es]=s.split('|');return lang==='es'?(es||en):en;};
  const [page,setPage]=useState('dashboard'), [collapsed,setCollapsed]=useState(false), [mobile,setMobile]=useState(false);
  const [group,setGroup]=useState<Record<string,boolean>>({}), [pop,setPop]=useState('');
  const [camera,setCamera]=useState(''), [overlay,setOverlay]=useState(true), [busy,setBusy]=useState(false);
  const [modal,setModal]=useState<Modal|null>(null), [toast,setToast]=useState(''),[error,setError]=useState('');
  const [query,setQuery]=useState(''),[filter,setFilter]=useState(''), [tab,setTab]=useState('');
  useEffect(()=>{document.documentElement.lang=lang;document.title='Kitchen Intelligence';},[lang]);
  useEffect(()=>{if(toast){const id=setTimeout(()=>setToast(''),3600);return ()=>clearTimeout(id);}},[toast]);
  const today=new Date();
  const date=today.toLocaleDateString(lang,{weekday:'long',month:'long',day:'numeric',year:'numeric'});
  const title=groups.flatMap(g=>g[1]).find(x=>x[0]===page)?.[2]||'Health Checks|Controles de higiene';
  const current=modules.find(m=>m.id===page);
  const system=usePoll('overview',async()=>{
    const [cameras,summary,latest,zones]=await Promise.all([api.cameras(),api.summary(),api.violations({limit:1}),api.zones()]);
    return {cameras,summary,zones,newest:latest[0]?.id??0};
  },5000);
  const cameras=system.data?.cameras||[], online=!!system.data&&!system.error;
  const selected=cameras.find(c=>c.id===camera)||cameras[0];
  const newest=system.data?.newest, lastSeen=useRef<number>(undefined);
  useEffect(()=>{
    if(newest===undefined)return;
    if(lastSeen.current!==undefined&&newest>lastSeen.current)setToast('New AI violation logged.|Nueva infracción de IA registrada.');
    lastSeen.current=newest;
  },[newest]);
  const health=usePoll('records',async()=>{
    const [records,summary]=await Promise.all([api.records(),api.recordSummary()]);
    return {items:records.map(toItem),summary};
  },10000);
  const items=health.data?.items||[];
  const total=(status:RecordStatus,mod?:string)=>Object.entries(health.data?.summary||{}).reduce((n,[m,c])=>!mod||m===mod?n+c[status]:n,0);
  const passed=total('compliant')+total('verified'), recorded=passed+total('attention')+total('pending');
  const score=recorded?`${Math.round(passed/recorded*100)}%`:'—';
  const counts={done:recorded-total('pending'),pending:total('pending'),active:cameras.filter(c=>c.connected).length};
  const activeToday=system.data?system.data.summary.by_status.open+system.data.summary.by_status.ack:0;
  const navigate=(id:string, f='')=>{setPage(id);setFilter(f);setQuery('');setTab('');setMobile(false);setPop('');setError(''); const g=groups.find(x=>x[1].some(y=>y[0]===id));if(g)setGroup(prev=>({...prev,[g[0]]:true}));window.scrollTo(0,0);};
  const show=(m:Modal)=>{setError('');setModal(m.kind==='edit'&&m.item.mod==='hygiene'&&m.item.status!==pending?{kind:'view',item:m.item}:m);setPop('');};
  const note=(s:string)=>setToast(s);
  const message=(e:unknown)=>`${t('Could not save.|No se pudo guardar.')} ${e instanceof Error?e.message:String(e)}`;
  const store=async(item:Item)=>{
    const body={name:item.name,status:statusCode[item.status],values:item.values,follow_up:item.followUp||null};
    const saved=toItem(await (item.id===null?api.addRecord(item.mod,body):api.updateRecord(item.id,item.updatedAt||0,body)));
    health.reload();
    return saved;
  };
  const dismiss=()=>{setModal(null);setError('');};
  const create=(mod:string)=>show({kind:'edit',item:{id:null,mod,name:'',status:pending,values:{}}});
  const tone=(s:string)=>[good,verified].includes(s)?'green':s===attention?'red':s===pending?'amber':'neutral';
  const status=(s:string)=><Tag tone={tone(s)}>{t(s)}</Tag>;
  const find=(name:string)=>t(name).toLowerCase().includes(query.trim().toLowerCase());
  const priorities=[...items.filter(i=>i.status===attention),...items.filter(i=>i.status===pending),...items.filter(i=>i.mod==='docs'&&i.status===verified&&(daysLeft(i)??99)<=30)];
  const openItem=(i:Item)=>show({kind:i.status===pending?'edit':'view',item:i});
  const newCheck=<button className={primary} onClick={()=>show({kind:'quick'})}><Icon name="plus" size={18}/>{t('New inspection|Nueva inspección')}</button>;
  const ctx:Ctx={t,lang,note,cameras,camera:selected,choose:setCamera};
  const heading=(name:string,desc:string,action?:ReactNode)=><div className="mb-6 flex flex-wrap items-end justify-between gap-4"><div><h1 className="font-display text-[clamp(1.65rem,3vw,2.15rem)] font-extrabold tracking-[-.045em] leading-tight">{t(name)}</h1><p className="mt-2 text-muted">{t(desc)}</p></div>{action}</div>;
  const section=(name:string,desc:string,control?:ReactNode)=><div className="flex flex-wrap items-center justify-between gap-2 px-5 py-4"><div><h2 className="font-display text-lg font-extrabold tracking-tight">{t(name)}</h2>{desc&&<p className="mt-0.5 text-muted">{t(desc)}</p>}</div>{control}</div>;
  const link=(label:string,fn:()=>void)=><button onClick={fn} className="inline-flex min-h-11 items-center gap-2 rounded-md font-bold text-ink hover:underline">{t(label)}<Icon name="arrow" size={16}/></button>;
  const evidence=()=><Evidence ctx={ctx} changed={system.reload} action={link('All violations|Todas las infracciones',()=>navigate('violations'))}/>;
  const dashboard=()=>{
    const kpis=[['heart',score,'Kitchen Health Score|Puntuación de higiene',recorded?`${passed}/${recorded} ${t('manual checks passed|controles manuales conformes')}`:health.data?'No manual checks yet|Aún no hay controles manuales':'Not loaded|Sin cargar','score','blue'],['shield',system.data?String(activeToday):'—','Active AI Violations|Infracciones activas de IA','Today · AI monitoring|Hoy · Monitoreo con IA','violations','red'],['circle',health.data?String(counts.done):'—','Completed Health Checks|Controles completados','Manual inspections|Inspecciones manuales','checksDone','green'],['clock',health.data?String(counts.pending):'—','Pending Health Checks|Controles pendientes','Manual inspections|Inspecciones manuales','checksPending','amber'],['activity',online&&counts.active?t('Online|En línea'):t('Offline|Sin conexión'),'AI Monitoring Status|Estado de monitoreo con IA',online?`${counts.active}/${cameras.length} ${t('cameras connected|cámaras conectadas')}`:'Backend not reachable|Servidor no disponible','system',online&&counts.active?'green':'amber']];
    return <>
      <div className="mb-6 flex flex-wrap items-end justify-between gap-4">
        <div><div className="mb-2 flex items-center gap-2 font-extrabold tracking-[.12em] uppercase"><span className="h-px w-5 bg-ink"/>{t('Operations overview|Resumen de operaciones')}</div><h1 className="font-display text-[clamp(1.8rem,3.3vw,2.5rem)] leading-tight font-extrabold tracking-[-.05em]">{t('Kitchen Dashboard|Panel de cocina')}</h1><p className="mt-2 text-muted">{t('A centralized view of kitchen safety, hygiene and AI monitoring.|Vista centralizada de seguridad, higiene y monitoreo con IA.')}</p></div>
        <div className="flex flex-wrap items-center gap-2.5"><span className="inline-flex min-h-11 items-center gap-2 rounded-lg border border-soft bg-white px-3.5 font-medium text-muted"><Icon name="calendar" size={17}/>{date}</span>{newCheck}</div>
      </div>
      <div className="mb-5 grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-5">{kpis.map(([icon,value,label,sub,dest,color])=><button key={dest} onClick={()=>dest==='score'?show({kind:'score'}):navigate(dest,dest==='violations'?'active':'')} className={`${card} group min-w-0 p-3.5 text-left hover:border-slateblue`}><div className="mb-2.5 flex items-center justify-between"><span className={`grid size-9 place-items-center rounded-lg ${color==='red'?'bg-[#f5dede] text-[#873c3c]':color==='green'?'bg-[#e0eee5] text-[#355d46]':color==='amber'?'bg-[#f7ecd8] text-[#745323]':'bg-[#edf1f6] text-[#425774]'}`}><Icon name={icon} size={18}/></span><Icon name="external" size={15} className="text-muted group-hover:text-ink"/></div><div className="font-display text-[27px] leading-tight font-extrabold tracking-tight">{value}</div><div className="mt-1 font-bold leading-tight">{t(label)}</div><div className="mt-1.5 text-muted">{t(sub)}</div></button>)}</div>
      <div className="mb-6 grid items-start gap-4 xl:grid-cols-[minmax(0,1.7fr)_minmax(0,1fr)]">
        <DashboardMonitor ctx={ctx} action={link('Open monitoring|Abrir monitoreo',()=>navigate('live'))}/>
        <div className={card}>{section('Priority actions|Acciones prioritarias','Manual checks that need follow-up|Controles manuales para seguimiento',<Tag tone="amber">{priorities.length} {t('to review|por revisar')}</Tag>)}
          <div className="px-5">{priorities.length?priorities.slice(0,5).map((i,n)=>{const m=modules.find(x=>x.id===i.mod)!;return <button key={i.id} onClick={()=>openItem(i)} className="flex min-h-[55px] w-full items-center gap-3 border-t border-soft py-2 text-left hover:bg-paper"><span className={`grid size-8 shrink-0 place-items-center rounded-lg ${i.status===attention?'bg-[#f5dede] text-[#873c3c]':n===0?'bg-[#f7ecd8] text-[#745323]':'bg-[#edf1f6] text-[#425774]'}`}><Icon name={m.icon} size={16}/></span><span className="min-w-0 flex-1"><strong className="block leading-tight">{t(i.name)}</strong><span className="mt-0.5 block leading-tight text-muted">{t(m.title)}</span></span><Icon name="chevron" size={15} className="text-muted"/></button>}):<p className="py-4 text-muted">{t('No priorities to review.|No hay prioridades por revisar.')}</p>}</div>
          <div className="border-t border-soft px-5">{link('View all pending checks|Ver todos los controles pendientes',()=>navigate('checksPending'))}</div>
        </div>
      </div>
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2"><div><h2 className="font-display text-xl font-extrabold tracking-tight">{t('Kitchen health checks|Controles de higiene')}</h2><p className="mt-1 text-muted">{t('Ten manual health and safety categories|Diez categorías de controles manuales')}</p></div><Tag tone="blue">{t('Manual inspections|Inspecciones manuales')}</Tag></div>
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-5">{modules.map(m=>{const p=total('pending',m.id),a=total('attention',m.id),ok=total('compliant',m.id)+total('verified',m.id);return <button key={m.id} onClick={()=>navigate(m.id)} className={`${card} p-4 text-left hover:border-slateblue`}><div className="mb-2 flex items-center justify-between"><Icon name={m.icon} className="text-slateblue"/><Icon name="chevron" size={15}/></div><strong>{t(m.title)}</strong><div className="mt-2"><Tag tone={a?'red':p?'amber':ok?'green':'neutral'}>{t(a?attention:p?pending:ok?good:'No records|Sin registros')}</Tag></div><div className="mt-2 text-muted">{p} {t('pending|pendientes')} · {a} {t('need attention|requieren atención')}</div></button>;})}</div>
      <div className="mt-5">{evidence()}</div>
    </>;
  };
  const search=(options:string[])=><div className="flex flex-wrap gap-2 px-5 pb-4"><label className="relative min-w-0 flex-1"><Icon name="search" size={17} className="pointer-events-none absolute left-3 top-3.5 text-muted"/><input aria-label={t('Search records|Buscar registros')} className={`${input} pl-9`} value={query} onChange={e=>setQuery(e.target.value)} placeholder={t('Search records…|Buscar registros…')}/></label><select aria-label={t('Filter by status|Filtrar por estado')} className={`${input} w-auto max-w-full`} value={filter} onChange={e=>setFilter(e.target.value)}><option value="">{t('All statuses|Todos los estados')}</option>{options.map(o=><option key={o} value={o==='active'?'active':o}>{t(o==='active'?'Active|Activas':o)}</option>)}</select></div>;
  const stamp=(s:string)=>new Date(s).toLocaleString(lang,{dateStyle:'medium',timeStyle:'short'});
  const recordDate=(i:Item)=>i.mod==='hygiene'&&i.values[observationTime]?stamp(i.values[observationTime]):Object.entries(i.values).find(([k,v])=>/^(Recorded at|Received on|Last updated|Inspection date|Completed at)/.test(k)&&v)?.[1]?.replace('T',' ')||(i.createdAt?new Date(i.createdAt*1000).toLocaleString(lang,{dateStyle:'medium',timeStyle:'short'}):'—');
  const expiry=(i:Item)=>{const days=daysLeft(i);return days!==null&&days<=30?<Tag tone={days<=0?'red':'amber'}>{t(days<=0?'Expired|Caducado':'Expiring soon|Próximo a vencer')}</Tag>:null;};
  const records=(list:Item[],label:string,docs=false,cleaning=false)=><div className={card}>{section(label,'Manual records|Registros manuales')}{search([pending,good,attention,verified])}
    {!list.length?<p className="border-t border-soft p-6 text-muted">{t(!health.data?'Loading…|Cargando…':query||filter||tab?'No records match your filters.|Ningún registro coincide con los filtros.':'No records yet.|Aún no hay registros.')}</p>:docs?<div className="grid gap-3 px-5 pb-5 sm:grid-cols-2 lg:grid-cols-3">{list.map(i=><div key={i.id} className="rounded-lg border border-soft p-4"><Icon name="file" className="mb-2 text-slateblue"/><h3 className="font-bold">{t(i.name)}</h3><p className="mt-1 break-all text-muted">{i.fileName||t('No file attached|Sin archivo adjunto')}</p><div className="mt-3 flex flex-wrap gap-2">{status(i.status)}{expiry(i)}</div><div className="mt-3 flex flex-wrap gap-2"><button className={softButton} onClick={()=>show({kind:'view',item:i})}>{t('Preview|Vista previa')}</button><button className={softButton} onClick={()=>show({kind:'edit',item:i})}>{t('Edit|Editar')}</button></div></div>)}</div>:<div className="overflow-x-auto"><table className="w-full text-left"><thead className="bg-soft/60"><tr>{['Record|Registro','Category|Categoría','Date|Fecha','Status|Estado','Actions|Acciones'].map(h=><th key={h} className="px-5 py-3 font-bold">{t(h)}</th>)}</tr></thead><tbody>{list.map(i=><tr key={i.id} className="border-t border-soft"><td className="min-w-36 px-5 py-3 font-bold">{t(i.name)}</td><td className="px-5 py-3 text-muted">{t(modules.find(m=>m.id===i.mod)!.title)}</td><td className="whitespace-nowrap px-5 py-3 text-muted">{recordDate(i)} {expiry(i)}</td><td className="px-5 py-3">{status(i.status)}</td><td className="px-5 py-1"><div className="flex gap-1.5">{cleaning&&i.status===pending&&<button disabled={busy} className={softButton} aria-label={t('Complete task|Completar tarea')} onClick={()=>void updateStatus(i,good)}><Icon name="check" size={16}/></button>}<button className={softButton} onClick={()=>show({kind:'view',item:i})}>{t('View|Ver')}</button><button className={softButton} onClick={()=>show({kind:'edit',item:i})}>{t('Edit|Editar')}</button></div></td></tr>)}</tbody></table></div>}
  </div>;
  async function updateStatus(i:Item, s:string) {
    const found=s===good?problems(i.mod,i.values):[];
    if(found.length){const why=blocked(found);setError(why);note(why);return;}
    const values=i.mod==='cleaning'&&s===good?{...i.values,'Completed at|Completado el':localNow()}:i.values;
    setBusy(true);
    try{await store({...i,status:s,values});dismiss();note('Record updated.|Registro actualizado.');}
    catch(e){setError(message(e));note(message(e));}
    finally{setBusy(false);}
  }
  const blocked=(found:string[])=>`${t('This cannot be marked compliant:|No se puede marcar como conforme:')} ${found.map(t).join('; ')}.`;
  const hygieneReview=(item:Item)=>{
    const follow=item.followUp, failed=hygieneFields.filter(([key])=>item.values[key]===no);
    const save=async(next:Item)=>{
      setBusy(true);setError('');
      try{setModal({kind:'view',item:await store(next)});requestAnimationFrame(()=>document.getElementById('hygiene-follow-up')?.focus());}
      catch(e){setError(message(e));}
      finally{setBusy(false);}
    };
    const followState=!follow?'Action required|Requiere acción':item.status===verified?'Verified and closed|Verificado y cerrado':follow.attempts.length?'Recheck failed · Action remains open|Verificación fallida · Acción aún abierta':'Awaiting verification|Pendiente de verificación';
    return <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">{status(item.status)}<span className="text-muted">{t('Manual observation|Observación manual')}{item.values[observationTime]?` · ${stamp(item.values[observationTime])}`:''}</span></div>
      <dl className="grid gap-2 sm:grid-cols-2">{[...hygieneFields.slice(0,2).map(([key])=>key),inspector].map(key=><div className="rounded-lg bg-soft p-3" key={key}><dt className="font-semibold">{t(key)}</dt><dd className="break-words">{t(item.values[key]||'—')}</dd></div>)}</dl>
      <div className="overflow-hidden rounded-lg border border-ink/20"><h3 className="bg-soft px-3 py-2 font-bold">{t('Observed checklist|Lista de observación')}</h3>{hygieneFields.filter(([,kind])=>kind==='check').map(([key])=><div className="flex items-center justify-between gap-3 border-t border-ink/15 px-3 py-2" key={key}><span>{t(key)}</span><Tag tone={item.values[key]===no?'red':item.values[key]===yes?'green':'neutral'}>{t(item.values[key]||'Not recorded|Sin registrar')}</Tag></div>)}</div>
      {item.values[notes]&&<div className="rounded-lg bg-soft p-3"><h3 className="font-bold">{t(notes)}</h3><p className="whitespace-pre-wrap break-words">{t(item.values[notes])}</p></div>}
      {item.fileName&&<FilePreview item={item} label={t('Inspection attachment|Adjunto de inspección')}/>}
      {item.status===pending&&<button className={primary} onClick={()=>show({kind:'edit',item})}>{t('Record observations|Registrar observaciones')}</button>}
      {failed.length>0&&<section className="space-y-3 rounded-lg border border-ink/20 p-4">
        <div className="flex flex-wrap items-center justify-between gap-2"><h3 id="hygiene-follow-up" tabIndex={-1} className="font-display text-lg font-extrabold">{t('Corrective action & verification|Acción correctiva y verificación')}</h3><div role="status"><Tag tone={item.status===verified?'green':'amber'}>{t(followState)}</Tag></div></div>
        <p>{t('Follow your site procedure to contain the issue. Do not clear the finding until all failed checks have been rechecked in person.|Siga el procedimiento del sitio para contener el problema. No cierre el hallazgo hasta verificar en persona todos los controles fallidos.')}</p>
        <ul className="list-disc space-y-1 pl-5">{failed.map(([key])=><li key={key}>{t(key)}</li>)}</ul>
        {!follow?<form className="space-y-3" onSubmit={e=>{
          e.preventDefault();const d=new FormData(e.currentTarget);
          const action=String(d.get('action')||'').trim(),owner=String(d.get('owner')||'').trim(),due=String(d.get('due')||'');
          if(!action||!owner||!due){setError('Enter the corrective action, owner and due date.|Ingrese la acción correctiva, la persona responsable y la fecha límite.');return;}
          void save({...item,followUp:{action,owner,due,recorded:new Date().toISOString(),attempts:[]}});
        }}>
          <label className="block font-semibold">{t('Containment and corrective action|Contención y acción correctiva')}<textarea className={`${input} mt-1`} name="action" rows={2} required/></label>
          <div className="grid gap-3 sm:grid-cols-2"><label className="block font-semibold">{t('Action owner|Responsable de la acción')}<input className={`${input} mt-1`} name="owner" required/></label><label className="block font-semibold">{t('Due date|Fecha límite')}<input className={`${input} mt-1`} name="due" type="date" required/></label></div>
          <button disabled={busy} className={primary}>{t('Assign corrective action|Asignar acción correctiva')}</button>
        </form>:<>
          <div className="rounded-lg bg-soft p-3"><p className="whitespace-pre-wrap break-words font-semibold">{follow.action}</p><p className="mt-1 break-words">{t('Owner|Responsable')}: {follow.owner} · {t('Due|Vence')}: {new Date(`${follow.due}T12:00:00`).toLocaleDateString(lang)}<br/>{t('Assigned|Asignada')}: {stamp(follow.recorded)}</p></div>
          {follow.attempts.length>0&&<ol className="space-y-2" aria-label={t('Verification history|Historial de verificación')}>{follow.attempts.map(a=><li className="rounded-lg bg-soft p-3" key={a.at}><div className="flex flex-wrap items-center gap-2"><Tag tone={a.pass?'green':'red'}>{t(a.pass?'Passed|Conforme':'Not resolved|Sin resolver')}</Tag><strong className="break-words">{a.by}</strong><span>{stamp(a.at)}</span></div><p className="mt-1 whitespace-pre-wrap break-words">{a.notes}</p></li>)}</ol>}
          {item.status!==verified&&<form key={follow.attempts.length} className="space-y-3" onSubmit={e=>{
            e.preventDefault();const d=new FormData(e.currentTarget);
            const by=String(d.get('by')||'').trim(),details=String(d.get('details')||'').trim(),result=d.get('result');
            if(!by||!details||!result){setError('Enter who performed the recheck, what they observed, and the outcome.|Ingrese quién verificó, qué observó y el resultado.');return;}
            const pass=result==='pass';
            void save({...item,status:pass?verified:attention,followUp:{...follow,attempts:[...follow.attempts,{by,notes:details,pass,at:new Date().toISOString()}]}});
          }}>
            <h4 className="font-bold">{t('Record an in-person recheck|Registrar verificación presencial')}</h4>
            <label className="block font-semibold">{t('Verified by|Verificado por')}<input className={`${input} mt-1`} name="by" required/></label>
            <label className="block font-semibold">{t('What was corrected and what did you observe?|¿Qué se corrigió y qué observó?')}<textarea className={`${input} mt-1`} name="details" rows={2} required/></label>
            <label className="block font-semibold">{t('Recheck outcome|Resultado de la verificación')}<select className={`${input} mt-1`} name="result" defaultValue="" required><option value="">{t('Select outcome|Seleccione el resultado')}</option><option value="fail">{t('Still unresolved · Keep open|Sin resolver · Mantener abierta')}</option><option value="pass">{t('All failed checks now pass · Close finding|Todos los controles fallidos ya cumplen · Cerrar hallazgo')}</option></select></label>
            <button disabled={busy} className={primary}>{t('Save recheck|Guardar verificación')}</button>
          </form>}
        </>}
        {error&&<p role="alert" className="font-bold text-[#752727]">{t(error)}</p>}
      </section>}
    </div>;
  };
  const moduleVisual=(m:typeof modules[number])=>{
    const rows=items.filter(i=>i.mod===m.id).sort((a,b)=>a.id!-b.id!);   // oldest first, as the charts read
    const sections:Record<string,string[][]>={
      receiving:[['box','Delivery inspections|Inspecciones de entrega','Supplier, product, condition and receiving temperature|Proveedor, producto, estado y temperatura'],['snow','Storage controls|Controles de almacenamiento','Cold storage, dry goods, FIFO and expiry dates|Almacenamiento en frío, productos secos, PEPS y caducidad']],
      pest:[['bug','Sightings & evidence|Avistamientos y evidencias','Record observations and attach a photo|Registre observaciones y adjunte una foto'],['file','Protection & service|Protección y servicio','Doors, windows, drains and service records|Puertas, ventanas, desagües y registros de servicio']],
      waste:[['trash','Food waste|Residuos alimentarios','Covered, identified bins and scheduled removal|Contenedores cubiertos e identificados y retiro programado'],['layers','Recycling|Reciclaje','Segregation and a clean collection area|Separación y zona de recolección limpia']],
      equipment:[['tools','Equipment checks|Controles de equipos','Refrigeration, probes and maintenance|Refrigeración, sondas y mantenimiento'],['scan','Facility inspection|Inspección de instalaciones','Surfaces, ventilation and lighting|Superficies, ventilación e iluminación']],
      cleaning:[['spray','Daily cleaning checklist|Lista de limpieza diaria','Complete tasks and verify food-contact surfaces|Complete tareas y verifique superficies de contacto'],['calendar','Deep-cleaning schedule|Programa de limpieza profunda','Review scheduled activities and completion records|Revise las actividades programadas y sus registros']],
    };
    if(m.id==='hygiene')return <div className={`${card} flex flex-wrap items-center justify-between gap-3 p-5`}><div><h2 className="font-display text-lg font-extrabold">{t('Manual hygiene workflow|Flujo manual de higiene')}</h2><p className="mt-1">{t('Open a record to review observations, assign an action and verify corrections. AI evidence is reviewed separately.|Abra un registro para revisar observaciones, asignar una acción y verificar las correcciones. La evidencia de IA se revisa por separado.')}</p></div><Tag tone="amber">{rows.filter(i=>i.status===attention).length} {t('open findings|hallazgos abiertos')}</Tag></div>;
    if(m.id==='prep')return <div className={`${card} grid items-center gap-4 p-4 sm:grid-cols-2`}><div className="relative h-40 overflow-hidden rounded-lg"><CameraImage src={overviewStill} alt={t('Example preparation area|Área de preparación de ejemplo')}/></div><div><Icon name="scan" className="mb-2 text-ink"/><h2 className="text-lg font-bold">{t('Preparation zones|Zonas de preparación')}</h2><p className="mt-1 text-muted">{t('Link an inspection to a saved camera zone; check separation and sanitation manually.|Vincule una inspección a una zona guardada y compruebe la separación y la desinfección manualmente.')}</p>{link('Open kitchen zones|Abrir zonas de cocina',()=>navigate('zones'))}</div></div>;
    if(m.id==='cooking'||m.id==='cooling'){
      const cooling=m.id==='cooling', choices=['Cooling|Enfriamiento','Hot holding|Conservación caliente','Cold holding|Conservación fría'];
      const selectedTab=tab||choices[0], key=cooling?[ 'Cooling temperature (°C)|Temperatura de enfriamiento (°C)','Hot holding temperature (°C)|Temperatura de conservación caliente (°C)','Cold holding temperature (°C)|Temperatura de conservación fría (°C)'][choices.indexOf(selectedTab)]:'Measured internal temperature (°C)|Temperatura interna medida (°C)';
      const readings=rows.filter(i=>i.values[key]);
      const latest=readings.at(-1)?.values[key], nums=readings.map(r=>Number(r.values[key]));
      const low=Math.min(...nums), range=Math.max(...nums)-low||1;
      return <div className={`${card} p-5`}><div className="flex flex-wrap items-center justify-between gap-2"><h2 className="font-display text-lg font-extrabold">{t(cooling?'Temperature timeline|Historial de temperatura':'Internal temperature readings|Lecturas de temperatura interna')}</h2>{cooling&&<div className="flex flex-wrap gap-2">{choices.map(c=><button key={c} className={`${softButton} ${selectedTab===c?'!bg-lavender':''}`} aria-pressed={selectedTab===c} onClick={()=>setTab(c)}>{t(c)}</button>)}</div>}</div><div className="mt-3 flex flex-wrap items-center gap-7"><div className="grid size-32 content-center justify-items-center rounded-full border-[9px] border-[#edf1f6] border-t-slateblue border-r-slateblue"><Icon name="thermo" className="text-slateblue"/><strong className="text-2xl">{latest?`${latest}°C`:'—'}</strong></div><div className="min-w-0 flex-1"><p className="font-bold">{t(latest?'Last recorded reading|Última lectura registrada':'No recorded readings|Sin lecturas registradas')}</p><p className="mt-1 text-muted">{t('Enter your site’s required limits in the inspection. The app does not prescribe limits.|Ingrese los límites exigidos por su instalación. La aplicación no establece límites.')}</p>{cooling&&readings.length>0&&<svg className="mt-3 h-14 w-full max-w-md rounded bg-paper" viewBox="0 0 250 55" preserveAspectRatio="none" role="img" aria-label={t('Recorded temperature trend|Tendencia de temperaturas registradas')}>{nums.length>1&&<polyline fill="none" stroke="#7088ab" strokeWidth="2" points={nums.map((n,i)=>`${10+i*230/(nums.length-1)},${nums.length===1?27:42-(n-low)*30/range}`).join(' ')}/ >}{nums.map((n,i)=><circle key={i} cx={10+i*230/Math.max(nums.length-1,1)} cy={nums.length===1?27:42-(n-low)*30/range} r="4" fill="#7088ab"/>)}</svg>}</div></div></div>;
    }
    if(m.id==='docs') return <div className={`${card} p-5`}><h2 className="font-display text-lg font-extrabold">{t('Required documentation|Documentación requerida')}</h2><div className="mt-3 flex flex-wrap gap-2">{docCategories.map(c=><button key={c} className={`${softButton} ${tab===c?'!bg-lavender':''}`} aria-pressed={tab===c} onClick={()=>setTab(tab===c?'':c)}>{t(c)}</button>)}</div></div>;
    return sections[m.id]&&<div className="grid gap-4 sm:grid-cols-2">{sections[m.id].map(([icon,label,desc],i)=><div className={`${card} p-5`} key={label}><span className="mb-3 grid size-10 place-items-center rounded-lg bg-[#edf1f6] text-[#425774]"><Icon name={icon}/></span><h2 className="font-display text-lg font-extrabold">{t(label)}</h2><p className="mt-1 text-muted">{t(desc)}</p>{link(i===0?'Record a check|Registrar control':'Open related checklist|Abrir lista relacionada',()=>show({kind:'edit',item:{id:null,mod:m.id,name:label,status:pending,values:m.id==='cleaning'&&i===1?{'Activity|Actividad':'Deep cleaning|Limpieza profunda'}:{}}}))}</div>)}</div>;
  };
  const cameraPage=()=> <>
    {heading(title,'Cameras are set in the backend file kitchen_ppe/configs/.env. Restart the backend after changing it.|Las cámaras se definen en el archivo kitchen_ppe/configs/.env del servidor. Reinicie el servidor después de cambiarlo.')}
    <div className={card}>{section('Configured cameras|Cámaras configuradas','Select a camera to open monitoring or edit its regions.|Seleccione una cámara para monitorear o editar sus regiones.')}
    {!cameras.length&&<p className="px-5 pb-5 text-muted">{t(system.data?'No cameras configured.|No hay cámaras configuradas.':'Waiting for the backend…|Esperando al servidor…')}</p>}
    {cameras.map(c=><div key={c.id} className="flex flex-wrap items-center gap-2 border-t border-soft px-5 py-3"><Icon name="camera" className="text-ink"/><div className="mr-auto"><strong>{c.name}</strong><p className="text-muted">{c.id}</p><div className="mt-1 flex flex-wrap gap-1.5"><Tag tone={c.connected?'green':'amber'}>{t(c.connected?'Connected|Conectada':'Not connected|Sin conexión')}</Tag><Tag tone={c.ppe?'green':'neutral'}>{t(c.ppe?'PPE checks on|Controles de EPP activos':'PPE checks off|Controles de EPP apagados')}</Tag></div></div><button className={softButton} onClick={()=>{setCamera(c.id);navigate('zones');}}>{t('Zones|Zonas')}</button><button className={primary} onClick={()=>{setCamera(c.id);navigate('live');}}>{t('Open feed|Abrir cámara')}</button></div>)}</div>
  </>;
  const settingsPage=()=> <>
    {heading(title,'PPE and handwashing rules for every camera. Changes apply at once and stay after a restart.|Reglas de EPP y lavado para todas las cámaras. Los cambios se aplican al instante y se conservan al reiniciar.')}
    <SettingsForm t={t} note={note}/>
  </>;
  const modalContent=()=>{
    if(!modal)return null;
    let label='', body:ReactNode=null;
    if(modal.kind==='quick'){
      label='New inspection|Nueva inspección';
      body=<div className="grid gap-2 sm:grid-cols-2">{modules.map(m=><button className={`${softButton} justify-start text-left`} key={m.id} onClick={()=>create(m.id)}><Icon name={m.icon} size={17}/>{t(m.title)}</button>)}</div>;
    }
    if(modal.kind==='score'){
      label='Kitchen Health Score|Puntuación de higiene';
      body=<><div className="mb-2 font-display text-4xl font-extrabold">{score}</div><p>{t('Manual checks that are compliant or verified, out of all manual checks recorded. Pending checks and open findings lower it.|Controles manuales conformes o verificados, sobre el total de controles registrados. Los pendientes y los hallazgos abiertos la reducen.')}</p>
        <dl className="mt-4 grid grid-cols-3 gap-3">{([['Passed|Conformes',passed],[attention,total('attention')],[pending,total('pending')]] as const).map(([k,v])=><div key={k} className="rounded-lg bg-paper p-3"><dt className="text-muted">{t(k)}</dt><dd className="text-xl font-bold">{v}</dd></div>)}</dl><p className="mt-3 text-muted">{t('AI violations are counted separately and are not part of this score.|Las infracciones de IA se cuentan aparte y no forman parte de esta puntuación.')}</p></>;
    }
    if(modal.kind==='edit'||modal.kind==='view'){
      const item=modal.item,m=modules.find(x=>x.id===item.mod)!, docs=m.id==='docs';
      const hygiene=m.id==='hygiene';
      const fields=hygiene?[...hygieneFields,[inspector,'text']]:m.fields.split(';').map(f=>f.split('@'));
      const nameLabel=docs?'Document name|Nombre del documento':'Inspection name|Nombre de la inspección';
      label=modal.kind==='view'?item.name:item.id!==null?'Edit record|Editar registro':docs?'Upload document|Cargar documento':'New inspection|Nueva inspección';
      if(modal.kind==='view'&&hygiene){
        body=hygieneReview(item);
      } else if(modal.kind==='view'){
        body=<><div className="mb-4 flex flex-wrap items-center gap-2">{status(item.status)}{expiry(item)}<span className="text-muted">{t(m.title)}</span></div>
          {Object.entries(item.values).filter(([,v])=>v).length?<dl className="grid gap-3 sm:grid-cols-2">{Object.entries(item.values).filter(([,v])=>v).map(([k,v])=><div key={k} className="rounded-lg bg-paper p-3"><dt className="font-bold">{t(k)}</dt><dd className="mt-1 break-words text-muted">{t(v)}</dd></div>)}</dl>:<p className="text-muted">{t('No additional details recorded.|No se registraron detalles adicionales.')}</p>}
          {item.fileName?<FilePreview item={item} label={t('Attached file preview|Vista previa del archivo adjunto')}/>:docs&&<p className="my-3 text-muted">{t('This record has no attached file.|Este registro no tiene archivo adjunto.')}</p>}
          <div className="mt-4 flex flex-wrap gap-2"><button className={softButton} onClick={()=>show({kind:'edit',item})}>{t('Edit|Editar')}</button>{(docs?[verified]:[good,attention]).map(s=><button disabled={busy} className={s===attention?softButton:primary} key={s} onClick={()=>void updateStatus(item,s)}>{t(docs?'Verify document|Verificar documento':s)}</button>)}</div>{error&&<p role="alert" className="mt-3 text-[#873c3c]">{t(error)}</p>}</>;
      } else {
        body=<form key={item.id??item.mod} noValidate className="space-y-4" onSubmit={async e=>{
          e.preventDefault();
          const form=e.currentTarget, data=new FormData(form), name=String(data.get('name')).trim();
          if(!name){setError('Enter a record name before saving.|Introduzca un nombre antes de guardar.');return;}
          if(!form.checkValidity()){setError('Review the required fields and entered values.|Revise los campos obligatorios y los valores ingresados.');form.reportValidity();return;}
          const values=Object.fromEntries([...fields.map(([f])=>f),notes].map(f=>[f,String(data.get(f)||'').trim()]));
          const failed=hygiene&&fields.some(([f,kind])=>kind==='check'&&values[f]===no);
          if(hygiene&&fields.some(([f])=>!values[f])){setError('Complete every observation and identify the staff member, shift and observer.|Complete las observaciones e identifique al empleado, el turno y el observador.');return;}
          if(failed&&!values[notes]){setError('Describe the noncompliant observation before saving.|Describa la observación no conforme antes de guardar.');return;}
          if(hygiene)values[observationTime]=new Date().toISOString();
          const picked=data.get('file'), file=picked instanceof File&&picked.size?picked:null;
          if(docs&&!item.fileName&&!file){setError('Choose a document to upload.|Seleccione un documento para cargar.');return;}
          if(file&&file.size>20*1024*1024){setError('The file is over 20 MB.|El archivo supera los 20 MB.');return;}
          const result=hygiene?(failed?attention:good):String(data.get('result')), found=result===good?problems(m.id,values):[];
          if(found.length){setError(blocked(found));return;}
          setBusy(true);setError('');
          let saved:Item;
          try{saved=await store({...item,name:name===t(item.name)?item.name:name,status:result,values,followUp:item.followUp});}
          catch(err){setError(message(err));setBusy(false);return;}
          try{if(file){saved=toItem(await api.attachFile(saved.id!,file));health.reload();}}
          catch(err){setModal({kind:'edit',item:saved});setError(`${t('The record was saved, but not its file.|El registro se guardó, pero no su archivo.')} ${err instanceof Error?err.message:String(err)}`);setBusy(false);return;}
          setBusy(false);
          if(hygiene)show({kind:'view',item:saved});else {dismiss();note('Record saved.|Registro guardado.');}
        }}>
          <p className="text-muted">{t(m.title)} · {t('Manual workflow|Flujo manual')}</p>{hygiene&&<p>{t('Record what you observed. Any “No” opens a finding and requires notes and follow-up. Use “Not applicable” only when a handwashing trigger did not occur.|Registre lo observado. Cualquier «No» abre un hallazgo que requiere notas y seguimiento. Use «No aplica» solo si no ocurrió esa situación de lavado de manos.')}</p>}
          <label className="block font-bold">{t(nameLabel)}<input name="name" className={`${input} mt-1`} defaultValue={t(item.name)} required/></label>
          <div className="grid gap-3 sm:grid-cols-2">{fields.map(([f,kind])=>{
            const pestObs=isSighting(m.id,f);
            const options=kind==='check'?(pestObs?['Not observed|No observado','Observed|Observado']:hygiene&&!f.startsWith('Washed')?[yes,no]:[yes,no,na]):kind==='zone'?[...new Set([...(item.values[f]?[item.values[f]]:[]),...(system.data?.zones||[]).map(z=>z.name)])]:kind==='holding'?['Cooling|Enfriamiento','Hot holding|Conservación caliente','Cold holding|Conservación fría']:kind==='category'?docCategories:null;
            return <label key={f} className="block min-w-0 font-semibold">{t(f)}{options?<select required={hygiene} name={f} className={`${input} mt-1 font-normal`} defaultValue={item.values[f]||(kind==='category'?docCategories[0]:'')}><option value="">{t('Select…|Seleccione…')}</option>{options.map(o=><option key={o} value={o}>{t(o)}</option>)}</select>:<input required={hygiene} type={kind||'text'} step={kind==='number'?'any':undefined} name={f} className={`${input} mt-1 font-normal`} defaultValue={item.values[f]||''}/>}</label>;
          })}</div>
          <label className="block font-semibold">{t(notes)}<textarea className={`${input} mt-1`} name={notes} rows={2} defaultValue={item.values[notes]||''}/></label>
          <label className="block font-semibold">{t(docs?'File attachment|Archivo adjunto':'Attach evidence|Adjuntar evidencia')}<input type="file" name="file" accept={docs?undefined:'image/*,application/pdf'} className={`${input} mt-1 file:mr-3 file:rounded file:bg-paper file:px-2 file:py-1`}/></label>{item.fileName&&<p className="break-all text-muted">{item.fileName}</p>}
          {!hygiene&&<label className="block font-semibold">{t('Status|Estado')}<select name="result" className={`${input} mt-1`} defaultValue={item.status}>{(docs?[pending,verified,attention]:[pending,good,attention]).map(s=><option key={s} value={s}>{t(s)}</option>)}</select></label>}
          {error&&<p role="alert" className="text-[#873c3c]">{t(error)}</p>}
          <div className="flex flex-wrap justify-end gap-2"><button type="button" onClick={dismiss} className={softButton}>{t('Cancel|Cancelar')}</button><button disabled={busy} className={primary}>{t('Save record|Guardar registro')}</button></div>
        </form>;
      }
    }
    return <Dialog key={modal.kind} title={t(label)} label={t('Close dialog|Cerrar diálogo')} close={dismiss}>{body}</Dialog>;
  };
  const allChecks=page==='checksDone'||page==='checksPending';
  const aiPage=['live','violations','zones','system','cameras'].includes(page);
  const matches=(i:Item)=>(!filter||i.status===filter)&&find(i.name);
  let content:ReactNode;
  if(page==='dashboard')content=dashboard();
  else if(page==='live')content=<>{heading(title,'Live cameras, tracking, PPE and handwashing status.|Cámaras en vivo, seguimiento, EPP y lavado de manos.',<div className="flex flex-wrap gap-2"><button className={softButton} aria-pressed={overlay} onClick={()=>setOverlay(!overlay)}><Icon name="layers"/>{t(overlay?'Hide annotations|Ocultar anotaciones':'Show annotations|Mostrar anotaciones')}</button><button className={softButton} onClick={()=>navigate('zones')}>{t('Kitchen zones|Zonas de cocina')}</button></div>)}<LivePage ctx={ctx} overlay={overlay} evidence={evidence()}/></>;
  else if(page==='violations')content=<>{heading(title,'Review AI events and their evidence. Manual findings are kept separately.|Revise eventos de IA y su evidencia. Los hallazgos manuales se mantienen separados.')}<ViolationsPage key={filter} ctx={ctx} active={filter==='active'} changed={system.reload}/></>;
  else if(page==='zones')content=<>{heading(title,'Draw and edit the monitoring regions of each camera.|Dibuje y edite las regiones de monitoreo de cada cámara.',<CameraSelect ctx={ctx}/>)}<ZonesPage key={selected?.id||''} ctx={ctx}/></>;
  else if(page==='system')content=<>{heading(title,'Camera connections, stream diagnostics and AI monitoring health.|Conexiones, diagnósticos de transmisión y estado de IA.',<CameraSelect ctx={ctx}/>)}<SystemPage ctx={ctx}/></>;
  else if(page==='cameras')content=cameraPage();
  else if(page==='settings')content=settingsPage();
  else if(current)content=<>{heading(current.title,current.desc,<button className={primary} onClick={()=>create(current.id)}><Icon name="plus"/>{t(current.id==='docs'?'Upload document|Cargar documento':'Add inspection|Añadir inspección')}</button>)}<div className="space-y-4">{moduleVisual(current)}{records(items.filter(i=>i.mod===current.id&&matches(i)&&!(current.id==='docs'&&tab&&i.values['Category|Categoría']!==tab)),current.id==='cleaning'?'Cleaning tasks & records|Tareas y registros de limpieza':current.id==='docs'?'Document library|Biblioteca de documentos':'Inspection records|Registros de inspección',current.id==='docs',current.id==='cleaning')}</div></>;
  else if(allChecks)content=<>{heading(page==='checksDone'?'Completed Health Checks|Controles completados':'Pending & priority checks|Controles pendientes y prioritarios','Review manual kitchen health checks across all categories.|Revise los controles manuales de todas las categorías.',newCheck)}{records(items.filter(i=>matches(i)&&(page==='checksDone'?i.status!==pending:[pending,attention].includes(i.status))),'Health-check records|Registros de controles')}</>;
  const pageLabel=page==='checksDone'?'Completed checks|Controles completados':page==='checksPending'?'Pending & priority checks|Controles pendientes y prioritarios':title;
  return <div className="min-h-dvh lg:flex">
    {mobile&&<button className="fixed inset-0 z-30 bg-ink/40 lg:hidden" onClick={()=>setMobile(false)} aria-label={t('Close navigation|Cerrar navegación')}/>}
    <aside id="main-nav" className={`fixed inset-y-0 left-0 z-40 flex max-w-[calc(100%-48px)] flex-col border-r border-[#d4d3d8] bg-soft lg:sticky lg:top-0 lg:h-dvh lg:shrink-0 ${collapsed?'lg:w-[76px]':'lg:w-[250px]'} ${mobile?'flex w-[250px]':'hidden lg:flex'}`}>
      <button onClick={()=>navigate('dashboard')} className="flex min-h-[73px] w-full items-center gap-3 border-b border-[#d4d3d8] px-4 text-left hover:bg-lavender" aria-label="Kitchen Intelligence"><span className="grid size-10 shrink-0 place-items-center rounded-[11px] bg-slateblue text-white"><Icon name="layers" size={24}/></span><span className={collapsed?'lg:hidden':''}><span className="block font-display text-[15px] leading-tight font-extrabold tracking-[.07em]">KITCHEN</span><span className="block font-display text-[12px] font-extrabold tracking-[.13em]">INTELLIGENCE</span></span></button>
      <nav aria-label={t('Main navigation|Navegación principal')} className="min-h-0 flex-1 overflow-y-auto px-2.5 py-2">{groups.map(([g,entries])=>{
        const expanded=group[g]!==false;
        return <div key={g} className="mt-1.5"><button className={`flex min-h-11 w-full items-center justify-between gap-1 rounded-lg px-2 text-left font-extrabold tracking-[.05em] text-[#444858] hover:bg-lavender ${collapsed?'lg:hidden':''}`} aria-expanded={expanded} onClick={()=>setGroup(a=>({...a,[g]:!expanded}))}>{t(g)}<Icon name={expanded?'down':'chevron'} size={13}/></button>
          <div className={`${expanded?'':'hidden'} ${collapsed?'lg:block lg:border-t lg:border-[#d4d3d8] lg:pt-1':''}`}>{entries.map(([id,icon,label])=><button key={id} title={t(label)} aria-current={page===id?'page':undefined} aria-label={t(label)} onClick={()=>navigate(id)} className={`relative flex min-h-11 w-full items-center gap-2.5 rounded-lg px-2.5 py-1 text-left font-semibold leading-tight hover:bg-lavender ${collapsed?'lg:justify-center':''} ${page===id?'bg-lavender font-extrabold before:absolute before:inset-y-2 before:left-0 before:w-[3px] before:rounded-full before:bg-slateblue':'text-[#444858]'}`}><Icon name={icon} size={17}/><span className={collapsed?'lg:hidden':''}>{t(label)}</span></button>)}</div>
        </div>;
      })}</nav>
      <div className="border-t border-[#d4d3d8] p-2.5"><button className="hidden min-h-11 w-full items-center justify-center gap-2 rounded-lg font-bold hover:bg-lavender lg:flex" onClick={()=>setCollapsed(!collapsed)} aria-label={t(collapsed?'Expand sidebar|Expandir barra lateral':'Collapse sidebar|Contraer barra lateral')} aria-expanded={!collapsed}><Icon name="panel" size={18}/>{!collapsed&&t('Collapse sidebar|Contraer barra lateral')}</button><button className={`${softButton} w-full lg:hidden`} onClick={()=>setMobile(false)}>{t('Close menu|Cerrar menú')}</button></div>
    </aside>
    <div className="min-w-0 flex-1">
      <header className="relative z-20 flex min-h-[73px] flex-wrap items-center justify-between gap-x-3 gap-y-1 border-b border-soft bg-white px-4 py-2 lg:px-7">
        <div className="flex min-w-0 items-center gap-2.5"><button className={`${softButton} lg:hidden`} onClick={()=>setMobile(true)} aria-expanded={mobile} aria-controls="main-nav" aria-label={t('Open menu|Abrir menú')}><Icon name="menu"/></button><span className="hidden text-muted sm:inline">{t('Workspace|Espacio de trabajo')}</span><Icon name="chevron" size={13} className="hidden text-muted sm:block"/><strong>{t(pageLabel)}</strong></div>
        <div className="flex items-center gap-2">
          <label className="flex min-h-11 items-center gap-1.5 rounded-lg border border-soft bg-white px-2.5 font-bold"><Icon name="globe" size={16}/><select className="min-h-11 bg-white" aria-label={t('Language|Idioma')} value={lang} onChange={e=>setLang(e.target.value)}><option value="en">EN</option><option value="es">ES</option></select></label>
          <button className="relative grid min-h-11 min-w-11 place-items-center rounded-lg hover:bg-paper" aria-label={t('Notifications|Notificaciones')} aria-expanded={pop==='notifications'} onClick={()=>setPop(pop==='notifications'?'':'notifications')}><Icon name="bell" size={19}/>{priorities.length+activeToday>0&&<span className="absolute right-[11px] top-[9px] size-2 rounded-full border border-white bg-sand"/>}</button>
          <button className="flex min-h-11 items-center gap-2 rounded-lg border-l border-soft pl-2 pr-1 text-left hover:bg-paper" aria-label={t('User profile|Perfil de usuario')} aria-expanded={pop==='profile'} onClick={()=>setPop(pop==='profile'?'':'profile')}><span className="grid size-9 place-items-center rounded-full bg-[#e9edf3] font-extrabold text-[#425774]"><Icon name="user" size={18}/></span><span className="hidden sm:block"><strong className="block leading-tight">{t('Kitchen team|Equipo de cocina')}</strong><span className="block leading-tight text-muted">{t('Not signed in|Sin sesión')}</span></span><Icon name="down" size={14}/></button>
        </div>
        {!!pop&&<div className={`${card} absolute right-3 top-full mt-2 w-[min(22rem,calc(100%-24px))] p-4`}><div className="flex items-center justify-between"><strong>{t(pop==='profile'?'Profile|Perfil':'Notifications|Notificaciones')}</strong><button className={softButton} onClick={()=>setPop('')} aria-label={t('Close|Cerrar')}><Icon name="close" size={15}/></button></div>{pop==='profile'?<p className="mt-2 text-muted">{t('This app has no accounts yet. Anyone at this computer can view and change everything.|Esta aplicación aún no tiene cuentas. Cualquiera en este equipo puede ver y cambiar todo.')}</p>:priorities.length+activeToday?<div className="max-h-[60dvh] overflow-y-auto">
          {activeToday>0&&<button className="flex min-h-11 w-full items-center gap-2 border-t border-soft py-2 text-left font-bold hover:bg-paper" onClick={()=>navigate('violations','active')}><Icon name="shield" size={16} className="text-[#873c3c]"/>{activeToday} {t('active AI violations today|infracciones de IA activas hoy')}</button>}
          {priorities.slice(0,10).map(i=><button key={i.id} className="flex min-h-11 w-full items-center justify-between gap-2 border-t border-soft py-2 text-left hover:bg-paper" onClick={()=>openItem(i)}><span className="min-w-0 break-words">{t(i.name)}</span>{expiry(i)||status(i.status)}</button>)}
          {priorities.length>10&&<button className="min-h-11 w-full border-t border-soft text-left font-bold hover:bg-paper" onClick={()=>navigate('checksPending')}>{t('View all|Ver todos')} ({priorities.length})</button>}
        </div>:<p className="mt-2 text-muted">{t('No new notifications.|No hay notificaciones nuevas.')}</p>}</div>}
      </header>
      <main className="mx-auto max-w-[1640px] px-4 py-6 sm:px-6 lg:px-7 lg:py-7">
        {page!=='dashboard'&&<div className="mb-4 flex flex-wrap items-center gap-2 text-muted"><Tag tone="blue">{t(current||allChecks?'Client health checks|Controles del cliente':'Existing Kitchen PPE workflow|Flujo existente de Kitchen PPE')}</Tag><span>{t(aiPage?'Live data|Datos en vivo':page==='settings'?'Applies to the running checks|Se aplica a los controles en marcha':'Saved in the kitchen database|Guardado en la base de datos de la cocina')}</span></div>}
        {(system.error||health.error)&&<div role="alert" className="mb-4 rounded-lg bg-[#f5dede] px-4 py-3 text-[#873c3c]"><strong>{t(system.error?'Cannot reach the Kitchen PPE backend.|No se puede conectar con el servidor de Kitchen PPE.':'The health-check records cannot be loaded.|No se pueden cargar los registros de controles.')}</strong> {system.error?t('Start it with: python -m kitchen_ppe. This page reconnects by itself.|Inícielo con: python -m kitchen_ppe. Esta página se reconecta sola.'):health.error}</div>}
        {content}
        <footer className="mt-8 flex flex-wrap items-center justify-between gap-2 border-t border-soft py-4 text-muted"><span>KITCHEN INTELLIGENCE <span aria-hidden="true">·</span> {t('Kitchen PPE extension|Extensión de Kitchen PPE')}</span><span>{t(online?'Kitchen PPE backend connected|Servidor de Kitchen PPE conectado':'Kitchen PPE backend offline|Servidor de Kitchen PPE sin conexión')}</span></footer>
      </main>
    </div>
    {modalContent()}
    {toast&&<div role="status" className="fixed bottom-4 right-4 z-50 flex max-w-[calc(100%-32px)] items-center gap-2 rounded-lg border border-soft bg-white px-4 py-3 font-bold shadow-xl"><Icon name="circle" size={18} className="text-[#355d46]"/>{t(toast)}</div>}
  </div>;
}

function SettingsForm({t,note}:{t:(s:string)=>string;note:(s:string)=>void}) {
  const {data,error:loadError,reload}=usePoll('settings',api.settings,3600000);
  const [error,setError]=useState(''),[busy,setBusy]=useState(false);
  if(!data)return <div className={`${card} max-w-2xl p-5`}><p role={loadError?'alert':undefined}>{loadError?`${t('Could not load the settings.|No se pudo cargar la configuración.')} ${loadError}`:t('Loading…|Cargando…')}</p>{loadError&&<button className={`${softButton} mt-3`} onClick={reload}>{t('Try again|Reintentar')}</button>}</div>;
  const save=async(form:HTMLFormElement)=>{
    const d=new FormData(form), next:Settings={wash_min_s:Number(d.get('duration')),wash_valid_s:Number(d.get('validity'))*60,confirm_checks:Number(d.get('checks')),hairnet_absence_counts:d.has('hair')};
    setBusy(true);setError('');
    try{await api.saveSettings(next);note('Settings saved.|Configuración guardada.');}
    catch(e){setError(`${t('Could not save.|No se pudo guardar.')} ${e instanceof Error?e.message:String(e)}`);}
    finally{setBusy(false);}
  };
  const numbers:[string,string,number,number,number,string][]=[
    ['duration','Minimum washing duration (seconds)|Duración mínima de lavado (segundos)',data.wash_min_s,1,300,''],
    ['validity','Handwashing validity (minutes)|Vigencia del lavado (minutos)',Math.round(data.wash_valid_s/6)/10,0,1440,'0 means washing again on every entry.|0 significa lavarse en cada entrada.'],
    ['checks','Consecutive failed checks before confirmation|Controles fallidos consecutivos antes de confirmar',data.confirm_checks,1,60,'Checks run about once a second.|Los controles se hacen cerca de una vez por segundo.'],
  ];
  return <form className={`${card} max-w-2xl space-y-4 p-5`} onSubmit={e=>{e.preventDefault();void save(e.currentTarget);}}>
    {numbers.map(([k,l,value,min,max,help])=><label key={k} className="block font-bold">{t(l)}<input className={`${input} mt-1`} name={k} type="number" min={min} max={max} step={k==='checks'?1:'any'} required defaultValue={value}/>{help&&<span className="mt-1 block font-normal text-muted">{t(help)}</span>}</label>)}
    <label className="flex min-h-11 items-center gap-3"><input type="checkbox" name="hair" defaultChecked={data.hairnet_absence_counts}/>{t('Count a clearly visible head with no hairnet seen as a violation|Contar como infracción una cabeza bien visible en la que no se ve red')}</label>
    <p className="text-muted">{t('Turning this on finds more cases, but can wrongly flag people who are wearing a hairnet.|Al activarlo se detectan más casos, pero puede señalar por error a personas que sí llevan red.')}</p>
    {error&&<p role="alert" className="text-[#873c3c]">{error}</p>}
    <button className={primary} disabled={busy}>{t('Save settings|Guardar configuración')}</button>
  </form>;
}
