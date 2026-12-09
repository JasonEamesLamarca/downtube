import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ExternalLink, LayoutGrid, List, Share2, Trash2 } from 'lucide-react';
import { endpoints } from '../api/endpoints';
import type { DeleteVideoResult, PurgeVideoResult, SharedVideoOut } from '../api/types';
import { useMe } from '../auth';
import { TagChips, TagEditor, TagFilter } from '../components/Tags';
import { Drawer, ErrorNote, Modal, PageHeader, Pagination, Spinner, Thumb, useDebounced } from '../components/ui';
import { formatDate, formatDuration, heightLabel } from '../lib/format';

/** Administrators: delete a shared video (keep a record so no sync fetches it again, or permanently). */
function SharedDeleteDialog({ item, onClose, onDone }: {
  item: SharedVideoOut; onClose: () => void; onDone: (r: DeleteVideoResult | PurgeVideoResult) => void;
}) {
  const [permanent, setPermanent] = useState(false);
  const del = useMutation<DeleteVideoResult | PurgeVideoResult>({
    mutationFn: () => permanent ? endpoints.purgeVideo(item.video_id, { remove_like: false }) : endpoints.adminDeleteShared(item.video_id),
    onSuccess: onDone,
  });
  return (
    <Modal title="Delete this shared video?" onClose={onClose}
      footer={<>
        <button className="btn" onClick={onClose}>Cancel</button>
        <button className="btn btn-danger" disabled={del.isPending} onClick={() => del.mutate()}>{permanent ? 'Delete permanently' : 'Delete video'}</button>
      </>}>
      <p><strong>{item.title ?? item.video_id}</strong> will be deleted from disk, together with its thumbnail and description file. This cannot be undone. It is removed for every user who archived it.</p>
      <fieldset className="space-y-2">
        <legend className="sr-only">How to delete</legend>
        <label className="flex items-start gap-2">
          <input type="radio" name="sh-del-mode" className="mt-1" checked={!permanent} onChange={() => setPermanent(false)} />
          <span>Delete and keep a record: DownTube will not download it again for anyone, even if it is liked or its channel is archived. A user can still request it again from the Downloads page.</span>
        </label>
        <label className="flex items-start gap-2">
          <input type="radio" name="sh-del-mode" className="mt-1" checked={permanent} onChange={() => setPermanent(true)} />
          <span>Delete permanently: also remove every record of it from the database (downloads, history, sharing, tags). DownTube forgets it, so it is downloaded again if it is still liked or its channel is archived.</span>
        </label>
      </fieldset>
      <p className="text-xs text-slate-500">Likes on YouTube are not changed.</p>
      <ErrorNote error={del.error} />
    </Modal>
  );
}

/** The Shared section: every shared video, for members and viewers. Administrators can also
 *  stop sharing, tag and delete videos here. */
