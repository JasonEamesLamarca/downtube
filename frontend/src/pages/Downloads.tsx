import { useState, type FormEvent } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { endpoints } from '../api/endpoints';
import type { JobDeleteResult, JobOut, JobStatus, ResolutionCap } from '../api/types';
import { ErrorNote, Modal, PageHeader, Pagination, ProgressBar, ResolutionNote, ResolutionSelect, Spinner, StateBadge, Thumb } from '../components/ui';
import { extractVideoId, formatBytes, formatEta, formatRelative, formatSpeed } from '../lib/format';
import { SIGN_IN_ERRORS } from '../lib/ytdlp';
import { ImportDialog, ImportFolderCard, YouTubeLink } from '../components/ManualImport';
import { LocalFetchDialog, LocalFetchRunsCard } from '../components/LocalFetch';

type Tab = { key: string; label: string; status: JobStatus; counts: JobStatus[] };
const TABS: Tab[] = [
  { key: 'active', label: 'Active', status: 'running', counts: ['running'] },
  { key: 'queued', label: 'Queued', status: 'queued', counts: ['queued'] },
  { key: 'paused', label: 'Paused', status: 'paused', counts: ['paused'] },
  { key: 'completed', label: 'Completed', status: 'completed', counts: ['completed'] },
  { key: 'failed', label: 'Failed', status: 'failed', counts: ['failed'] },
  { key: 'cancelled', label: 'Cancelled', status: 'cancelled', counts: ['cancelled'] },
  { key: 'other', label: 'Other', status: 'unsupported', counts: ['unsupported', 'skipped'] },
];

/** Downloads that can be fetched with the user's own account by the batch script. */
const SELECTABLE: JobStatus[] = ['failed', 'cancelled', 'unsupported', 'skipped'];
/** Downloads that can be deleted from the list (running and completed ones are kept). */
const DELETABLE: JobStatus[] = ['queued', 'paused', ...SELECTABLE];
const STATUS_LABEL: Partial<Record<JobStatus, string>> = {
  queued: 'queued', paused: 'paused', failed: 'failed', cancelled: 'cancelled', unsupported: 'unsupported', skipped: 'skipped',
};

/** Confirm deleting downloads: either the selected ones or every download with ``status``. */
function DeleteJobsDialog({ jobs, status, total, onClose, onDone }: {
  jobs: JobOut[] | null; status: JobStatus; total: number; onClose: () => void; onDone: (r: JobDeleteResult) => void;
}) {
  const [exclude, setExclude] = useState(true);
  const del = useMutation({
    mutationFn: () => endpoints.deleteJobs(jobs ? { job_ids: jobs.map((j) => j.id), exclude } : { job_ids: [], status, exclude }),
    onSuccess: onDone,
  });
  const n = jobs ? jobs.length : total;
  const what = jobs ? `${n} selected download${n === 1 ? '' : 's'}` : `all ${n} ${STATUS_LABEL[status] ?? status} download${n === 1 ? '' : 's'}`;
  return (
    <Modal title="Delete downloads?" onClose={onClose}
      footer={<>
        <button className="btn" onClick={onClose}>Cancel</button>
        <button className="btn btn-danger" disabled={del.isPending || n === 0} onClick={() => del.mutate()}>Delete {n}</button>
      </>}>
      <p>This removes {what} from the list{status === 'queued' || status === 'paused' ? ' and they will not be downloaded' : ''}. Archived files are not touched.</p>
      <label className="flex items-start gap-2">
        <input type="checkbox" className="mt-1" checked={exclude} onChange={(e) => setExclude(e.target.checked)} />
        <span>Also keep these videos out of future syncs, as when deleting from the library. You can still request one again with <em>Archive a video by ID or URL</em> above.</span>
      </label>
      <p className="text-xs text-slate-500">Downloads that another DownTube user also wants are kept.</p>
      <ErrorNote error={del.error} />
    </Modal>
  );
}

