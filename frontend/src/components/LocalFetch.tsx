import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Download, KeyRound, Terminal } from 'lucide-react';
import { endpoints } from '../api/endpoints';
import type { JobOut, LocalRunOut, LocalScriptOut } from '../api/types';
import { formatDateTime, formatRelative } from '../lib/format';
import {
  BROWSERS, JS_RUNTIMES, KEYRINGS, loadOptions, saveOptions, usesKeyring,
  type Browser, type CommandOptions, type JsRuntime, type Keyring,
} from '../lib/ytdlp';
import { ErrorNote, Modal } from './ui';

export const EXPIRY_CHOICES = [
  { hours: 1, label: '1 hour' },
  { hours: 24, label: '24 hours' },
  { hours: 72, label: '3 days' },
  { hours: 168, label: '7 days' },
] as const;

/** Save text as a file in the browser's downloads (no server round trip; the token stays out of URLs). */
export function saveTextFile(name: string, text: string): void {
  const url = URL.createObjectURL(new Blob([text], { type: 'text/x-python' }));
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** Create a script that downloads the selected videos with the user's own YouTube account. */
export function LocalFetchDialog({ jobs, onClose, onCreated }: { jobs: JobOut[]; onClose: () => void; onCreated?: () => void }) {
  const qc = useQueryClient();
  const [opts, setOpts] = useState<CommandOptions>(loadOptions);
  const [hours, setHours] = useState<number>(24);
  const setOpt = (patch: Partial<CommandOptions>) => { const next = { ...opts, ...patch }; setOpts(next); saveOptions(next); };
  const create = useMutation({
    mutationFn: () => endpoints.createLocalScript({
      job_ids: jobs.map((j) => j.id), expires_hours: hours, browser: opts.browser, keyring: opts.keyring, js_runtime: opts.js,
    }),
    onSuccess: (out: LocalScriptOut) => {
      saveTextFile(out.filename, out.script);
      qc.invalidateQueries({ queryKey: ['local-fetch'] });
      onCreated?.();
    },
  });
  const made = create.data;

  return (
    <Modal title="Download with your account" onClose={onClose} wide
      footer={<button className="btn" onClick={onClose}>{made ? 'Done' : 'Cancel'}</button>}>
      <p>
        DownTube makes a script for the <strong>{jobs.length}</strong> selected video{jobs.length === 1 ? '' : 's'}.
        Run it on a computer where you are signed in to YouTube in a browser. It downloads each video with
        yt-dlp, which reads that browser's YouTube sign-in on the computer itself (DownTube never receives it),
        and uploads the files here. DownTube checks every file before archiving it.
      </p>
      <details className="text-sm">
        <summary className="cursor-pointer">Selected videos</summary>
        <ul className="mt-1 max-h-40 list-disc overflow-y-auto pl-5">
          {jobs.map((j) => <li key={j.id} className="truncate">{j.title ?? j.video_id}{j.error_code ? <span className="text-slate-500"> ({j.error_code})</span> : null}</li>)}
        </ul>
      </details>

      {!made && (
        <div className="space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <label htmlFor="lf-browser" className="text-sm">Browser signed in to YouTube (if you do not use the sign-in window)</label>
            <select id="lf-browser" className="input" value={opts.browser} onChange={(e) => setOpt({ browser: e.target.value as Browser })}>
              {BROWSERS.map((b) => <option key={b} value={b}>{b}</option>)}
            </select>
            <label htmlFor="lf-keyring" className="text-sm">Keyring (Linux)</label>
            <select id="lf-keyring" className="input" value={opts.keyring} disabled={!usesKeyring(opts.browser)} onChange={(e) => setOpt({ keyring: e.target.value as Keyring })}>
              {KEYRINGS.map((k) => <option key={k} value={k}>{k}</option>)}
            </select>
            <label htmlFor="lf-js" className="text-sm">JavaScript runtime</label>
            <select id="lf-js" className="input" value={opts.js} onChange={(e) => setOpt({ js: e.target.value as JsRuntime })}>
              {JS_RUNTIMES.map((r) => <option key={r} value={r}>{r}</option>)}
            </select>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <label htmlFor="lf-expiry" className="text-sm">Script works for</label>
            <select id="lf-expiry" className="input" value={hours} onChange={(e) => setHours(Number(e.target.value))}>
              {EXPIRY_CHOICES.map((c) => <option key={c.hours} value={c.hours}>{c.label}</option>)}
            </select>
          </div>
          <p className="text-xs text-slate-500">
            On Windows, yt-dlp usually cannot read Chrome or Edge cookies: sign in to YouTube in Firefox and choose it here.
            The options are only defaults; the script also accepts <code>--browser</code>, <code>--keyring</code> and <code>--js-runtime</code>.
          </p>
          <button className="btn btn-primary" onClick={() => create.mutate()} disabled={create.isPending}>
            <Download size={14} aria-hidden /> Create and download the script
          </button>
          <ErrorNote error={create.error} />
        </div>
      )}

      {made && (
        <div className="space-y-3">
          <p role="status" className="text-green-700 dark:text-green-400">
            Saved <code>{made.filename}</code>. It works until {formatDateTime(made.expires_at)}.{' '}
            <button type="button" className="underline" onClick={() => saveTextFile(made.filename, made.script)}>Save it again</button>
          </p>
          <RunInstructions filename={made.filename} />
        </div>
      )}
      <p className="flex items-start gap-1 text-xs text-slate-500">
        <KeyRound size={14} className="mt-0.5 shrink-0" aria-hidden />
        The script contains a key that can only list these downloads and upload files for them. Do not share it;
        you can revoke it under <em>Download-with-my-account scripts</em> on this page.
      </p>
    </Modal>
  );
}

function RunInstructions({ filename }: { filename: string }) {
  return (
    <ol className="list-decimal space-y-2 pl-5 text-sm">
      <li>
        Install, once: <strong>Python 3.9+</strong>, <a className="underline" href="https://github.com/yt-dlp/yt-dlp#installation" target="_blank" rel="noopener noreferrer">yt-dlp</a>{' '}
        <strong>with its challenge solver</strong> (<code>python3 -m pip install -U "yt-dlp[default]"</code>; Windows: <code>py -m pip install -U "yt-dlp[default]"</code>),{' '}
        <a className="underline" href="https://ffmpeg.org/download.html" target="_blank" rel="noopener noreferrer">ffmpeg</a>{' '}
        and <a className="underline" href="https://deno.com" target="_blank" rel="noopener noreferrer">Deno</a> (preferred: yt-dlp's solver crashed under Node.js in testing).
        Keep yt-dlp current (<code>yt-dlp -U</code>, or the pip command again); YouTube changes often. The script checks
        for all of these and says what is missing.
      </li>
      <li>
        <strong>Recommended:</strong> sign in once in the DownTube sign-in window (needs Chrome, Chromium, Edge or Brave):{' '}
        <code>py {filename} --signin</code> (macOS / Linux: <code>python3 {filename} --signin</code>). Sign in to YouTube there,
        check that an age-restricted video plays, and close the window. The script then uses that window's sign-in
        instead of reading your everyday browser's cookies, which often fails (keyrings, locked or undecryptable cookies).
        Without it, the script reads the browser chosen above; close that browser first.
      </li>
      <li>
        Open a terminal in the folder with the script and run:
        <ul className="mt-1 space-y-1">
          <li><Terminal size={12} className="inline" aria-hidden /> Windows: <code>py {filename}</code></li>
          <li><Terminal size={12} className="inline" aria-hidden /> macOS / Linux: <code>python3 {filename}</code></li>
        </ul>
      </li>
      <li>
        It works through the videos one by one, retries network problems, skips videos that cannot be fetched,
        and stops early with advice if something would make every video fail (cookies, a YouTube bot check, no
        sign-in). Progress shows up below. Run it again to continue; finished videos are skipped.
      </li>
    </ol>
  );
}

const OUTCOME_LABEL: Record<string, string> = {
  uploaded: 'uploaded', archived: 'archived', failed: 'failed', skipped: 'skipped', pending: 'waiting',
};

function RunRow({ run, onRevoke, busy }: { run: LocalRunOut; onRevoke: () => void; busy: boolean }) {
  const n = (o: string) => run.items.filter((i) => i.outcome === o).length;
  const done = n('uploaded') + n('archived');
  const problems = run.items.filter((i) => i.outcome === 'failed' || i.outcome === 'skipped');
  return (
    <li className="rounded-sm border border-slate-200 p-2 dark:border-slate-700">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm">
          <strong>{run.items.length}</strong> video{run.items.length === 1 ? '' : 's'} · created {formatRelative(run.created_at)} ·{' '}
          {run.expired ? <span className="text-slate-500">expired</span> : <>works until {formatDateTime(run.expires_at)}</>}
          {run.last_used_at ? <> · last used {formatRelative(run.last_used_at)}</> : <> · not run yet</>}
        </p>
        {!run.expired && (
          <button className="btn btn-danger" onClick={onRevoke} disabled={busy} aria-label={`Revoke script ${run.id}`}>Revoke</button>
        )}
      </div>
      <p className="text-sm">
        <span className="text-green-700 dark:text-green-400">{done} archived</span> ·{' '}
        <span className={problems.length ? 'text-red-700 dark:text-red-400' : ''}>{problems.length} failed</span> · {n('pending')} waiting
      </p>
      {problems.length > 0 && (
        <details className="text-xs">
          <summary className="cursor-pointer">What went wrong</summary>
          <ul className="mt-1 space-y-1">
            {problems.map((i) => (
              <li key={i.job_id}>
                <span className="font-medium">{i.title ?? i.video_id ?? `download ${i.job_id}`}</span>: {OUTCOME_LABEL[i.outcome]}
                {i.code ? <> ({i.code})</> : null}{i.message ? <> — {i.message}</> : null}
              </li>
            ))}
          </ul>
        </details>
      )}
    </li>
  );
}

/** Scripts the user created, with what each reported, and a way to revoke them. Hidden when there are none. */
export function LocalFetchRunsCard() {
  const qc = useQueryClient();
  const runs = useQuery({
    queryKey: ['local-fetch'],
    queryFn: endpoints.localScripts,
    refetchInterval: (q) => (q.state.data?.some((r) => !r.expired && r.items.some((i) => i.outcome === 'pending')) ? 10000 : 60000),
  });
  const revoke = useMutation({
    mutationFn: endpoints.revokeLocalScript,
    onSuccess: () => qc.invalidateQueries({ queryKey: ['local-fetch'] }),
  });
  if (!runs.data?.length) return null;
  return (
    <section className="card mb-4 space-y-2" aria-labelledby="lf-runs-h">
      <h2 id="lf-runs-h" className="flex items-center gap-2 font-semibold"><Terminal size={16} aria-hidden /> Download-with-my-account scripts</h2>
      <ErrorNote error={revoke.error} />
      <ul className="space-y-2">
        {runs.data.map((r) => <RunRow key={r.id} run={r} busy={revoke.isPending} onRevoke={() => revoke.mutate(r.id)} />)}
      </ul>
    </section>
  );
}
