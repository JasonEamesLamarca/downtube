import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { endpoints } from '../api/endpoints';
import type { UserOut } from '../api/types';
import { useMe } from '../auth';
import { ErrorNote, Modal, PageHeader, Spinner } from '../components/ui';
import { formatDateTime, formatRelative } from '../lib/format';

const ROLE_LABEL: Record<UserOut['role'], string> = { admin: 'Administrator', member: 'Member', viewer: 'Viewer' };
const STATUS_CLASS: Record<UserOut['status'], string> = {
  active: 'bg-green-100 text-green-800 dark:bg-green-950 dark:text-green-200',
  pending: 'bg-amber-100 text-amber-900 dark:bg-amber-950 dark:text-amber-100',
  blocked: 'bg-red-100 text-red-800 dark:bg-red-950 dark:text-red-200',
};
const ACTION_LABEL: Record<string, string> = {
  login: 'Signed in',
  'login.denied': 'Sign-in refused',
  logout: 'Signed out',
  'user.status': 'Status changed',
  'user.delete': 'Account deleted',
};

/** Administrators: everyone who signed in, approve/block/delete viewers, and the sign-in log. */
export default function UsersPage() {
  const me = useMe();
  const qc = useQueryClient();
  const users = useQuery({ queryKey: ['users'], queryFn: endpoints.users });
  const activity = useQuery({ queryKey: ['user-activity'], queryFn: () => endpoints.userActivity(100) });
  const [toDelete, setToDelete] = useState<UserOut | null>(null);
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ['users'] });
    qc.invalidateQueries({ queryKey: ['user-activity'] });
    qc.invalidateQueries({ queryKey: ['users-summary'] });
  };
  const status = useMutation({
    mutationFn: ({ id, s }: { id: number; s: 'active' | 'blocked' }) => endpoints.setUserStatus(id, s),
    onSuccess: refresh,
  });
  const del = useMutation({
    mutationFn: (id: number) => endpoints.deleteUser(id),
    onSuccess: () => { setToDelete(null); refresh(); },
  });
  const pending = (users.data ?? []).filter((u) => u.status === 'pending');

  return (
    <div className="space-y-6">
      <PageHeader title="Users" />
      <p className="text-sm text-slate-600 dark:text-slate-400">
        Members are the accounts on the allowlist (Settings → Google sign-in) and use the whole app.
        Anyone else who signs in with Google is a viewer and only sees the Shared section.
        Who may sign up as a viewer is set in Settings → Sharing.
      </p>
      {pending.length > 0 && (
        <section aria-labelledby="requests-h" className="card space-y-2 border-amber-400 dark:border-amber-700">
          <h2 id="requests-h" className="text-lg font-semibold">Waiting for approval ({pending.length})</h2>
          <p className="text-sm text-slate-600 dark:text-slate-400">
            Approve to give access to the Shared section. Reject blocks the account: it cannot sign in or ask again until you unblock it.
          </p>
          <ul className="divide-y divide-slate-200 dark:divide-slate-800">
            {pending.map((u) => (
              <li key={u.id} className="flex flex-wrap items-center gap-3 py-2">
                {u.picture_url
                  ? <img src={u.picture_url} alt="" referrerPolicy="no-referrer" className="h-8 w-8 rounded-full" />
                  : <span aria-hidden className="h-8 w-8 rounded-full bg-slate-300 dark:bg-slate-700" />}
                <div className="min-w-0 flex-1">
                  <p className="truncate font-medium">{u.display_name ?? u.email}</p>
                  <p className="truncate text-xs text-slate-500">{u.email} · asked <span title={formatDateTime(u.created_at)}>{formatRelative(u.created_at)}</span></p>
                </div>
                <button className="btn btn-primary" disabled={status.isPending} aria-label={`Approve ${u.email}`}
                  onClick={() => status.mutate({ id: u.id, s: 'active' })}>Approve</button>
                <button className="btn btn-danger" disabled={status.isPending} aria-label={`Reject ${u.email}`}
                  onClick={() => status.mutate({ id: u.id, s: 'blocked' })}>Reject</button>
              </li>
            ))}
          </ul>
        </section>
      )}
      {users.isLoading && <Spinner />}
      <ErrorNote error={users.error ?? status.error} />
      {users.data && (
        <div className="card overflow-x-auto p-0">
          <table className="w-full text-sm">
            <thead className="text-left text-slate-500">
              <tr>
                <th className="p-2">Account</th><th className="p-2">Role</th><th className="p-2">Status</th>
                <th className="p-2">First sign-in</th><th className="p-2">Last sign-in</th><th className="p-2">Last seen</th>
                <th className="p-2 text-right">Sign-ins</th><th className="p-2 text-right">Sessions</th><th className="p-2"><span className="sr-only">Actions</span></th>
              </tr>
            </thead>
            <tbody>
              {users.data.map((u) => (
                <tr key={u.id} className="border-t border-slate-200 dark:border-slate-800">
                  <td className="p-2">
                    <div className="flex items-center gap-2">
                      {u.picture_url
                        ? <img src={u.picture_url} alt="" referrerPolicy="no-referrer" className="h-7 w-7 rounded-full" />
                        : <span aria-hidden className="h-7 w-7 rounded-full bg-slate-300 dark:bg-slate-700" />}
                      <div className="min-w-0">
                        <p className="truncate font-medium">{u.display_name ?? u.email}{u.id === me.id ? ' (you)' : ''}</p>
                        <p className="truncate text-xs text-slate-500">{u.email}</p>
                      </div>
                    </div>
                  </td>
                  <td className="p-2">{ROLE_LABEL[u.role]}</td>
                  <td className="p-2">{u.role === 'viewer'
                    ? <span className={`rounded-sm px-1.5 py-0.5 text-xs ${STATUS_CLASS[u.status]}`}>{u.status}</span>
                    : <span className="text-xs text-slate-500">—</span>}</td>
                  <td className="p-2" title={formatDateTime(u.created_at)}>{formatRelative(u.created_at)}</td>
                  <td className="p-2" title={formatDateTime(u.last_login_at)}>{formatRelative(u.last_login_at)}</td>
                  <td className="p-2" title={formatDateTime(u.last_seen_at)}>{formatRelative(u.last_seen_at)}</td>
                  <td className="p-2 text-right">{u.login_count}</td>
                  <td className="p-2 text-right">{u.active_sessions}</td>
                  <td className="p-2">
                    {u.id !== me.id && (
                      <div className="flex justify-end gap-1">
                        {u.role === 'viewer' && u.status !== 'active' && (
                          <button className="btn" disabled={status.isPending} onClick={() => status.mutate({ id: u.id, s: 'active' })}>
                            {u.status === 'pending' ? 'Approve' : 'Unblock'}
                          </button>
                        )}
                        {u.role === 'viewer' && u.status !== 'blocked' && (
                          <button className="btn" disabled={status.isPending} onClick={() => status.mutate({ id: u.id, s: 'blocked' })}>
                            {u.status === 'pending' ? 'Reject' : 'Block'}
                          </button>
                        )}
                        <button className="btn btn-danger" onClick={() => setToDelete(u)} aria-label={`Delete ${u.email}`}>Delete</button>
                      </div>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <section aria-labelledby="activity-h">
        <h2 id="activity-h" className="mb-2 text-lg font-semibold">Sign-in activity</h2>
        {activity.isLoading && <Spinner />}
        <ErrorNote error={activity.error} />
        {activity.data && (
          <div className="card overflow-x-auto p-0">
            <table className="w-full text-sm">
              <thead className="text-left text-slate-500">
                <tr><th className="p-2">When</th><th className="p-2">Event</th><th className="p-2">Account</th><th className="p-2">Details</th><th className="p-2">IP</th></tr>
              </thead>
              <tbody>
                {activity.data.map((a) => (
                  <tr key={a.id} className="border-t border-slate-200 dark:border-slate-800">
                    <td className="whitespace-nowrap p-2">{formatDateTime(a.ts)}</td>
                    <td className="p-2">{ACTION_LABEL[a.action] ?? a.action}</td>
                    <td className="p-2">{a.email ?? '—'}{a.role ? <span className="text-xs text-slate-500"> · {ROLE_LABEL[a.role]}</span> : null}</td>
                    <td className="p-2 text-slate-500">{a.note ?? ''}</td>
                    <td className="p-2 text-slate-500">{a.ip ?? ''}</td>
                  </tr>
                ))}
                {activity.data.length === 0 && <tr><td colSpan={5} className="p-2 text-slate-500">No activity yet.</td></tr>}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {toDelete && (
        <Modal title="Delete this account?" onClose={() => setToDelete(null)}
          footer={<>
            <button className="btn" onClick={() => setToDelete(null)}>Cancel</button>
            <button className="btn btn-danger" disabled={del.isPending} onClick={() => del.mutate(toDelete.id)}>Delete account</button>
          </>}>
          <p><strong>{toDelete.email}</strong> is signed out and the account is deleted permanently, with its sign-in history. This cannot be undone.</p>
          {toDelete.role === 'viewer' ? (
            <p>To come back they have to sign up again{toDelete.status === 'blocked' ? ', and the block is lifted' : ''}; with approval on, that is a new request. Block the account instead to keep them out.</p>
          ) : (
            <p>This member&apos;s Google access is revoked and their subscriptions, archive rules, likes and sync history are deleted. Archived files stay. As long as the email is on the allowlist they can sign in again and start over; remove it from the allowlist (Settings → Google sign-in) to keep them out.</p>
          )}
          <ErrorNote error={del.error} />
        </Modal>
      )}
    </div>
  );
}