function JobRow({ job, onAction, onImport, busy, selected, onSelect }: {
  job: JobOut; onAction: (a: 'retry' | 'cancel' | 'pause' | 'resume') => void; onImport: () => void; busy: boolean;
  selected?: boolean; onSelect?: (on: boolean) => void;
}) {
  const s = job.status;
  const can = {
    pause: s === 'running' || s === 'queued',
    resume: s === 'paused',
    cancel: s === 'running' || s === 'queued' || s === 'paused',
    retry: s === 'failed' || s === 'cancelled' || s === 'unsupported' || s === 'skipped',
  };
  const name = job.title ?? job.video_id;
  const needsAccount = SIGN_IN_ERRORS.has(job.error_code ?? '');
  return (
    <li className="card flex flex-wrap items-center gap-3 p-3">
      {onSelect && (
        <input type="checkbox" className="h-4 w-4" checked={!!selected} onChange={(e) => onSelect(e.target.checked)} aria-label={`Select ${name}`} />
      )}
      <Thumb src={job.thumbnail_url} />
      <div className="min-w-0 flex-1 basis-64">
        <p className="truncate font-medium">{name}</p>
        <p className="truncate text-sm text-slate-500">{job.channel_title ?? '—'} · up to {job.max_height}p{job.kind === 'upgrade' ? ' · upgrade' : ''}</p>
        {s === 'running' && (
          <div className="mt-1 space-y-1">
            <ProgressBar pct={job.progress_pct} label={`Progress for ${name}`} />
            <p className="text-xs text-slate-500">
              {job.stage} · {Math.round(job.progress_pct ?? 0)}% · {formatBytes(job.bytes_downloaded)} / {formatBytes(job.bytes_total)} · {formatSpeed(job.speed_bps)} · ETA {formatEta(job.eta_s)}
            </p>
          </div>
        )}
        {s !== 'running' && s !== 'completed' && job.error_message && (
          <p className="mt-1 text-xs text-red-700 dark:text-red-400">{job.error_code ? `${job.error_code}: ` : ''}{job.error_message}</p>
        )}
        {needsAccount && s === 'failed' && (
          <p className="mt-1 text-xs">YouTube needs a signed-in account for this video. Use <strong>Download myself</strong> to fetch it with your own account and import the file.</p>
        )}
        {s === 'completed' && job.selection?.imported === true && <p className="text-xs text-slate-500">Imported from a file you provided.</p>}
        <p className="text-xs text-slate-500">
          Attempt {job.attempts}/{job.max_attempts}
          {job.next_attempt_at && s === 'queued' && <> · next try {formatRelative(job.next_attempt_at)}</>}
        </p>
      </div>
      <StateBadge state={s} />
      <div className="flex flex-wrap gap-1">
        <YouTubeLink videoId={job.video_id} title={name} />
        {can.retry && <button className={`btn ${needsAccount ? 'btn-primary' : ''}`} disabled={busy} onClick={onImport} aria-label={`Download ${name} myself`}>Download myself</button>}
        {can.pause && <button className="btn" disabled={busy} onClick={() => onAction('pause')} aria-label={`Pause ${name}`}>Pause</button>}
        {can.resume && <button className="btn" disabled={busy} onClick={() => onAction('resume')} aria-label={`Resume ${name}`}>Resume</button>}
        {can.retry && <button className="btn" disabled={busy} onClick={() => onAction('retry')} aria-label={`Retry ${name}`}>Retry</button>}
        {can.cancel && <button className="btn btn-danger" disabled={busy} onClick={() => onAction('cancel')} aria-label={`Cancel ${name}`}>Cancel</button>}
      </div>
    </li>
  );
}

