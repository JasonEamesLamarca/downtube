import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { ExternalLink, LayoutGrid, List } from 'lucide-react';
import { endpoints } from '../api/endpoints';
import type { SharedVideoOut } from '../api/types';
import { Drawer, ErrorNote, PageHeader, Pagination, Spinner, Thumb, useDebounced } from '../components/ui';
import { formatDate, formatDuration, heightLabel } from '../lib/format';

/** The Shared section: every shared video, for members and viewers. Read-only. */
export default function SharedPage() {
  const [search, setSearch] = useState('');
  const [channel, setChannel] = useState('');
  const [sort, setSort] = useState('published');
  const [order, setOrder] = useState('desc');
  const [view, setView] = useState<'grid' | 'list'>('grid');
  const [page, setPage] = useState(1);
  const [sel, setSel] = useState<SharedVideoOut | null>(null);
  const q = useDebounced(search);
  const list = useQuery({
    queryKey: ['shared', q, channel, sort, order, page],
    queryFn: () => endpoints.shared({ q, channel_id: channel, sort, order, page, page_size: 24 }),
    placeholderData: (p) => p,
  });
  const channels = useQuery({ queryKey: ['shared-channels'], queryFn: endpoints.sharedChannels, staleTime: 60_000 });

  return (
    <div>
      <PageHeader title="Shared">
        <div role="group" aria-label="View mode" className="flex gap-1">
          <button className="btn" aria-pressed={view === 'grid'} onClick={() => setView('grid')}><LayoutGrid size={16} aria-hidden /> Grid</button>
          <button className="btn" aria-pressed={view === 'list'} onClick={() => setView('list')}><List size={16} aria-hidden /> List</button>
        </div>
      </PageHeader>
      <div className="mb-3 flex flex-wrap gap-2">
        <label className="sr-only" htmlFor="sh-q">Search shared videos</label>
        <input id="sh-q" type="search" placeholder="Search title or channel" className="input min-w-[12rem] flex-1" value={search} onChange={(e) => { setSearch(e.target.value); setPage(1); }} />
        <label className="sr-only" htmlFor="sh-ch">Channel</label>
        <select id="sh-ch" className="input" value={channel} onChange={(e) => { setChannel(e.target.value); setPage(1); }}>
          <option value="">All channels</option>
          {(channels.data ?? []).map((c) => <option key={c.channel_id} value={c.channel_id}>{c.title} ({c.count})</option>)}
        </select>
        <label className="sr-only" htmlFor="sh-sort">Sort by</label>
        <select id="sh-sort" className="input" value={sort} onChange={(e) => setSort(e.target.value)}>
          <option value="published">Release date</option><option value="downloaded">Date added</option><option value="title">Title</option><option value="duration">Duration</option>
        </select>
        <label className="sr-only" htmlFor="sh-order">Order</label>
        <select id="sh-order" className="input" value={order} onChange={(e) => setOrder(e.target.value)}>
          <option value="desc">Descending</option><option value="asc">Ascending</option>
        </select>
      </div>
      {list.isLoading && <Spinner />}
      <ErrorNote error={list.error} />
      {list.data && (
        <>
          <ul className={view === 'grid' ? 'grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4' : 'space-y-2'}>
            {list.data.items.map((m) => (
              <li key={m.video_id} className={`card p-3 ${view === 'list' ? 'flex items-center gap-3' : ''}`}>
                <button className={view === 'grid' ? 'block w-full text-left' : 'shrink-0'} onClick={() => setSel(m)} aria-label={`Play ${m.title ?? m.video_id}`}>
                  <Thumb src={m.thumbnail_url} className={view === 'grid' ? 'aspect-video w-full' : 'h-16 w-28'} />
                </button>
                <div className={`min-w-0 text-sm ${view === 'grid' ? 'mt-2' : 'flex-1'}`}>
                  <p className="truncate font-medium">{m.title ?? m.video_id}</p>
                  <p className="truncate text-slate-500">{m.channel_title}</p>
                  <p className="text-xs text-slate-500">{heightLabel(Math.min(m.width, m.height))}{m.is_hdr ? ' HDR' : ''} · {formatDuration(m.duration_s)}</p>
                  <p className="text-xs text-slate-500">Released {formatDate(m.published_at)}</p>
                </div>
                <div className={`flex gap-1 ${view === 'grid' ? 'mt-2' : 'shrink-0'}`}>
                  <a className="btn px-2" href={m.url} target="_blank" rel="noreferrer" aria-label={`Open ${m.title ?? m.video_id} on YouTube`}><ExternalLink size={14} /></a>
                </div>
              </li>
            ))}
            {list.data.items.length === 0 && <li className="p-4 text-sm text-slate-500">Nothing has been shared yet.</li>}
          </ul>
          <Pagination page={page} pageSize={list.data.page_size} total={list.data.total} onPage={setPage} />
        </>
      )}
      {sel && (
        <Drawer title={sel.title ?? sel.video_id} onClose={() => setSel(null)}>
          <video key={sel.video_id} controls preload="metadata" className="w-full rounded-sm bg-black" src={`/api/shared/${sel.video_id}/stream`} />
          <p className="mt-2 text-xs text-slate-500">Some codecs (for example AV1, VP9 in MP4, or HEVC) or MKV files may not play in every browser.</p>
          <dl className="mt-3 grid grid-cols-2 gap-2 text-sm">
            <div><dt className="text-slate-500">Channel</dt><dd>{sel.channel_title ?? '—'}</dd></div>
            <div><dt className="text-slate-500">Released</dt><dd>{formatDate(sel.published_at)}</dd></div>
            <div><dt className="text-slate-500">Resolution</dt><dd>{sel.width}×{sel.height}{sel.fps ? ` @ ${sel.fps}fps` : ''}</dd></div>
            <div><dt className="text-slate-500">Duration</dt><dd>{formatDuration(sel.duration_s)}</dd></div>
          </dl>
          {sel.description && <p className="mt-3 whitespace-pre-line text-sm text-slate-600 dark:text-slate-300">{sel.description}</p>}
          <div className="mt-3"><a className="btn" href={sel.url} target="_blank" rel="noreferrer">Open on YouTube</a></div>
        </Drawer>
      )}
    </div>
  );
}