export default function SharedPage() {
  const [search, setSearch] = useState('');
  const [channel, setChannel] = useState('');
  const [tag, setTag] = useState('');
  const [sort, setSort] = useState('published');
  const [order, setOrder] = useState('desc');
  const [view, setView] = useState<'grid' | 'list'>('grid');
  const [page, setPage] = useState(1);
  const [selected, setSel] = useState<SharedVideoOut | null>(null);
  const [toDelete, setToDelete] = useState<SharedVideoOut | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const me = useMe();
  const isAdmin = me.role === 'admin';
  const qc = useQueryClient();
  const q = useDebounced(search);
  const list = useQuery({
    queryKey: ['shared', q, channel, tag, sort, order, page],
    queryFn: () => endpoints.shared({ q, channel_id: channel, tag: tag || undefined, sort, order, page, page_size: 24 }),
    placeholderData: (p) => p,
  });
  const channels = useQuery({ queryKey: ['shared-channels'], queryFn: endpoints.sharedChannels, staleTime: 60_000 });
  const tags = useQuery({ queryKey: ['shared-tags'], queryFn: endpoints.sharedTags, staleTime: 30_000 });
  const pickTag = (t: string) => { setTag(t); setPage(1); };
  const refresh = async () => {
    await qc.invalidateQueries({ queryKey: ['shared'] });
    for (const k of ['shared-channels', 'shared-tags', 'library', 'library-tags', 'library-channels', 'tags']) qc.invalidateQueries({ queryKey: [k] });
  };
  const unshare = useMutation({
    mutationFn: (id: string) => endpoints.adminSetSharing(id, { shared: false }),
    onSuccess: async () => { setSel(null); setNotice('Stopped sharing the video. Share it again from the Library.'); await refresh(); },
  });
  const retag = useMutation({
    mutationFn: ({ id, tags: names }: { id: string; tags: string[] }) => endpoints.adminSetTags(id, names),
    onSuccess: refresh,
  });
  // keep the open drawer in sync with the refreshed list (tag changes)
  const sel = selected ? list.data?.items.find((i) => i.video_id === selected.video_id) ?? selected : null;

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
        <TagFilter id="sh-tag" value={tag} onChange={pickTag} tags={tags.data} />
        <label className="sr-only" htmlFor="sh-sort">Sort by</label>
        <select id="sh-sort" className="input" value={sort} onChange={(e) => setSort(e.target.value)}>
          <option value="published">Release date</option><option value="downloaded">Date added</option><option value="title">Title</option><option value="duration">Duration</option>
        </select>
        <label className="sr-only" htmlFor="sh-order">Order</label>
        <select id="sh-order" className="input" value={order} onChange={(e) => setOrder(e.target.value)}>
          <option value="desc">Descending</option><option value="asc">Ascending</option>
        </select>
      </div>
      {notice && <p role="status" className="mb-2 text-sm text-green-700 dark:text-green-400">{notice}</p>}
      {list.isLoading && <Spinner />}
      <ErrorNote error={list.error ?? unshare.error} />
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
                  <TagChips tags={m.tags} onPick={pickTag} />
                </div>
                <div className={`flex gap-1 ${view === 'grid' ? 'mt-2' : 'shrink-0'}`}>
                  <a className="btn px-2" href={m.url} target="_blank" rel="noreferrer" aria-label={`Open ${m.title ?? m.video_id} on YouTube`}><ExternalLink size={14} /></a>
                  {isAdmin && (
                    <>
                      <button className="btn btn-primary px-2" aria-pressed disabled={unshare.isPending} title="Shared — click to stop sharing"
                        aria-label={`Stop sharing ${m.title ?? m.video_id}`} onClick={() => unshare.mutate(m.video_id)}><Share2 size={14} /></button>
                      <button className="btn px-2" onClick={() => setToDelete(m)} aria-label={`Delete ${m.title ?? m.video_id}`}><Trash2 size={14} /></button>
                    </>
                  )}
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
          {isAdmin
            ? <div className="mt-3"><TagEditor tags={sel.tags} saving={retag.isPending} error={retag.error} onSave={(names) => retag.mutate({ id: sel.video_id, tags: names })} /></div>
            : <TagChips tags={sel.tags} onPick={(t) => { setSel(null); pickTag(t); }} />}
          {sel.description && <p className="mt-3 whitespace-pre-line text-sm text-slate-600 dark:text-slate-300">{sel.description}</p>}
          <div className="mt-3 flex flex-wrap gap-2">
            <a className="btn" href={sel.url} target="_blank" rel="noreferrer">Open on YouTube</a>
            {isAdmin && (
              <>
                <button className="btn" disabled={unshare.isPending} onClick={() => unshare.mutate(sel.video_id)}><Share2 size={14} aria-hidden /> Stop sharing</button>
                <button className="btn btn-danger" onClick={() => setToDelete(sel)}><Trash2 size={14} aria-hidden /> Delete…</button>
              </>
            )}
          </div>
        </Drawer>
      )}
      {toDelete && (
        <SharedDeleteDialog item={toDelete} onClose={() => setToDelete(null)} onDone={(r) => {
          setToDelete(null);
          setSel(null);
          setNotice(`${'records' in r ? 'Permanently deleted' : 'Deleted'} ${r.deleted_files.length} file${r.deleted_files.length === 1 ? '' : 's'}. ${r.warnings.join(' ')}`.trim());
          refresh();
          qc.invalidateQueries({ queryKey: ['dashboard'] });
        }} />
      )}
    </div>
  );
}
