import { http, HttpResponse } from 'msw';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import type { UserOut } from '../api/types';
import { server } from '../test/server';
import { renderPage } from '../test/utils';
import UsersPage from './Users';

const user = (over: Partial<UserOut> = {}): UserOut => ({
  id: 2, email: 'viewer@x.y', display_name: 'Vee', picture_url: null, role: 'viewer', status: 'pending',
  created_at: '2026-01-01T00:00:00Z', last_login_at: '2026-01-02T00:00:00Z', last_seen_at: null,
  login_count: 3, active_sessions: 1, ...over,
});

describe('UsersPage', () => {
  it('approves a pending viewer and shows the sign-in log', async () => {
    let status = 'pending';
    const bodies: unknown[] = [];
    server.use(
      http.get('/api/users', () => HttpResponse.json([
        user({ status: status as UserOut['status'] }),
        user({ id: 1, email: 'a@b.c', display_name: 'A', role: 'admin', status: 'active' }),
      ])),
      http.get('/api/users/activity', () => HttpResponse.json([
        { id: 5, ts: '2026-01-02T00:00:00Z', action: 'login', user_id: 2, email: 'viewer@x.y', display_name: 'Vee', role: 'viewer', ip: '1.2.3.4', note: 'first sign-in (waiting for approval)' },
      ])),
      http.put('/api/users/2/status', async ({ request }) => {
        bodies.push(await request.json());
        status = 'active';
        return HttpResponse.json(user({ status: 'active' }));
      }),
    );
    renderPage(<UsersPage />);
    expect(await screen.findByRole('heading', { name: 'Waiting for approval (1)' })).toBeInTheDocument();
    expect(screen.getByText('first sign-in (waiting for approval)')).toBeInTheDocument();
    const row = screen.getAllByText('viewer@x.y', { selector: 'p' }).map((p) => p.closest('tr')).find(Boolean)!;
    expect(within(row).getByText('Viewer')).toBeInTheDocument();
    expect(within(row).getByRole('button', { name: 'Reject' })).toBeInTheDocument();
    // the admin row (you) has no actions
    const adminRow = screen.getByText('A (you)').closest('tr')!;
    expect(within(adminRow).queryByRole('button')).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Approve viewer@x.y' }));
    await waitFor(() => expect(bodies).toEqual([{ status: 'active' }]));
    await waitFor(() => expect(screen.queryByRole('heading', { name: /Waiting for approval/ })).not.toBeInTheDocument());
  });
});

describe('UsersPage reject', () => {
  it('rejects a pending sign-up by blocking it', async () => {
    const bodies: unknown[] = [];
    server.use(
      http.get('/api/users', () => HttpResponse.json([user()])),
      http.get('/api/users/activity', () => HttpResponse.json([])),
      http.put('/api/users/2/status', async ({ request }) => {
        bodies.push(await request.json());
        return HttpResponse.json(user({ status: 'blocked' }));
      }),
    );
    renderPage(<UsersPage />);
    await userEvent.click(await screen.findByRole('button', { name: 'Reject viewer@x.y' }));
    await waitFor(() => expect(bodies).toEqual([{ status: 'blocked' }]));
  });
});
