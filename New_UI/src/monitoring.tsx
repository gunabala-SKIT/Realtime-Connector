// The AI monitoring screens: live view, people, violations, zones and system status, on real backend data.
import { useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react';
import {
  api, frameUrl, snapshotUrl, streamUrl, usePoll,
  type Camera, type Decision, type Item, type People, type Point, type PPEStatus, type Violation, type ViolationStatus,
  type Wash, type Worn, type Zone, type ZoneKind,
} from './api';
import { card, Dialog, Icon, input, primary, softButton, Tag } from './ui';

export type Ctx = {
  t: (s: string) => string; lang: string; note: (s: string) => void;
  cameras: Camera[]; camera: Camera | undefined; choose: (id: string) => void;
};
type Live = { people: People | null; ppe: PPEStatus | null; zones: Zone[] };

const ITEM: Record<string, string> = { hairnet: 'Hairnet|Red', gloves: 'Gloves|Guantes', hand_wash: 'Hand wash|Lavado de manos' };
const NO_ITEM: Record<string, string> = { hairnet: 'No hairnet|Sin red para el cabello', gloves: 'No gloves|Sin guantes', hand_wash: 'No hand wash|Sin lavado de manos' };
const STATUS: Record<ViolationStatus, [string, string]> = {
  open: ['Open|Abierta', 'red'], ack: ['Acknowledged|Reconocida', 'amber'],
  closed: ['Closed|Cerrada', 'green'], false_alarm: ['False Alarm|Falsa alarma', 'neutral'],
};
const KIND: Record<ZoneKind, string> = {
  ppe: 'PPE Zone|Zona de EPP', sink: 'Wash Basin Zone|Zona de lavado', entry: 'Entry Line|Línea de entrada',
  way_out: 'Way out to another camera|Salida hacia otra cámara', way_in: 'Way in from another camera|Entrada desde otra cámara',
};
const KIND_HELP: Record<ZoneKind, string> = {
  ppe: 'Hairnet: draw it on the floor, people count by where they stand. Gloves: draw it on the table top, people count when their hands are over it.|Red: dibújela en el suelo; cuenta dónde está parada la persona. Guantes: dibújela sobre la mesa; cuenta cuando las manos están encima.',
  sink: 'Draw it over the basin. The hand-wash timer runs while hands are inside.|Dibújela sobre el lavamanos. El temporizador corre mientras las manos están dentro.',
  entry: 'Click 2 points across the doorway, on the floor. The arrow shows the way in.|Marque 2 puntos a lo ancho de la puerta, en el suelo. La flecha indica la entrada.',
  way_out: 'Draw it on the floor where people leave towards another camera.|Dibújela en el suelo por donde salen hacia otra cámara.',
  way_in: 'Draw it on the floor where people arrive from another camera.|Dibújela en el suelo por donde llegan desde otra cámara.',
};
const bad = (s?: Worn) => s === 'missing' || s === 'not_seen';
const errorText = (e: unknown) => e instanceof Error ? e.message : String(e);
const clock = (ts: number, lang: string) => new Date(ts * 1000).toLocaleTimeString(lang, { hour: '2-digit', minute: '2-digit' });
const violationName = (v: Violation, t: Ctx['t']) => v.items.map(i => t(NO_ITEM[i] || i)).join(' + ');
const cameraName = (cams: Camera[], id: string) => cams.find(c => c.id === id)?.name || id;
const washOn = (p: PPEStatus | null) => !!p && (p.wash.enabled || p.wash.follow);
const washOf = (p: PPEStatus | null, track: number | null) => washOn(p) && track !== null ? p!.wash.people.find(w => w.track_id === track) : undefined;
const label = (track: number | null, w?: Wash) => w?.person || (track === null ? '?' : `#${track}`);

export const useLive = (cam: string) => usePoll<Live>(`live:${cam}`, async () => {
  if (!cam) return { people: null, ppe: null, zones: [] };
  const [people, ppe, zones] = await Promise.all([api.people(cam), api.ppe(cam), api.zones(cam)]);
  return { people, ppe, zones };
}, 700);

export function SectionHead({ name, desc, control }: { name: string; desc?: string; control?: ReactNode }) {
  return <div className="flex flex-wrap items-center justify-between gap-2 px-5 py-4"><div><h2 className="font-display text-lg font-extrabold tracking-tight">{name}</h2>{desc && <p className="mt-0.5 text-muted">{desc}</p>}</div>{control}</div>;
}
export function CameraSelect({ ctx }: { ctx: Ctx }) {
  return <select aria-label={ctx.t('Select camera|Seleccionar cámara')} className="min-h-11 max-w-full rounded-lg border border-soft bg-white px-2 font-semibold" value={ctx.camera?.id || ''} onChange={e => ctx.choose(e.target.value)}>{ctx.cameras.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}</select>;
}

/** Zone outlines in the picture's own pixels, so nothing is stretched. The entry arrow points the way in. */
function ZoneShape({ points, kind, w, h, color, draft = false }: { points: Point[]; kind: ZoneKind; w: number; h: number; color: string; draft?: boolean }) {
  const px = points.map(([x, y]) => [x * w, y * h]), unit = Math.max(w, h) / 100;
  const line = kind === 'entry' || px.length < 3;
  let arrow: ReactNode = null;
  if (kind === 'entry' && px.length === 2) {
    const [[ax, ay], [bx, by]] = px, len = Math.hypot(bx - ax, by - ay) || 1;
    const nx = -(by - ay) / len, ny = (bx - ax) / len, mx = (ax + bx) / 2, my = (ay + by) / 2;
    const at = (along: number, side: number) => `${mx + nx * along * unit - ny * side * unit},${my + ny * along * unit + nx * side * unit}`;
    arrow = <><polyline points={`${at(0, 0)} ${at(4, 0)}`} stroke={color} strokeWidth={2} vectorEffect="non-scaling-stroke" /><polygon points={`${at(5.5, 0)} ${at(4, 1)} ${at(4, -1)}`} fill={color} /></>;
  }
  return <g fill="none">
    {line ? <polyline points={px.map(p => p.join(',')).join(' ')} stroke={color} strokeWidth={2.5} vectorEffect="non-scaling-stroke" />
      : <polygon points={px.map(p => p.join(',')).join(' ')} stroke={color} strokeWidth={2} strokeDasharray={draft ? undefined : '7 5'} vectorEffect="non-scaling-stroke" fill={color} fillOpacity={.15} />}
    {arrow}{draft && px.map(([x, y], i) => <circle key={i} cx={x} cy={y} r={unit * .7} fill={color} />)}
  </g>;
}
const zoneColor = (k: ZoneKind) => ({ ppe: '#ffffff', sink: '#54aeff', entry: '#f2b84b', way_out: '#b28cff', way_in: '#b28cff' })[k];

/** A box with the picture's own proportions, never taller than most of the screen. */
function Frame({ ratio, maxVh, children }: { ratio: number; maxVh: number; children: ReactNode }) {
  return <div className="rounded-lg bg-ink"><div className="relative isolate mx-auto overflow-hidden rounded-lg" style={{ aspectRatio: ratio, maxWidth: `calc(${maxVh}vh * ${ratio})` }}>{children}</div></div>;
}

function LiveFeed({ ctx, live, failed, overlay, large }: { ctx: Ctx; live?: Live; failed: boolean; overlay: boolean; large: boolean }) {
  const { t, camera } = ctx, up = !!camera?.connected && !failed;
  const [n, setN] = useState(() => Date.now());
  const img = useRef<HTMLImageElement>(null);
  // The stream ends when the camera or the server goes away: open a new one when they come back.
  useEffect(() => { if (up) setN(Date.now()); }, [up, camera?.id]);
  // Chrome keeps a removed <img> downloading an endless stream unless its address is cleared.
  useEffect(() => {
    const el = img.current;
    if (el && camera && !el.getAttribute('src')) el.src = streamUrl(camera.id, n);   // React's dev double-mount ran the cleanup
    return () => { if (el) el.src = ''; };
  }, [up, n, camera?.id]);
  const retry = useRef(0);
  useEffect(() => () => clearTimeout(retry.current), []);
  const size = live?.people?.frame, w = size?.width || 1280, h = size?.height || 720;
  const people = live?.people?.people || [], ppe = live?.ppe || null;
  return <Frame ratio={w / h} maxVh={large ? 72 : 42}>
    {up ? <img key={`${camera.id}-${n}`} ref={img} src={streamUrl(camera.id, n)} alt={`${t('Live video|Video en vivo')} · ${camera.name}`} className="absolute inset-0 size-full" onError={e => { if (!e.currentTarget.getAttribute('src')) return; clearTimeout(retry.current); retry.current = window.setTimeout(() => setN(Date.now()), 3000); }} />
      : <div className="absolute inset-0 grid place-items-center p-4 text-center text-white">{t(failed ? 'The Kitchen PPE backend is not answering.|El servidor de Kitchen PPE no responde.' : camera ? 'This camera is not connected.|Esta cámara no está conectada.' : 'Waiting for the cameras…|Esperando las cámaras…')}</div>}
    {up && overlay && <div className="pointer-events-none absolute inset-0">
      <svg className="absolute inset-0 size-full" viewBox={`0 0 ${w} ${h}`} aria-hidden="true">{live?.zones.map(z => <ZoneShape key={z.id} points={z.points} kind={z.kind} w={w} h={h} color={zoneColor(z.kind)} />)}</svg>
      {size?.width ? people.map((p, i) => {
        const d = ppe?.enabled ? ppe.live.people.find(x => x.track_id === p.track_id) : undefined, wash = washOf(ppe, p.track_id);
        const need = (d || p).requires, [x1, y1, x2, y2] = p.box;
        const alert = need.some(k => bad(d?.status[k])) || wash?.state === 'must_wash' || wash?.state === 'no_wash';
        const color = alert ? '#e5534b' : !need.length ? '#d3d3d3' : need.every(k => d?.status[k] === 'worn') ? '#7cc48f' : '#ddb77f';
        return <div key={p.track_id ?? `u${i}`} className="absolute border-2" style={{ borderColor: color, left: `${x1 / w * 100}%`, top: `${y1 / h * 100}%`, width: `${(x2 - x1) / w * 100}%`, height: `${(y2 - y1) / h * 100}%` }}><span className="absolute left-0 top-0 px-1.5 text-xs font-bold whitespace-nowrap text-ink" style={{ background: color }}>{label(p.track_id, wash)}</span></div>;
      }) : null}
    </div>}
    <div className="absolute right-3 top-3"><Tag tone={up ? 'green' : 'neutral'}>{t(up ? 'LIVE|EN VIVO' : 'OFFLINE|SIN CONEXIÓN')}</Tag></div>
    {camera && <div className="absolute bottom-3 left-3 rounded bg-ink px-2 py-1 text-xs font-bold text-white">{camera.name}</div>}
  </Frame>;
}

export function Monitor({ ctx, live, failed, overlay = true, large = false, action }: { ctx: Ctx; live?: Live; failed: boolean; overlay?: boolean; large?: boolean; action?: ReactNode }) {
  const { t } = ctx, people = live?.people?.people || [], ppe = live?.ppe || null;
  const rows = ppe?.enabled ? ppe.live.people.filter(d => people.some(p => p.track_id === d.track_id)) : [];
  const share = (item: string) => { const need = rows.filter(d => d.requires.includes(item)); return need.length ? `${need.filter(d => d.status[item] === 'worn').length}/${need.length}` : '—'; };
  const washed = people.filter(p => washOf(ppe, p.track_id)?.state === 'washed').length;
  const stats = [
    ['user', live?.people?.enabled && !failed ? String(people.length) : '—', 'People detected|Personas detectadas'],
    ['shield', share('hairnet'), 'Hairnet compliant|Redes conformes'], ['hand', share('gloves'), 'Glove compliant|Guantes conformes'],
    ['circle', washOn(ppe) && people.length ? `${washed}/${people.length}` : '—', 'Hands washed|Manos lavadas'],
  ];
  return <div className={card}>
    <SectionHead name={t(large ? 'Selected camera|Cámara seleccionada' : 'Live kitchen monitoring|Monitoreo en vivo')} desc={ctx.camera?.name} control={action} />
    <div className="px-5"><LiveFeed ctx={ctx} live={live} failed={failed} overlay={overlay} large={large} /></div>
    <div className="grid grid-cols-2 gap-y-3 px-5 py-4 sm:grid-cols-4">{stats.map(([icon, value, name]) => <div key={name} className="border-soft pr-2 sm:border-r sm:pl-3 sm:first:pl-0 sm:last:border-0"><div className="flex items-center gap-1.5"><Icon name={icon} size={16} className="text-slateblue" /><strong className="text-[17px]">{value}</strong></div><div className="mt-0.5 text-sm text-muted">{t(name)}</div></div>)}</div>
  </div>;
}

function ItemTag({ item, d, ppe, t }: { item: string; d?: Decision; ppe: PPEStatus | null; t: Ctx['t'] }) {
  const s = d?.status[item], name = t(ITEM[item] || item), k = d?.streak[item] || 0;
  if (!ppe?.enabled) return <Tag>{name}: {t('not checked|sin revisar')}</Tag>;
  if (!s) return <Tag>{name}: {t('checking…|revisando…')}</Tag>;
  if (s === 'worn') return <Tag tone="green">{name}: {t('on|puesto')}</Tag>;
  if (bad(s)) return <Tag tone="red">{t(NO_ITEM[item] || item)}{k > 0 && k < ppe.confirm_checks ? ` ${k}/${ppe.confirm_checks}` : ''}</Tag>;
  return <Tag tone="amber">{name}: {t("can't tell|sin certeza")}</Tag>;
}
function WashTag({ w, min, ctx: { t, lang } }: { w?: Wash; min: number; ctx: Ctx }) {
  const s = Math.floor(w?.seconds || 0);
  if (!w || w.state === 'not_washed') return <Tag>{t('Not washed|Sin lavar')}{w && w.prev_best_s > 0 ? ` · ${t('last try|último intento')} ${Math.floor(w.prev_best_s)} s` : ''}</Tag>;
  if (w.state === 'washed') return <Tag tone="green">{t('Washed|Lavado')}{w.washed_at ? ` ${clock(w.washed_at, lang)}` : ''}{w.washed_where_name ? ` · ${w.washed_where_name}` : ''}</Tag>;
  if (w.state === 'washing') return <Tag tone="blue">{t('Washing|Lavando')} {s}/{min} s</Tag>;
  if (w.state === 'must_wash') return <Tag tone="amber">{t('Must wash hands|Debe lavarse las manos')}{w.due_at ? ` · ${Math.max(0, Math.ceil(w.due_at - Date.now() / 1000))} s` : ''}</Tag>;
  if (w.state === 'no_wash') return <Tag tone="red">{t(NO_ITEM.hand_wash)}</Tag>;
  return <Tag tone="amber">{t('Too short|Muy corto')}: {s} s</Tag>;
}

function PeopleInView({ ctx, live }: { ctx: Ctx; live?: Live }) {
  const { t } = ctx, people = live?.people?.people || [], ppe = live?.ppe || null;
  return <div className={card}><SectionHead name={t('People in view|Personas a la vista')} desc={live?.people && !live.people.enabled ? `${t('Person tracking is off|El seguimiento está apagado')}: ${live.people.disabled_reason || ''}` : undefined} />
    {!people.length ? <p className="px-5 pb-5 text-muted">{t('Nobody in view.|No hay nadie a la vista.')}</p> : people.map((p, i) => {
      const d = ppe?.live.people.find(x => x.track_id === p.track_id), w = washOf(ppe, p.track_id), { requires, zones } = d || p;
      return <div className="flex flex-wrap items-center gap-2 border-t border-soft px-5 py-3" key={p.track_id ?? `u${i}`}><strong className="mr-1">{label(p.track_id, w)}</strong><span className="mr-auto text-muted">{zones.join(', ') || t('Not in any zone|Fuera de las zonas')}</span>
        {requires.map(k => <ItemTag key={k} item={k} d={d} ppe={ppe} t={t} />)}{washOn(ppe) && p.track_id !== null && <WashTag w={w} min={ppe!.wash.min_s} ctx={ctx} />}</div>;
    })}</div>;
}

const RECENT_S = 15 * 60;   // people seen longer ago are folded away
function PeopleToday({ ctx, ppe }: { ctx: Ctx; ppe: PPEStatus | null }) {
  const { t, lang } = ctx;
  if (!ppe || !washOn(ppe)) return <div className={card}><SectionHead name={t('Handwashing|Lavado de manos')} /><p className="px-5 pb-5 text-muted">{t('Off for this camera|Apagado para esta cámara')}{ppe?.wash.reason ? `: ${ppe.wash.reason}` : ''}</p></div>;
  const now = Date.now() / 1000, isRecent = (w: Wash) => w.in_view || now - w.last_seen <= RECENT_S;
  const recent = ppe.wash.people.filter(isRecent), older = ppe.wash.people.filter(w => !isRecent(w)).slice(0, 30);
  const row = (w: Wash) => {
    const story = [
      w.handoff === 'matched' && `${t('Came from|Vino de')} ${w.came_from_name || w.came_from}`,
      w.handoff === 'unsure' && t('Not sure who: came from another camera|Identidad dudosa: vino de otra cámara'),
      w.handed_out_at && !w.in_view && t('On the way to another camera|En camino a otra cámara'),
      w.returned_at && `${t('Back|Volvió')} ${clock(w.returned_at, lang)}`,
      w.exited_at ? `${t('Went out|Salió')} ${clock(w.exited_at, lang)}` : w.entered_at && `${t('Came in|Entró')} ${clock(w.entered_at, lang)}`,
      w.in_view ? t('In view|A la vista') : `${t('Last seen|Visto por última vez')} ${clock(w.last_seen, lang)}`,
    ].filter(Boolean).join(' · ');
    return <div key={w.track_id} className="flex flex-wrap items-center gap-2 border-t border-soft px-5 py-3"><div className="mr-auto"><strong>{label(w.track_id, w)}</strong><div className="text-muted">{story}</div></div>
      {ppe.enabled && Object.entries(w.ppe).map(([k, s]) => <Tag key={k} tone={s === 'worn' ? 'green' : bad(s) ? 'red' : 'neutral'}>{s === 'worn' ? t(ITEM[k] || k) : bad(s) ? t(NO_ITEM[k] || k) : `${t(ITEM[k] || k)} ?`}</Tag>)}
      <WashTag w={w} min={ppe.wash.min_s} ctx={ctx} />{w.violations.length > 0 && <Tag tone="red">{w.violations.length} {t('violations|infracciones')}</Tag>}</div>;
  };
  return <div className={card}><SectionHead name={t('People today|Personas de hoy')} desc={ppe.wash.basin ? `${t('Hand wash|Lavado')}: ${ppe.wash.min_s} s ${t('minimum|mínimo')}${ppe.wash.entry.enabled ? ` · ${t('within|antes de')} ${ppe.wash.entry.wash_within_s} s ${t('of coming in|de entrar')}` : ''}` : t('No basin on this camera; washes carry over from other cameras.|Sin lavamanos en esta cámara; el lavado viene de otras cámaras.')} />
    {recent.length ? recent.map(row) : <p className="px-5 pb-5 text-muted">{t('Nobody in the last 15 minutes.|Nadie en los últimos 15 minutos.')}</p>}
    {older.length > 0 && <details className="border-t border-soft"><summary className="px-5 py-3 font-bold">{older.length} {t('seen earlier|vistos antes')}</summary>{older.map(row)}</details>}</div>;
}

/** A message when someone comes in and must wash, or is recognised as already washed. */
function useEntryNotes(ctx: Ctx, ppe: PPEStatus | null | undefined) {
  const seen = useRef<{ cam: string; keys: Set<string> } | null>(null), cam = ctx.camera?.id || '';
  useEffect(() => {
    if (!ppe?.wash.entry.enabled) return;
    const first = seen.current?.cam !== cam;
    if (first) seen.current = { cam, keys: new Set() };
    for (const w of ppe.wash.people) {
      if (!w.entered_at || w.exited_at || !w.reid_done) continue;
      const key = `${w.track_id}:${w.entered_at}`;
      if (seen.current!.keys.has(key)) continue;
      seen.current!.keys.add(key);
      if (first) continue;   // already there when the page opened
      const name = label(w.track_id, w);
      if (w.state === 'must_wash') ctx.note(`${name}: ${ctx.t('came in, must wash hands within|entró, debe lavarse las manos en')} ${Math.round(ppe.wash.entry.wash_within_s)} s`);
      else if (w.state === 'washed') ctx.note(`${name}: ${ctx.t('came in, hands already washed|entró, manos ya lavadas')}`);
    }
  }, [ppe, cam]);
}

function CameraWall({ ctx }: { ctx: Ctx }) {
  const { t, cameras, camera } = ctx, [n, setN] = useState(() => Date.now());
  useEffect(() => { const id = setInterval(() => setN(Date.now()), 5000); return () => clearInterval(id); }, []);
  // Stills, not streams: a browser allows only 6 open connections per site and every stream holds one.
  return <div className={`${card} mb-4`}><SectionHead name={t('Kitchen camera wall|Mosaico de cámaras de cocina')} desc={t('Pictures refresh every 5 seconds. Choose a camera for live video.|Las imágenes se actualizan cada 5 segundos. Elija una cámara para ver video en vivo.')} />
    <div className="grid gap-3 px-5 pb-5 sm:grid-cols-2 xl:grid-cols-4">{cameras.map(c => <button key={c.id} aria-pressed={c.id === camera?.id} onClick={() => ctx.choose(c.id)} className={`min-w-0 overflow-hidden rounded-lg border text-left hover:bg-paper ${c.id === camera?.id ? 'border-[#425774] ring-1 ring-[#425774]' : 'border-soft'}`}>
      <div className="relative aspect-video bg-ink">{c.connected ? <img src={frameUrl(c.id, n)} alt="" className="absolute inset-0 size-full object-contain" /> : <span className="grid size-full place-items-center text-white"><Icon name="camera" /></span>}</div>
      <span className="flex items-center justify-between gap-2 p-3"><strong className="min-w-0 break-words">{c.name}</strong><Tag tone={c.connected ? 'green' : 'neutral'}>{t(c.connected ? 'Connected|Conectada' : 'Not connected|Sin conexión')}</Tag></span>
    </button>)}</div></div>;
}

export function PpeBanner({ ppe, t }: { ppe: PPEStatus | null | undefined; t: Ctx['t'] }) {
  if (!ppe || (ppe.enabled && !ppe.pose_note)) return null;
  return <div role="status" className="mb-4 rounded-lg bg-[#f7ecd8] px-4 py-3 text-[#745323]"><strong>{t(ppe.enabled ? 'Checks are running with reduced accuracy.|Los controles funcionan con menor precisión.' : 'Hairnet and glove checks are off.|Los controles de red y guantes están apagados.')}</strong> {ppe.enabled ? ppe.pose_note : ppe.disabled_reason}</div>;
}

export function LivePage({ ctx, overlay, evidence }: { ctx: Ctx; overlay: boolean; evidence: ReactNode }) {
  const { data, error } = useLive(ctx.camera?.id || '');
  useEntryNotes(ctx, data?.ppe);
  return <><PpeBanner ppe={data?.ppe} t={ctx.t} /><CameraWall ctx={ctx} />
    <div className="grid items-start gap-4 xl:grid-cols-[1.45fr_1fr]"><Monitor ctx={ctx} live={data} failed={!!error} overlay={overlay} large />
      <div className="space-y-4"><PeopleInView ctx={ctx} live={data} /><PeopleToday ctx={ctx} ppe={data?.ppe || null} /></div></div>
    <div className="mt-4">{evidence}</div></>;
}
export function DashboardMonitor({ ctx, action }: { ctx: Ctx; action: ReactNode }) {
  const { data, error } = useLive(ctx.camera?.id || '');
  return <div><PpeBanner ppe={data?.ppe} t={ctx.t} /><Monitor ctx={ctx} live={data} failed={!!error} action={action} /></div>;
}

// ------------------------------------------------------------------ violations
function Snapshot({ v, t }: { v: Violation; t: Ctx['t'] }) {
  const [failed, setFailed] = useState(false);
  return v.has_snapshot && !failed ? <img loading="lazy" src={snapshotUrl(v.id)} onError={() => setFailed(true)} alt={`${t('Evidence|Evidencia')} #${v.id}`} className="absolute inset-0 size-full object-contain" />
    : <span className="absolute inset-0 grid place-items-center p-2 text-center text-xs text-white">{t('No photo|Sin foto')}</span>;
}
function ViolationDialog({ ctx, v, close, changed }: { ctx: Ctx; v: Violation; close: () => void; changed: (v: Violation) => void }) {
  const { t, lang } = ctx, [busy, setBusy] = useState(false), [error, setError] = useState('');
  const set = async (status: ViolationStatus) => {
    setBusy(true); setError('');
    try { changed(await api.setViolation(v.id, status)); ctx.note(t('Violation updated.|Infracción actualizada.')); }
    catch (e) { setError(`${t('Could not update the violation.|No se pudo actualizar la infracción.')} ${errorText(e)}`); }
    finally { setBusy(false); }
  };
  return <Dialog title={violationName(v, t)} label={t('Close dialog|Cerrar diálogo')} close={close}>
    <div className="mb-3 flex flex-wrap items-center gap-2"><Tag tone={STATUS[v.status][1]}>{t(STATUS[v.status][0])}</Tag><strong>#{v.id}</strong><span className="text-muted">{new Date(v.created_at * 1000).toLocaleString(lang)} · {cameraName(ctx.cameras, v.camera_id)}{v.zone ? ` · ${v.zone}` : ''}{v.track_id !== null ? ` · ${t('Person|Persona')} #${v.track_id}` : ''}</span></div>
    <div className="relative aspect-video overflow-hidden rounded-lg bg-ink"><Snapshot v={v} t={t} /></div>
    {v.has_snapshot && <a className="mt-2 inline-flex min-h-11 items-center gap-2 font-bold underline" href={snapshotUrl(v.id)} target="_blank" rel="noopener">{t('Open full-size photo|Abrir foto completa')}<Icon name="external" size={15} /></a>}
    <div className="mt-2 flex flex-wrap items-center gap-2">{([['ack', 'Acknowledge|Reconocer'], ['closed', 'Close violation|Cerrar infracción'], ['false_alarm', 'Mark false alarm|Marcar falsa alarma']] as const).map(([s, l]) => <button key={s} className={s === 'ack' ? primary : softButton} disabled={busy || v.status === s} onClick={() => void set(s)}>{t(l)}</button>)}</div>
    {error && <p role="alert" className="mt-3 text-[#873c3c]">{error}</p>}
  </Dialog>;
}

export function Evidence({ ctx, action, changed }: { ctx: Ctx; action: ReactNode; changed: () => void }) {
  const { t, lang } = ctx, { data, error, reload } = usePoll('evidence', () => api.violations({ limit: 3 }), 5000);
  const [open, setOpen] = useState<Violation | null>(null);
  return <div className={card}><SectionHead name={t('Recent AI evidence|Evidencia reciente de IA')} desc={t('The latest violations from all cameras|Las últimas infracciones de todas las cámaras')} control={action} />
    {!data?.length ? <p className="px-5 pb-5 text-muted">{t(error ? 'Could not load violations.|No se pudieron cargar las infracciones.' : data ? 'No violations logged.|No hay infracciones registradas.' : 'Loading…|Cargando…')}</p> :
      <div className="grid gap-3 px-5 pb-5 sm:grid-cols-3">{data.map(v => <article key={v.id} className="min-w-0 overflow-hidden rounded-lg border border-ink/20 bg-soft"><div className="relative aspect-video overflow-hidden bg-ink"><Snapshot v={v} t={t} /></div><div className="flex flex-wrap items-center justify-between gap-2 p-3"><div><strong>{violationName(v, t)}</strong><div className="text-muted">{new Date(v.created_at * 1000).toLocaleString(lang, { dateStyle: 'short', timeStyle: 'short' })} · {cameraName(ctx.cameras, v.camera_id)}</div></div><button className={primary} aria-label={`${t('Review|Revisar')}: ${violationName(v, t)}`} onClick={() => setOpen(v)}>{t('Review|Revisar')}</button></div></article>)}</div>}
    {open && <ViolationDialog ctx={ctx} v={open} close={() => setOpen(null)} changed={v => { setOpen(v); reload(); changed(); }} />}</div>;
}

const LIMIT = 200;
export function ViolationsPage({ ctx, active, changed }: { ctx: Ctx; active: boolean; changed: () => void }) {
  const { t, lang } = ctx;
  const [status, setStatus] = useState(active ? 'active' : ''), [today, setToday] = useState(active), [query, setQuery] = useState('');
  const [open, setOpen] = useState<Violation | null>(null);
  const list = usePoll(`violations:${status}:${today}`, async () => {
    if (status !== 'active') return api.violations({ status, today, limit: LIMIT });
    const both = await Promise.all((['open', 'ack'] as const).map(s => api.violations({ status: s, today, limit: LIMIT })));
    return both.flat().sort((a, b) => b.created_at - a.created_at).slice(0, LIMIT);
  }, 5000);
  const summary = usePoll('summary', api.summary, 5000), s = summary.data;
  const needle = query.trim().toLowerCase();
  const rows = (list.data || []).filter(v => `#${v.id} #${v.track_id} ${violationName(v, t)} ${v.zone || ''} ${cameraName(ctx.cameras, v.camera_id)}`.toLowerCase().includes(needle));
  const stats: [string, number | undefined][] = [['Violations today|Infracciones de hoy', s?.total], ['Open|Abiertas', s?.by_status.open], ...(['hairnet', 'gloves', 'hand_wash'] as Item[]).map((i): [string, number | undefined] => [NO_ITEM[i], s?.by_item[i]])];
  return <>
    <div className="mb-4 grid grid-cols-2 gap-3 md:grid-cols-5">{stats.map(([name, n]) => <div key={name} className={`${card} p-4`}><div className="font-display text-2xl font-extrabold">{n ?? '—'}</div><div className="mt-1 text-muted">{t(name)}</div></div>)}</div>
    <div className={card}><SectionHead name={t('AI violation register|Registro de infracciones de IA')} desc={(list.data?.length || 0) >= LIMIT ? t(`Showing the latest ${LIMIT}.|Se muestran las últimas ${LIMIT}.`) : undefined} />
      <div className="flex flex-wrap gap-2 px-5 pb-4"><label className="relative min-w-48 flex-1"><Icon name="search" size={17} className="pointer-events-none absolute left-3 top-3.5 text-muted" /><input aria-label={t('Search records|Buscar registros')} className={`${input} pl-9`} value={query} onChange={e => setQuery(e.target.value)} placeholder={t('Search records…|Buscar registros…')} /></label>
        <select aria-label={t('Filter by date|Filtrar por fecha')} className={`${input} !w-auto`} value={today ? 'today' : ''} onChange={e => setToday(e.target.value === 'today')}><option value="">{t('All dates|Todas las fechas')}</option><option value="today">{t('Today|Hoy')}</option></select>
        <select aria-label={t('Filter by status|Filtrar por estado')} className={`${input} !w-auto`} value={status} onChange={e => setStatus(e.target.value)}><option value="">{t('All statuses|Todos los estados')}</option><option value="active">{t('Active|Activas')}</option>{Object.entries(STATUS).map(([k, [name]]) => <option key={k} value={k}>{t(name)}</option>)}</select></div>
      {list.error && <p role="alert" className="px-5 pb-4 text-[#873c3c]">{t('Could not refresh the violations.|No se pudieron actualizar las infracciones.')} {list.error}</p>}
      {rows.length > 0 && <div className="overflow-x-auto"><table className="w-full text-left"><thead className="bg-soft/65"><tr>{['Incident|Incidente', 'Camera / Zone|Cámara / Zona', 'Person|Persona', 'Date / Time|Fecha / Hora', 'Status|Estado', 'Evidence|Evidencia'].map(h => <th key={h} className="px-5 py-3">{t(h)}</th>)}</tr></thead><tbody>{rows.map(v => <tr key={v.id} className="border-t border-soft">
        <td className="px-5 py-3 font-bold">{violationName(v, t)}<div className="font-normal text-muted">#{v.id}</div></td><td className="px-5 py-3">{cameraName(ctx.cameras, v.camera_id)}<div className="text-muted">{v.zone || '—'}</div></td><td className="px-5 py-3">{v.track_id === null ? '—' : `#${v.track_id}`}</td><td className="px-5 py-3">{new Date(v.created_at * 1000).toLocaleString(lang)}</td><td className="px-5 py-3"><Tag tone={STATUS[v.status][1]}>{t(STATUS[v.status][0])}</Tag></td>
        <td className="px-5 py-2"><button className="w-28 overflow-hidden rounded-lg border border-soft font-bold hover:bg-paper" aria-label={`${t('Review|Revisar')}: ${violationName(v, t)} #${v.id}`} onClick={() => setOpen(v)}><span className="relative block aspect-video bg-ink"><Snapshot v={v} t={t} /></span><span className="grid min-h-11 place-items-center">{t('Review|Revisar')}</span></button></td></tr>)}</tbody></table></div>}
      {!rows.length && !list.error && <p className="p-5 text-muted">{t(!list.data ? 'Loading…|Cargando…' : list.data.length || status || today ? 'No violations match your filters.|Ninguna infracción coincide con los filtros.' : 'No violations logged.|No hay infracciones registradas.')}</p>}</div>
    {open && <ViolationDialog ctx={ctx} v={open} close={() => setOpen(null)} changed={v => { setOpen(v); list.reload(); summary.reload(); changed(); }} />}
  </>;
}

// ----------------------------------------------------------------------- zones
type Draft = { id: number | null; name: string; kind: ZoneKind; points: Point[]; requires: string[] };
const blank = (): Draft => ({ id: null, name: '', kind: 'ppe', points: [], requires: ['hairnet'] });

/** Give this a `key` of the camera id: a half-drawn zone belongs to one camera's picture. */
export function ZonesPage({ ctx }: { ctx: Ctx }) {
  const { t, camera } = ctx, cam = camera?.id || '';
  const { data: zones, error: loadError, reload } = usePoll<Zone[]>(`zones:${cam}`, () => cam ? api.zones(cam) : Promise.resolve([]), 5000);
  const [draft, setDraft] = useState(blank), [error, setError] = useState(''), [busy, setBusy] = useState(false), [remove, setRemove] = useState<Zone | null>(null);
  const [n, setN] = useState(() => Date.now()), [size, setSize] = useState({ w: 1280, h: 720 }), [noImage, setNoImage] = useState(false);
  const edit = (d: Partial<Draft>) => setDraft(old => ({ ...old, ...d }));
  const add = (p: Point) => setDraft(d => ({ ...d, points: [...(d.kind === 'entry' ? d.points.slice(0, 1) : d.points), p] }));
  const refresh = () => { setNoImage(false); setN(Date.now()); };
  const save = async (e: FormEvent) => {
    e.preventDefault();
    const line = draft.kind === 'entry';
    if (line ? draft.points.length !== 2 : draft.points.length < 3) { setError(t(line ? 'Click 2 points across the doorway first.|Primero marque 2 puntos a lo ancho de la puerta.' : 'Click at least 3 points on the picture first.|Primero marque al menos 3 puntos en la imagen.')); return; }
    const body = { name: draft.name.trim(), kind: draft.kind, points: draft.points, requires: draft.kind === 'ppe' ? draft.requires : [] };
    setBusy(true); setError('');
    try {
      if (draft.id === null) await api.addZone(cam, body); else await api.updateZone(draft.id, body);
      setDraft(blank()); reload(); ctx.note(t('Zone saved.|Zona guardada.'));
    } catch (err) { setError(`${t('Could not save the zone.|No se pudo guardar la zona.')} ${errorText(err)}`); }
    finally { setBusy(false); }
  };
  const del = async (z: Zone) => {
    setBusy(true); setError('');
    try { await api.deleteZone(z.id); if (draft.id === z.id) setDraft(blank()); reload(); ctx.note(t('Zone deleted.|Zona eliminada.')); }
    catch (err) { setError(`${t('Could not delete the zone.|No se pudo eliminar la zona.')} ${errorText(err)}`); }
    finally { setBusy(false); setRemove(null); }
  };
  const describe = (z: Zone) => t(KIND[z.kind]) + (z.kind === 'ppe' ? ` · ${z.requires.map(r => t(ITEM[r] || r)).join(' + ') || t('Nothing required|Nada requerido')}` : '');
  return <>
    <div className="grid items-start gap-4 xl:grid-cols-[1.5fr_1fr]"><div className={`${card} p-4`}>
      <Frame ratio={size.w / size.h} maxVh={70}>
        {cam && !noImage ? <img key={n} src={frameUrl(cam, n)} alt={camera!.name} className="absolute inset-0 size-full" onLoad={e => setSize({ w: e.currentTarget.naturalWidth, h: e.currentTarget.naturalHeight })} onError={() => setNoImage(true)} /> : <div className="absolute inset-0 grid place-items-center p-4 text-center text-white">{t('No picture from this camera yet. Try Refresh image.|Aún no hay imagen de esta cámara. Pruebe Actualizar imagen.')}</div>}
        <svg className="pointer-events-none absolute inset-0 size-full" viewBox={`0 0 ${size.w} ${size.h}`} aria-hidden="true">{zones?.filter(z => z.id !== draft.id).map(z => <ZoneShape key={z.id} points={z.points} kind={z.kind} w={size.w} h={size.h} color={zoneColor(z.kind)} />)}<ZoneShape points={draft.points} kind={draft.kind} w={size.w} h={size.h} color="#7cc48f" draft /></svg>
        {!noImage && <button type="button" className="absolute inset-0 cursor-crosshair" aria-label={t('Add a zone point; keyboard adds a centered point|Agregar punto; con teclado se agrega en el centro')} onClick={e => {
          const b = e.currentTarget.getBoundingClientRect(), k = draft.points.length;
          const clamp = (v: number) => Math.min(1, Math.max(0, v));
          add(e.detail ? [clamp((e.clientX - b.left) / b.width), clamp((e.clientY - b.top) / b.height)] : [.3 + (k % 6) * .1, k % 2 ? .4 : .6]);
        }} />}
      </Frame>
      <div className="mt-3 flex flex-wrap gap-2"><button type="button" className={softButton} disabled={!draft.points.length} onClick={() => edit({ points: draft.points.slice(0, -1) })}>{t('Undo point|Deshacer punto')}</button><button type="button" className={softButton} disabled={!draft.points.length} onClick={() => edit({ points: [] })}>{t('Clear points|Borrar puntos')}</button><button type="button" className={softButton} onClick={refresh}>{t('Refresh image|Actualizar imagen')}</button></div></div>
      <form className={`${card} space-y-3 p-5`} onSubmit={e => void save(e)}><h2 className="text-lg font-bold">{t(draft.id !== null ? 'Edit zone|Editar zona' : 'Draw zone|Dibujar zona')}</h2>
        <label className="block font-semibold">{t('Zone name|Nombre de zona')}<input className={`${input} mt-1`} value={draft.name} maxLength={120} onChange={e => edit({ name: e.target.value })} required /></label>
        <label className="block font-semibold">{t('Zone type|Tipo de zona')}<select className={`${input} mt-1`} value={draft.kind} onChange={e => { const kind = e.target.value as ZoneKind; edit({ kind, points: (kind === 'entry') === (draft.kind === 'entry') ? draft.points : [] }); }}>{Object.entries(KIND).map(([k, name]) => <option key={k} value={k}>{t(name)}</option>)}</select></label>
        <p className="text-muted">{t(KIND_HELP[draft.kind])}</p>
        {draft.kind === 'ppe' && <div className="flex flex-wrap gap-3">{([['hairnet', 'Hairnet required|Red requerida'], ['gloves', 'Gloves required|Guantes requeridos']] as const).map(([k, name]) => <label key={k} className="flex min-h-11 items-center gap-2"><input type="checkbox" checked={draft.requires.includes(k)} onChange={e => edit({ requires: e.target.checked ? [...draft.requires, k] : draft.requires.filter(r => r !== k) })} />{t(name)}</label>)}</div>}
        {draft.kind === 'entry' && <button type="button" className={softButton} disabled={draft.points.length !== 2} onClick={() => edit({ points: [...draft.points].reverse() })}>{t('Flip direction|Invertir dirección')}</button>}
        <p className="text-muted">{draft.points.length} {t('points · select the image to add points|puntos · seleccione la imagen para agregar puntos')}</p>
        {error && <p role="alert" className="text-[#873c3c]">{error}</p>}
        <div className="flex flex-wrap gap-2"><button className={primary} disabled={busy || !cam}>{t('Save zone|Guardar zona')}</button>{draft.id !== null && <button type="button" className={softButton} onClick={() => { setDraft(blank()); setError(''); }}>{t('Cancel|Cancelar')}</button>}</div></form></div>
    <div className={`${card} mt-4`}><SectionHead name={t('Saved camera zones|Zonas de cámara guardadas')} desc={t('Used by the AI checks on this camera.|Usadas por los controles de IA de esta cámara.')} />
      {!zones?.length && <p className="px-5 pb-5 text-muted">{loadError || t(zones ? 'No zones for this camera.|No hay zonas para esta cámara.' : 'Loading…|Cargando…')}</p>}
      {zones?.map(z => <div key={z.id} className="flex flex-wrap items-center gap-3 border-t border-soft px-5 py-2"><div className="mr-auto"><strong>{z.name}</strong><div className="text-muted">{describe(z)}</div></div><button className={softButton} onClick={() => { setError(''); setDraft({ id: z.id, name: z.name, kind: z.kind, points: z.points, requires: z.requires }); window.scrollTo(0, 0); }}>{t('Edit|Editar')}</button><button className={softButton} onClick={() => setRemove(z)}>{t('Delete|Eliminar')}</button></div>)}</div>
    {remove && <Dialog title={t('Delete this zone?|¿Eliminar esta zona?')} label={t('Close dialog|Cerrar diálogo')} close={() => setRemove(null)}><p className="mb-4">{t('The AI checks stop using this zone right away:|Los controles de IA dejarán de usar esta zona de inmediato:')} <strong>{remove.name}</strong></p><button className={primary} disabled={busy} onClick={() => void del(remove)}>{t('Delete zone|Eliminar zona')}</button></Dialog>}
  </>;
}

// ---------------------------------------------------------------------- system
export function SystemPage({ ctx }: { ctx: Ctx }) {
  const { t, camera } = ctx, cam = camera?.id || '';
  const { data, error } = usePoll(`system:${cam}`, async () => {
    if (!cam) return null;
    const [status, people, ppe, zones] = await Promise.all([api.status(cam), api.people(cam), api.ppe(cam), api.zones(cam)]);
    return { status, people, ppe, zones };
  }, 2000);
  if (error || !data) return <p role={error ? 'alert' : undefined} className={`${card} p-5`}>{error ? `${t('Could not read the system status.|No se pudo leer el estado del sistema.')} ${error}` : t('Loading…|Cargando…')}</p>;
  const { status: s, people, ppe, zones } = data, off = t('Not set up|Sin configurar'), up = Math.floor(s.stream_uptime_s || 0);
  const two = (v: number) => String(v).padStart(2, '0');
  const checks: [string, string, boolean, string][] = [
    ['camera', 'Camera connection|Conexión de cámara', s.connected, s.connected ? '' : s.last_error || ''],
    ['user', 'Person tracking|Seguimiento de personas', !!people?.enabled, people ? people.enabled ? `${people.infer_ms} ms · ${people.device === 'cpu' ? 'CPU' : 'GPU'}` : people.disabled_reason || '' : off],
    ['shield', 'PPE monitoring|Monitoreo de EPP', !!ppe?.enabled, ppe ? (ppe.enabled ? ppe.pose_note : ppe.disabled_reason) || '' : off],
    ['hand', 'Handwashing monitoring|Monitoreo de lavado', !!ppe?.wash.enabled, ppe ? ppe.wash.reason || '' : off],
  ];
  const reconnect = async () => {
    try { await api.reconnect(cam); ctx.note(t('Reconnecting the camera…|Reconectando la cámara…')); }
    catch (e) { ctx.note(errorText(e)); }
  };
  return <>
    <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">{checks.map(([icon, name, ok, detail]) => <div key={name} className={`${card} p-5`}><Icon name={icon} className="mb-2 text-slateblue" /><p className="mb-2 font-bold">{t(name)}</p><Tag tone={ok ? 'green' : 'amber'}>{t(ok ? 'On|Activo' : 'Off|Apagado')}</Tag>{detail && <p className="mt-2 break-words text-muted">{detail}</p>}</div>)}</div>
    <div className={`${card} mt-4`}><SectionHead name={t('Stream diagnostics|Diagnóstico de transmisión')} desc={camera?.name} control={<button className={softButton} onClick={() => void reconnect()}>{t('Reconnect camera|Reconectar cámara')}</button>} />
      <dl className="grid gap-4 border-t border-soft p-5 sm:grid-cols-3">{([
        ['Resolution|Resolución', s.resolution.replace('x', ' × ')], ['Frames per second|Cuadros por segundo', s.actual_fps.toFixed(1)], ['Frames received|Cuadros recibidos', s.frames_received.toLocaleString(ctx.lang)],
        ['Frames failed|Cuadros fallidos', s.frames_failed.toLocaleString(ctx.lang)], ['Reconnections|Reconexiones', s.reconnections], ['Stream uptime|Tiempo de actividad', `${two(Math.floor(up / 3600))}:${two(Math.floor(up % 3600 / 60))}:${two(up % 60)}`],
        ['Configured zones|Zonas configuradas', zones.length], ['Source|Origen', s.source], ['Last error|Último error', s.last_error || t('None|Ninguno')],
      ] as const).map(([k, v]) => <div key={k}><dt className="text-muted">{t(k)}</dt><dd className="mt-1 break-all font-bold">{v}</dd></div>)}</dl></div>
  </>;
}
