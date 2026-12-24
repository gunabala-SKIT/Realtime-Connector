// "Menus & Checklists": the kitchen makes its own sidebar menus and decides what each checklist asks.
import { useState } from 'react';
import { api, type Menu, type MenuDraft, type MenuItemKind } from './api';
import { standard, templates } from './kitchen';
import { card, Dialog, Icon, input, primary, softButton, Tag } from './ui';

type T = (s: string) => string;
type Row = { key: number; label: string; kind: MenuItemKind; min: string; max: string };
type Draft = { name: string; description: string; icon: string; rows: Row[] };

const KINDS: [MenuItemKind, string][] = [
  ['check', 'Yes / No|Sí / No'], ['number', 'Number|Número'], ['text', 'Text|Texto'], ['date', 'Date|Fecha'],
  ['datetime-local', 'Date and time|Fecha y hora'],
];
const ICONS = ['board', 'flame', 'snow', 'spray', 'bug', 'trash', 'tools', 'box', 'thermo', 'hand', 'user', 'shield', 'calendar', 'heart'];
let nextKey = 1;
const row = (label = '', kind: MenuItemKind = 'check', min: number | null = null, max: number | null = null): Row =>
  ({ key: nextKey++, label, kind, min: min === null ? '' : String(min), max: max === null ? '' : String(max) });
const errorText = (e: unknown) => e instanceof Error ? e.message : String(e);
const count = (t: T, n: number) => `${n} ${t(n === 1 ? 'checklist item|punto de control' : 'checklist items|puntos de control')}`;