export default function DownloadsPage() {
  const qc = useQueryClient();
  const [tab, setTab] = useState(TABS[0].key);
  const [otherStatus, setOtherStatus] = useState<JobStatus>('unsupported');
  const [page, setPage] = useState(1);
  const [input, setInput] = useState('');
  const [maxH, setMaxH] = useState<ResolutionCap>(null);
  const [inputErr, setInputErr] = useState<string | null>(null);
  const [importing, setImporting] = useState<JobOut | null>(null);
  const [selected, setSelected] = useState<Map<number, JobOut>>(new Map());
  const [batchJobs, setBatchJobs] = useState<JobOut[] | null>(null);
  const [deleting, setDeleting] = useState<{ jobs: JobOut[] | null } | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const toggle = (j: JobOut, on: boolean) => setSelected((prev) => { const m = new Map(prev); if (on) m.set(j.id, j); else m.delete(j.id); return m; });
  const folder = useQuery({ queryKey: ['imports'], queryFn: endpoints.importFolder, refetchInterval: 30000 });
  const t = TABS.find((x) => x.key === tab)!;
  const status = t.key === 'other' ? otherStatus : t.status;

  const counts = useQuery({ queryKey: ['download-counts'], queryFn: endpoints.downloadCounts, refetchInterval: 2000 });
  const anyActive = (counts.data?.running ?? 0) > 0;
  const interval = anyActive ? 2000 : 10000;
  const list = useQuery({
    queryKey: ['downloads', status, page],
    queryFn: () => endpoints.downloads({ status, page, page_size: 25 }),
    refetchInterval: interval,
    placeholderData: (p) => p,
  });
  const refresh = () => { qc.invalidateQueries({ queryKey: ['downloads'] }); qc.invalidateQueries({ queryKey: ['download-counts'] }); };
  const act = useMutation({ mutationFn: ({ id, a }: { id: number; a: 'retry' | 'cancel' | 'pause' | 'resume' }) => endpoints.jobAction(id, a), onSuccess: refresh });
  const add = useMutation({ mutationFn: endpoints.enqueue, onSuccess: () => { setInput(''); refresh(); } });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    const id = extractVideoId(input);
    if (!id) { setInputErr('Could not find an 11-character YouTube video ID in that text.'); return; }
    setInputErr(null);
    add.mutate({ video_id: id, max_height: maxH });
  };
  const scriptable = SELECTABLE.includes(status);
  const selectable = DELETABLE.includes(status);
  const pageItems = list.data?.items.filter((j) => DELETABLE.includes(j.status)) ?? [];
  const allOnPage = pageItems.length > 0 && pageItems.every((j) => selected.has(j.id));
  const selectPage = (on: boolean) => setSelected((prev) => { const m = new Map(prev); for (const j of pageItems) { if (on) m.set(j.id, j); else m.delete(j.id); } return m; });
  const countFor = (x: Tab) => x.counts.reduce((n, k) => n + (counts.data?.[k] ?? 0), 0);

  return (
    <div>
      <PageHeader title="Downloads" />
      <form onSubmit={submit} className="card mb-4 space-y-2" aria-labelledby="manual-h">
        <h2 id="manual-h" className="font-semibold">Archive a video by ID or URL</h2>
        <div className="flex flex-wrap items-end gap-2">
          <div className="flex-1 basis-64">
            <label htmlFor="manual-id" className="block text-sm">Video ID or URL</label>
            <input id="manual-id" className="input w-full" value={input} onChange={(e) => setInput(e.target.value)} placeholder="https://www.youtube.com/watch?v=…" />
          </div>
          <div>
            <label htmlFor="manual-res" className="block text-sm">Max resolution</label>
            <ResolutionSelect id="manual-res" label="Max resolution" value={maxH} onChange={setMaxH} />
          </div>
          <button className="btn btn-primary" type="submit" disabled={add.isPending}>Archive</button>
        </div>
        <ResolutionNote />
        {inputErr && <p role="alert" className="text-sm text-red-700 dark:text-red-400">{inputErr}</p>}
        <ErrorNote error={add.error} />
        {add.isSuccess && <p role="status" className="text-sm text-green-700 dark:text-green-400">Added to the queue.</p>}
      </form>

      <ImportFolderCard />
      <LocalFetchRunsCard />

      <div role="tablist" aria-label="Download status" className="mb-3 flex flex-wrap gap-1">
        {TABS.map((x) => (
          <button key={x.key} role="tab" aria-selected={tab === x.key} className={`btn ${tab === x.key ? 'btn-primary' : ''}`}
            onClick={() => { setTab(x.key); setPage(1); setSelected(new Map()); setNotice(null); }}>
            {x.label} <span className="badge">{countFor(x)}</span>
          </button>
        ))}
      </div>
      {tab === 'other' && (
        <div className="mb-2">
          <label htmlFor="other-status" className="mr-2 text-sm">Show</label>
          <select id="other-status" className="input" value={otherStatus} onChange={(e) => { setOtherStatus(e.target.value as JobStatus); setPage(1); setSelected(new Map()); }}>
            <option value="unsupported">Unsupported</option><option value="skipped">Skipped</option>
          </select>
        </div>
      )}
      {notice && <p role="status" className="mb-2 text-sm text-green-700 dark:text-green-400">{notice}</p>}
      {selectable && (
        <div className="card mb-2 flex flex-wrap items-center gap-2 p-2" aria-label="Selected downloads">
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" className="h-4 w-4" checked={allOnPage} disabled={pageItems.length === 0} onChange={(e) => selectPage(e.target.checked)} />
            Select all on this page
          </label>
          <span className="text-sm text-slate-500">{selected.size} selected</span>
          {selected.size > 0 && <button type="button" className="btn" onClick={() => setSelected(new Map())}>Clear</button>}
          {scriptable && (
            <button type="button" className="btn btn-primary" disabled={selected.size === 0} onClick={() => setBatchJobs([...selected.values()])}>
              Download selected with my account
            </button>
          )}
          <button type="button" className="btn btn-danger" disabled={selected.size === 0} onClick={() => setDeleting({ jobs: [...selected.values()] })}>
            Delete selected
          </button>
          <button type="button" className="btn btn-danger" disabled={!list.data?.total} onClick={() => setDeleting({ jobs: null })}>
            Delete all {list.data?.total ?? 0} {STATUS_LABEL[status]}
          </button>
          {scriptable && (
            <span className="basis-full text-xs text-slate-500">
              <strong>Download selected with my account</strong> makes a script that fetches the selected videos on your computer with your YouTube sign-in and uploads them here.
            </span>
          )}
        </div>
      )}
      <div role="tabpanel" aria-live={anyActive ? 'polite' : 'off'}>
        {list.isLoading && <Spinner />}
        <ErrorNote error={list.error ?? act.error} />
        {list.data && (
          <>
            <ul className="space-y-2">
              {list.data.items.map((j) => (
                <JobRow key={j.id} job={j} busy={act.isPending} onAction={(a) => act.mutate({ id: j.id, a })} onImport={() => setImporting(j)}
                  selected={selected.has(j.id)} onSelect={selectable && DELETABLE.includes(j.status) ? (on) => toggle(j, on) : undefined} />
              ))}
              {list.data.items.length === 0 && <li className="p-4 text-sm text-slate-500">Nothing here.</li>}
            </ul>
            <Pagination page={page} pageSize={list.data.page_size} total={list.data.total} onPage={setPage} />
          </>
        )}
      </div>
      {deleting && (
        <DeleteJobsDialog jobs={deleting.jobs} status={status} total={list.data?.total ?? 0} onClose={() => setDeleting(null)} onDone={(r) => {
          setDeleting(null);
          setSelected(new Map());
          const kept = Object.keys(r.skipped).length;
          const reasons = [...new Set(Object.values(r.skipped))].join('; ');
          setNotice(`Deleted ${r.deleted.length} download${r.deleted.length === 1 ? '' : 's'}${r.excluded ? `; ${r.excluded} video${r.excluded === 1 ? '' : 's'} kept out of future syncs` : ''}.${kept ? ` Kept ${kept} (${reasons}).` : ''}`);
          refresh();
        }} />
      )}
      {batchJobs && (
        <LocalFetchDialog jobs={batchJobs} onClose={() => setBatchJobs(null)} onCreated={() => setSelected(new Map())} />
      )}
      {importing && <ImportDialog job={importing} importPath={folder.data?.path ?? null} onClose={() => setImporting(null)} />}
    </div>
  );
}
