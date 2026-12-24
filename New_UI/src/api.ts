// Everything the AI monitoring screens read from or write to the Kitchen PPE backend.
// Requests go to this page's own address; vite.config.ts forwards /api and /live to the backend.
import { useCallback, useEffect, useRef, useState } from 'react';

export type Point = [number, number];                     // fractions of the picture, 0-1
export type Item = 'hairnet' | 'gloves' | 'hand_wash';
export type ZoneKind = 'ppe' | 'sink' | 'entry' | 'way_out' | 'way_in';
export type ViolationStatus = 'open' | 'ack' | 'closed' | 'false_alarm';
export type Worn = 'worn' | 'missing' | 'not_seen' | 'unknown';
export type Camera = { id: string; name: string; connected: boolean; tracking: boolean; ppe: boolean };
export type Zone = { id: number; camera_id: string; name: string; points: Point[]; requires: string[]; kind: ZoneKind };
export type Violation = {
  id: number; camera_id: string; track_id: number | null; zone: string | null; items: Item[];
  status: ViolationStatus; has_snapshot: boolean; created_at: number;
};
export type Summary = { total: number; by_status: Record<ViolationStatus, number>; by_item: Record<Item, number> };
export type CameraStatus = {
  connected: boolean; resolution: string; actual_fps: number; frames_received: number; frames_failed: number;
  reconnections: number; stream_uptime_s: number; last_error: string | null; source: string;
};
export type Box = [number, number, number, number];       // x1, y1, x2, y2 in frame pixels
export type People = {
  enabled: boolean; disabled_reason: string | null; device: string; infer_ms: number;
  frame: { width: number; height: number };
  people: { track_id: number | null; box: Box; zones: string[]; requires: string[] }[];
};
export type Decision = {
  track_id: number; zones: string[]; requires: string[];
  status: Record<string, Worn>; streak: Record<string, number>;
};
export type Wash = {
  track_id: number; person: string | null; in_view: boolean; seconds: number; prev_best_s: number;
  state: 'washed' | 'washing' | 'too_short' | 'not_washed' | 'must_wash' | 'no_wash';
  washed_at: number | null; washed_where_name: string | null; last_seen: number; due_at: number | null;
  entered_at: number | null; exited_at: number | null; returned_at: number | null; reid_done: boolean;
  ppe: Record<string, Worn>; violations: unknown[];
  handoff: string | null; came_from: string | null; came_from_name: string | null; handed_out_at: number | null;
};
export type PPEStatus = {
  enabled: boolean; disabled_reason: string | null; pose_note: string | null; confirm_checks: number;
  live: { people: Decision[] };
  wash: {
    enabled: boolean; reason: string | null; follow: boolean; basin: boolean; min_s: number; people: Wash[];
    entry: { enabled: boolean; wash_within_s: number };
  };
};

export type RecordStatus = 'pending' | 'compliant' | 'attention' | 'verified';
export type HealthRecord = {
  id: number; module: string; name: string; status: RecordStatus; values: Record<string, string>;
  follow_up: unknown; file_name: string | null; created_at: number; updated_at: number;
};
export type RecordDraft = Pick<HealthRecord, 'name' | 'status' | 'values' | 'follow_up'>;
export type RecordSummary = Record<string, Record<RecordStatus, number>>;
export type MenuItemKind = 'check' | 'number' | 'text' | 'date' | 'datetime-local';
export type MenuItem = { label: string; kind: MenuItemKind; min: number | null; max: number | null };
export type MenuDraft = { name: string; description: string; icon: string; items: MenuItem[] };
export type Menu = MenuDraft & { id: number; module: string; archived: boolean; updated_at: number };
export type Settings = { wash_min_s: number; wash_valid_s: number; confirm_checks: number; hairnet_absence_counts: boolean };

export class ApiError extends Error {
  constructor(message: string, readonly status: number) { super(message); }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, { cache: 'no-store', ...init });
  if (!res.ok) {
    const body = await res.json().catch(() => null) as { detail?: unknown } | null;
    throw new ApiError(typeof body?.detail === 'string' ? body.detail : `HTTP ${res.status}`, res.status);
  }
  return res.json() as Promise<T>;
}
const send = <T,>(method: string, path: string, body?: unknown) => request<T>(path, {
  method, headers: { 'Content-Type': 'application/json' }, body: body === undefined ? undefined : JSON.stringify(body),
});
// A camera without person tracking or PPE checks answers 404 on those routes: that is "none", not an error.
const optional = <T,>(p: Promise<T>) => p.catch(e => { if (e instanceof ApiError && e.status === 404) return null; throw e; });
const q = encodeURIComponent;