export function MenusPage({ t, menus, reload, note, open }: { t: T; menus: Menu[] | undefined; reload: () => void; note: (s: string) => void; open: (module: string) => void }) {
  const [editing, setEditing] = useState<{ menu: Menu | null; draft: Draft } | null>(null);
  const [removing, setRemoving] = useState<Menu | null>(null);
  const [busy, setBusy] = useState(false), [error, setError] = useState('');
  const active = (menus || []).filter(m => !m.archived), removed = (menus || []).filter(m => m.archived);
  const edit = (menu: Menu) => setEditing({ menu, draft: { name: menu.name, description: menu.description, icon: menu.icon, rows: menu.items.map(i => row(i.label, i.kind, i.min, i.max)) } });
  const fresh = () => setEditing({ menu: null, draft: { name: '', description: '', icon: 'board', rows: [row()] } });
  const archive = async (menu: Menu, archived: boolean) => {
    setBusy(true); setError('');
    try {
      await api.updateMenu(menu, { ...menu, archived });
      reload(); setRemoving(null);
      note(archived ? 'Menu removed. Its records are kept.|Menú eliminado. Sus registros se conservan.' : 'Menu restored.|Menú restaurado.');
    } catch (e) { setError(`${t('Could not save.|No se pudo guardar.')} ${errorText(e)}`); }
    finally { setBusy(false); }
  };
  const head = (name: string, desc: string) => <div className="px-5 py-4"><h2 className="font-display text-lg font-extrabold tracking-tight">{t(name)}</h2><p className="mt-0.5 text-muted">{t(desc)}</p></div>;
  const line = (icon: string, name: string, desc: string) => <><span className="grid size-10 shrink-0 place-items-center rounded-lg bg-[#edf1f6] text-[#425774]"><Icon name={icon} /></span><div className="mr-auto min-w-0 flex-1 basis-48"><strong className="block break-words">{name}</strong><p className="break-words text-muted">{desc}</p></div></>;
  return <div className="space-y-4">
    {error && !removing && <p role="alert" className="rounded-lg bg-[#f5dede] px-4 py-3 text-[#873c3c]">{error}</p>}
    <div className={card}>
      <div className="flex flex-wrap items-center justify-between gap-2 pr-5">{head('Your menus|Sus menús', 'Shown in the sidebar under “Your checklists”.|Aparecen en la barra lateral, en «Sus listas».')}<button className={`${primary} ml-5 mb-4 sm:mb-0`} disabled={!menus} onClick={fresh}><Icon name="plus" size={18} />{t('Add menu|Añadir menú')}</button></div>
      {!menus ? <p className="border-t border-soft p-5 text-muted">{t('Loading…|Cargando…')}</p>
        : !active.length ? <div className="border-t border-soft px-5 py-8 text-center"><p className="font-bold">{t('You have not added any menus yet|Aún no ha añadido menús')}</p><p className="mt-1 text-muted">{t('Add only the checks your team really does, or start from a ready-made checklist below.|Añada solo los controles que su equipo realmente hace, o parta de una lista preparada más abajo.')}</p></div>
        : active.map(m => <div key={m.id} className="flex flex-wrap items-center gap-3 border-t border-soft px-5 py-3">{line(m.icon, m.name, [count(t, m.items.length), m.description].filter(Boolean).join(' · '))}
          <div className="flex flex-wrap gap-2"><button className={softButton} onClick={() => open(m.module)}>{t('Open|Abrir')}</button><button className={softButton} onClick={() => edit(m)}>{t('Edit checklist|Editar lista')}</button><button className={softButton} aria-label={`${t('Remove|Eliminar')} ${m.name}`} title={t('Remove|Eliminar')} onClick={() => { setError(''); setRemoving(m); }}><Icon name="trash" size={17} /></button></div></div>)}
    </div>
    <div className={card}>
      {head('Ready-made checklists|Listas preparadas', 'Pick one, keep only the items you need, then save it as your menu.|Elija una, deje solo los puntos que necesite y guárdela como su menú.')}
      <div className="grid gap-2 px-5 pb-5 sm:grid-cols-2 xl:grid-cols-3">{templates.map(x => <button key={x.name} disabled={!menus} className={`${softButton} !justify-start py-2 text-left`} onClick={() => setEditing({ menu: null, draft: { name: t(x.name), description: t(x.desc), icon: x.icon, rows: x.items.map(([l, k]) => row(t(l), k)) } })}><Icon name={x.icon} size={18} className="text-slateblue" /><span className="min-w-0 flex-1 leading-tight">{t(x.name)}<span className="mt-0.5 block font-normal text-muted">{count(t, x.items.length)}</span></span><Icon name="plus" size={16} /></button>)}</div>
    </div>
    <div className={card}>
      {head('Standard menus|Menús estándar', 'Always in the sidebar.|Siempre en la barra lateral.')}
      {standard.map(m => <div key={m.id} className="flex flex-wrap items-center gap-3 border-t border-soft px-5 py-3">{line(m.icon, t(m.title), t(m.desc))}<Tag tone="blue">{t('Standard|Estándar')}</Tag></div>)}
    </div>
    {removed.length > 0 && <div className={card}>
      {head('Removed menus|Menús eliminados', 'Hidden from the sidebar. Their past records are kept.|Ocultos en la barra lateral. Sus registros anteriores se conservan.')}
      {removed.map(m => <div key={m.id} className="flex flex-wrap items-center gap-3 border-t border-soft px-5 py-3">{line(m.icon, m.name, count(t, m.items.length))}<button className={softButton} disabled={busy} onClick={() => void archive(m, false)}>{t('Restore|Restaurar')}</button></div>)}
    </div>}
    {editing && <MenuEditor t={t} menu={editing.menu} start={editing.draft} taken={[...standard.map(m => t(m.title)), ...active.filter(m => m.id !== editing.menu?.id).map(m => m.name)]} close={() => setEditing(null)}
      saved={() => { reload(); setEditing(null); note(editing.menu ? 'Menu saved.|Menú guardado.' : 'Menu added to the sidebar.|Menú añadido a la barra lateral.'); }} />}
    {removing && <Dialog title={t('Remove this menu?|¿Eliminar este menú?')} label={t('Close dialog|Cerrar diálogo')} close={() => setRemoving(null)}>
      <p><strong className="break-words">{removing.name}</strong> {t('will disappear from the sidebar. Its past records are kept, and you can restore the menu later.|desaparecerá de la barra lateral. Sus registros se conservan y podrá restaurar el menú más adelante.')}</p>
      {error && <p role="alert" className="mt-3 text-[#873c3c]">{error}</p>}
      <div className="mt-5 flex flex-wrap justify-end gap-2"><button className={softButton} onClick={() => setRemoving(null)}>{t('Cancel|Cancelar')}</button><button className={primary} disabled={busy} onClick={() => void archive(removing, true)}>{t('Remove menu|Eliminar menú')}</button></div>
    </Dialog>}
  </div>;
}

