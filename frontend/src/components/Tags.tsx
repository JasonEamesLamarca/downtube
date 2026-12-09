import { useId, useState, type KeyboardEvent } from 'react';
import { useQuery } from '@tanstack/react-query';
import { X } from 'lucide-react';
import { endpoints } from '../api/endpoints';
import type { TagOut } from '../api/types';
import { ErrorNote } from './ui';

export function TagChips({ tags, onPick }: { tags: string[]; onPick?: (tag: string) => void }) {
  if (tags.length === 0) return null;
  return (
    <ul className="mt-1 flex flex-wrap gap-1" aria-label="Tags">
      {tags.map((t) => (
        <li key={t}>
          {onPick
            ? <button type="button" className="tag-chip hover:underline" onClick={() => onPick(t)} title={`Show only “${t}”`}>{t}</button>
            : <span className="tag-chip">{t}</span>}
        </li>
      ))}
    </ul>
  );
}

/** Filter select for tag lists (Library / Shared). Value '' = all. */
export function TagFilter({ id, value, onChange, tags }: { id: string; value: string; onChange: (v: string) => void; tags: TagOut[] | undefined }) {
  const known = tags ?? [];
  const missing = value && !known.some((t) => t.name.toLowerCase() === value.toLowerCase());
  return (
    <>
      <label className="sr-only" htmlFor={id}>Tag</label>
      <select id={id} className="input" value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">All tags</option>
        {missing && <option value={value}>{value}</option>}
        {known.map((t) => <option key={t.name} value={t.name}>{t.name} ({t.count})</option>)}
      </select>
    </>
  );
}

/** Edit a video's tags: every change is saved at once through ``onSave``. */
export function TagEditor({ tags, onSave, saving, error }: {
  tags: string[]; onSave: (tags: string[]) => void; saving: boolean; error: unknown;
}) {
  const [input, setInput] = useState('');
  const listId = useId();
  const inputId = useId();
  const all = useQuery({ queryKey: ['tags'], queryFn: endpoints.tags, staleTime: 30_000 });
  const has = (name: string) => tags.some((t) => t.toLowerCase() === name.toLowerCase());
  const add = () => {
    const names = input.split(',').map((n) => n.replace(/\s+/g, ' ').trim()).filter((n) => n && !has(n));
    setInput('');
    if (names.length) onSave([...tags, ...names]);
  };
  const onKey = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter' || e.key === ',') { e.preventDefault(); add(); }
  };
  return (
    <div>
      <label className="block text-sm text-slate-500" htmlFor={inputId}>Tags</label>
      <ul className="mb-1 flex flex-wrap gap-1" aria-label="Current tags">
        {tags.map((t) => (
          <li key={t} className="tag-chip flex items-center gap-1">
            {t}
            <button type="button" disabled={saving} aria-label={`Remove tag ${t}`} onClick={() => onSave(tags.filter((x) => x !== t))}><X size={12} /></button>
          </li>
        ))}
        {tags.length === 0 && <li className="text-xs text-slate-500">No tags yet.</li>}
      </ul>
      <div className="flex gap-1">
        <input id={inputId} className="input flex-1" list={listId} value={input} maxLength={50} disabled={saving}
          placeholder="Add a tag and press Enter" onChange={(e) => setInput(e.target.value)} onKeyDown={onKey} />
        <button type="button" className="btn" disabled={saving || !input.trim()} onClick={add}>Add</button>
      </div>
      <datalist id={listId}>
        {(all.data ?? []).filter((t) => !has(t.name)).map((t) => <option key={t.name} value={t.name} />)}
      </datalist>
      <p className="mt-1 text-xs text-slate-500">Tags are shared: everyone sees the same tags, and the Shared section can be filtered by them.</p>
      <ErrorNote error={error} />
    </div>
  );
}
