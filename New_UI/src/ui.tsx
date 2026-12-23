import { useEffect, useRef, type ReactNode } from 'react';
import { paths } from './kitchen';

export const card = 'rounded-xl border border-soft bg-white shadow-[0_1px_2px_#34374608]';
export const softButton = 'inline-flex min-h-11 items-center justify-center gap-2 rounded-lg border border-soft bg-white px-3.5 font-semibold hover:bg-paper disabled:opacity-65';
export const primary = 'inline-flex min-h-11 items-center justify-center gap-2 rounded-lg bg-slateblue px-4 font-bold text-[#131e30] shadow-sm hover:ring-1 hover:ring-ink';
export const input = 'min-h-11 w-full rounded-lg border border-soft bg-white px-3 py-2';
export function Icon({name,size=19,className=''}:{name:string;size?:number;className?:string}) {
  return <svg aria-hidden="true" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round" className={`shrink-0 ${className}`}><path d={paths[name]||paths.board}/></svg>;
}
export function Tag({children,tone='neutral'}:{children:ReactNode;tone?:string}) {
  const colors:Record<string,string>={neutral:'bg-paper text-ink',green:'bg-[#e0eee5] text-[#355d46]',amber:'bg-[#f7ecd8] text-[#745323]',red:'bg-[#f5dede] text-[#873c3c]',blue:'bg-[#edf1f6] text-[#425774]'};
  return <span className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-bold whitespace-nowrap ${colors[tone]||colors.neutral}`}><span className="size-1.5 rounded-full bg-current"/>{children}</span>;
}
export function Dialog({title,close,children,label}:{title:string;close:()=>void;children:ReactNode;label:string}) {
  const ref=useRef<HTMLDialogElement>(null);
  useEffect(()=>{const el=ref.current; el?.showModal(); return ()=>{el?.close();};},[]);
  return <dialog ref={ref} onCancel={e=>{e.preventDefault();close();}} aria-labelledby="dialog-title" className="m-auto max-h-[90dvh] w-[calc(100%-24px)] max-w-2xl overflow-auto rounded-2xl border border-soft bg-white p-0 text-ink shadow-2xl backdrop:bg-ink/45">
    <div className="sticky top-0 z-10 flex items-center justify-between gap-3 border-b border-soft bg-white px-5 py-3"><h2 id="dialog-title" className="font-display text-xl font-extrabold">{title}</h2><button type="button" className={softButton} onClick={close} aria-label={label}><Icon name="close"/></button></div>
    <div className="p-5">{children}</div>
  </dialog>;
}