function MenuEditor({ t, menu, start, taken, close, saved }: { t: T; menu: Menu | null; start: Draft; taken: string[]; close: () => void; saved: () => void }) {
  const [draft, setDraft] = useState(start), [error, setError] = useState(''), [busy, setBusy] = useState(false), [leaving, setLeaving] = useState(false);
  const setRows = (rows: Row[]) => setDraft(d => ({ ...d, rows }));
  const change = (key: number, part: Partial<Row>) => setRows(draft.rows.map(r => r.key === key ? { ...r, ...part } : r));
  const move = (i: number, by: number) => { const rows = [...draft.rows]; [rows[i], rows[i + by]] = [rows[i + by], rows[i]]; setRows(rows); };
  const add = () => { const r = row(); setRows([...draft.rows, r]); requestAnimationFrame(() => document.getElementById(`item-${r.key}`)?.focus()); };
  const leave = () => draft === start ? close() : setLeaving(true);
  const save = async () => {
    const rows = draft.rows.filter(r => r.label.trim()), name = draft.name.trim();
    const labels = rows.map(r => r.label.trim().toLowerCase());
    const twice = rows.find((_, i) => labels.indexOf(labels[i]) !== i);
    const crossed = rows.find(r => r.kind === 'number' && r.min !== '' && r.max !== '' && Number(r.min) > Number(r.max));
    if (!name) return setError(t('Give the menu a name.|Ponga un nombre al menú.'));
    if (taken.some(x => x.toLowerCase() === name.toLowerCase())) return setError(t('There is already a menu with this name.|Ya existe un menú con este nombre.'));
    if (!rows.length) return setError(t('Add at least one checklist item.|Añada al menos un punto de control.'));
    if (twice) return setError(`${t('This item is in the checklist twice:|Este punto está repetido:')} ${twice.label.trim()}`);
    if (crossed) return setError(`${t('The lowest value is above the highest:|El valor mínimo supera al máximo:')} ${crossed.label.trim()}`);
    const limit = (r: Row, v: string) => r.kind === 'number' && v !== '' ? Number(v) : null;
    const body: MenuDraft = { name, description: draft.description.trim(), icon: draft.icon, items: rows.map(r => ({ label: r.label.trim(), kind: r.kind, min: limit(r, r.min), max: limit(r, r.max) })) };
    setBusy(true); setError('');
    try { await (menu ? api.updateMenu(menu, { ...body, archived: false }) : api.addMenu(body)); saved(); }
    catch (e) { setError(`${t('Could not save.|No se pudo guardar.')} ${errorText(e)}`); setBusy(false); }
  };
  const small = 'grid size-11 shrink-0 place-items-center rounded-lg border border-soft bg-white hover:bg-paper disabled:opacity-35';
  return <Dialog title={t(menu ? 'Edit menu|Editar menú' : 'Add menu|Añadir menú')} label={t('Close dialog|Cerrar diálogo')} close={leave}>
    <form noValidate className="space-y-5" onSubmit={e => { e.preventDefault(); void save(); }}>
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="block font-bold">{t('Menu name|Nombre del menú')}<input className={`${input} mt-1 font-normal`} maxLength={60} value={draft.name} onChange={e => setDraft({ ...draft, name: e.target.value })} placeholder={t('For example: Opening checks|Por ejemplo: Controles de apertura')} /></label>
        <label className="block font-bold">{t('Short description (optional)|Descripción breve (opcional)')}<input className={`${input} mt-1 font-normal`} maxLength={200} value={draft.description} onChange={e => setDraft({ ...draft, description: e.target.value })} /></label>
      </div>
      <fieldset><legend className="mb-1 font-bold">{t('Icon|Icono')}</legend><div className="flex flex-wrap gap-1.5">{ICONS.map((name, i) => <button type="button" key={name} aria-label={`${t('Icon|Icono')} ${i + 1}`} aria-pressed={draft.icon === name} onClick={() => setDraft({ ...draft, icon: name })} className={`grid size-11 place-items-center rounded-lg border ${draft.icon === name ? 'border-slateblue bg-lavender' : 'border-soft bg-white hover:bg-paper'}`}><Icon name={name} /></button>)}</div></fieldset>
      <fieldset>
        <legend className="font-bold">{t('Checklist|Lista de control')} <span className="font-normal text-muted">({draft.rows.length})</span></legend>
        <p className="mb-2 text-muted">{t('Write each Yes / No item so that “Yes” means everything is fine. A “No”, or a number outside its limits, cannot be saved as compliant.|Escriba cada punto de Sí / No de modo que «Sí» signifique que todo está bien. Un «No» o un número fuera de sus límites no se puede guardar como conforme.')}</p>
        <ol className="space-y-2">{draft.rows.map((r, i) => <li key={r.key} className="rounded-lg border border-soft bg-paper p-2">
          <div className="flex flex-wrap items-center gap-2">
            <span className="w-5 text-center font-bold text-muted">{i + 1}</span>
            <input id={`item-${r.key}`} aria-label={`${t('Item|Punto')} ${i + 1}`} className={`${input} !w-auto min-w-0 flex-1 basis-52`} maxLength={120} value={r.label} placeholder={t('What should be checked?|¿Qué se debe comprobar?')} onChange={e => change(r.key, { label: e.target.value })} onKeyDown={e => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) { e.preventDefault(); if (r.label.trim() && draft.rows.length < 40) add(); } }} />
            <select aria-label={`${t('Answer type|Tipo de respuesta')} ${i + 1}`} className={`${input} !w-auto`} value={r.kind} onChange={e => change(r.key, { kind: e.target.value as MenuItemKind })}>{KINDS.map(([k, l]) => <option key={k} value={k}>{t(l)}</option>)}</select>
            <div className="flex gap-1.5">
              <button type="button" className={small} disabled={i === 0} aria-label={`${t('Move up|Subir')} ${i + 1}`} onClick={() => move(i, -1)}><Icon name="down" size={16} className="rotate-180" /></button>
              <button type="button" className={small} disabled={i === draft.rows.length - 1} aria-label={`${t('Move down|Bajar')} ${i + 1}`} onClick={() => move(i, 1)}><Icon name="down" size={16} /></button>
              <button type="button" className={small} aria-label={`${t('Remove item|Quitar punto')} ${i + 1}`} onClick={() => setRows(draft.rows.filter(x => x.key !== r.key))}><Icon name="trash" size={16} /></button>
            </div>
          </div>
          {r.kind === 'number' && <div className="mt-2 grid grid-cols-2 gap-2 pl-7">{(['min', 'max'] as const).map(k => <label key={k} className="block text-muted">{t(k === 'min' ? 'Lowest allowed (optional)|Mínimo permitido (opcional)' : 'Highest allowed (optional)|Máximo permitido (opcional)')}<input type="number" step="any" className={`${input} mt-1 text-ink`} value={r[k]} onChange={e => change(r.key, { [k]: e.target.value })} /></label>)}</div>}
        </li>)}</ol>
        <button type="button" className={`${softButton} mt-2 w-full border-dashed`} disabled={draft.rows.length >= 40} onClick={add}><Icon name="plus" size={17} />{t('Add checklist item|Añadir punto de control')}</button>
      </fieldset>
      {menu && <p className="text-muted">{t('Changes apply to new inspections. Answers already recorded are kept.|Los cambios se aplican a las inspecciones nuevas. Las respuestas ya registradas se conservan.')}</p>}
      {error && <p role="alert" className="font-bold text-[#873c3c]">{error}</p>}
      {leaving ? <div role="alert" className="flex flex-wrap items-center justify-end gap-2 rounded-lg bg-[#f7ecd8] p-3"><strong className="mr-auto">{t('Close without saving your changes?|¿Cerrar sin guardar los cambios?')}</strong><button type="button" className={softButton} onClick={close}>{t('Discard|Descartar')}</button><button type="button" className={primary} onClick={() => setLeaving(false)}>{t('Keep editing|Seguir editando')}</button></div>
        : <div className="flex flex-wrap justify-end gap-2"><button type="button" className={softButton} onClick={leave}>{t('Cancel|Cancelar')}</button><button className={primary} disabled={busy}>{t('Save menu|Guardar menú')}</button></div>}
    </form>
  </Dialog>;
}