export type ZoneDraft = Pick<Zone, 'name' | 'points' | 'requires' | 'kind'>;
export const api = {
  cameras: () => request<Camera[]>('/api/cameras'),
  status: (cam: string) => request<CameraStatus>(`/api/status?camera=${q(cam)}`),
  reconnect: (cam: string) => send<unknown>('POST', `/api/reconnect?camera=${q(cam)}`),
  people: (cam: string) => optional(request<People>(`/api/people?camera=${q(cam)}`)),
  ppe: (cam: string) => optional(request<PPEStatus>(`/api/ppe/status?camera=${q(cam)}`)),
  zones: (cam?: string) => request<Zone[]>(`/api/zones${cam ? `?camera_id=${q(cam)}` : ''}`),
  addZone: (cam: string, z: ZoneDraft) => send<Zone>('POST', '/api/zones', { camera_id: cam, ...z }),
  updateZone: (id: number, z: ZoneDraft) => send<Zone>('PATCH', `/api/zones/${id}`, z),
  deleteZone: (id: number) => send<unknown>('DELETE', `/api/zones/${id}`),
  summary: () => request<Summary>('/api/violations/summary'),
  violations: (o: { status?: string; today?: boolean; limit?: number }) => {
    const p = new URLSearchParams({ limit: String(o.limit ?? 200) });
    if (o.status) p.set('status', o.status);
    if (o.today) p.set('window', 'today');
    return request<{ violations: Violation[] }>(`/api/violations?${p}`).then(r => r.violations);
  },
  setViolation: (id: number, status: ViolationStatus) => send<Violation>('POST', `/api/violations/${id}`, { status }),
  records: () => request<HealthRecord[]>('/api/records'),
  recordSummary: () => request<RecordSummary>('/api/records/summary'),
  addRecord: (module: string, r: RecordDraft) => send<HealthRecord>('POST', '/api/records', { module, ...r }),
  updateRecord: (id: number, updated_at: number, r: RecordDraft) => send<HealthRecord>('PATCH', `/api/records/${id}`, { updated_at, ...r }),
  attachFile: (id: number, file: File) => request<HealthRecord>(`/api/records/${id}/file?name=${q(file.name)}`, { method: 'PUT', body: file }),
  menus: () => request<Menu[]>('/api/menus'),
  addMenu: (m: MenuDraft) => send<Menu>('POST', '/api/menus', m),
  updateMenu: (now: Menu, m: MenuDraft & { archived: boolean }) => send<Menu>('PATCH', `/api/menus/${now.id}`, {
    name: m.name, description: m.description, icon: m.icon, items: m.items, archived: m.archived, updated_at: now.updated_at,
  }),
  settings: () => request<Settings>('/api/settings'),
  saveSettings: (s: Settings) => send<Settings>('PATCH', '/api/settings', s),
};
export const recordFileUrl = (id: number, version: number) => `/api/records/${id}/file?v=${version}`;
export const streamUrl = (cam: string, n: number) => `/live.mjpg?camera=${q(cam)}&n=${n}`;
export const frameUrl = (cam: string, n: number) => `/live/frame.jpg?camera=${q(cam)}&n=${n}`;
export const snapshotUrl = (id: number) => `/api/violations/${id}/snapshot`;

/** Calls `load` now and again `every` ms after each answer. `data` keeps the last good answer while `error`
 *  is set, and is dropped when `key` changes, so one camera's people never show under another's name. */
export function usePoll<T>(key: string, load: () => Promise<T>, every: number) {
  const [state, setState] = useState<{ key: string; data?: T; error?: string }>({ key });
  const [tick, setTick] = useState(0);
  const latest = useRef(load);
  latest.current = load;
  useEffect(() => {
    let live = true, timer = 0;
    const run = async () => {
      try {
        const data = await latest.current();
        if (live) setState({ key, data });
      } catch (e) {
        const error = e instanceof Error ? e.message : String(e);
        if (live) setState(s => ({ key, data: s.key === key ? s.data : undefined, error }));
      }
      if (live) timer = window.setTimeout(run, every);
    };
    void run();
    return () => { live = false; clearTimeout(timer); };
  }, [key, every, tick]);
  const reload = useCallback(() => setTick(n => n + 1), []);
  return { data: state.key === key ? state.data : undefined, error: state.key === key ? state.error : undefined, reload };
}
