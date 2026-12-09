import { http, HttpResponse } from 'msw';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import type { Me, SharedVideoOut } from '../api/types';
import { navFor } from '../components/Layout';
import { server } from '../test/server';
import { ME, renderPage } from '../test/utils';
import SharedPage from './Shared';

const VIEWER: Me = { ...ME, id: 9, email: 'v@x.y', is_admin: false, role: 'viewer', account_status: 'disconnected' };

const item = (over: Partial<SharedVideoOut> = {}): SharedVideoOut => ({
  video_id: 'dQw4w9WgXcQ', title: 'Shared Video', description: 'About it', channel_id: 'UC1', channel_title: 'Chan',
  thumbnail_url: null, url: 'https://www.youtube.com/watch?v=dQw4w9WgXcQ', container: 'mp4', width: 1920, height: 1080,
  fps: 30, vcodec: 'avc1', acodec: 'mp4a', duration_s: 75, size_bytes: 1000, is_hdr: false,
  created_at: '2026-01-01T00:00:00Z', published_at: '2025-06-15T12:00:00Z', tags: [], ...over,
});

describe('SharedPage', () => {
  it('lists shared videos and plays them from the shared stream', async () => {
    const seen: string[] = [];
    server.use(
      http.get('/api/shared/channels', () => HttpResponse.json([{ channel_id: 'UC1', title: 'Chan', count: 1 }])),
      http.get('/api/shared', ({ request }) => {
        seen.push(new URL(request.url).search);
        return HttpResponse.json({ items: [item()], total: 1, page: 1, page_size: 24 });
      }),
    );
    renderPage(<SharedPage />, VIEWER);
    expect(await screen.findByText('Shared Video')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /delete/i })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Play Shared Video' }));
    const dialog = await screen.findByRole('dialog');
    expect(dialog.querySelector('video')?.getAttribute('src')).toBe('/api/shared/dQw4w9WgXcQ/stream');
    expect(within(dialog).getByText('About it')).toBeInTheDocument();
    expect(seen[0]).toContain('sort=published');
  });

  it('shows an empty state', async () => {
    server.use(
      http.get('/api/shared/channels', () => HttpResponse.json([])),
      http.get('/api/shared', () => HttpResponse.json({ items: [], total: 0, page: 1, page_size: 24 })),
    );
    renderPage(<SharedPage />, VIEWER);
    expect(await screen.findByText('Nothing has been shared yet.')).toBeInTheDocument();
  });
});

describe('SharedPage for administrators', () => {
  it('stops sharing, deletes and tags shared videos', async () => {
    const calls: string[] = [];
    let tagBody: unknown = null;
    const queries: string[] = [];
    server.use(
      http.get('/api/shared/channels', () => HttpResponse.json([])),
      http.get('/api/shared/tags', () => HttpResponse.json([{ name: 'Concert', count: 1 }])),
      http.get('/api/shared', ({ request }) => {
        queries.push(new URL(request.url).search);
        return HttpResponse.json({ items: [item({ tags: ['Concert'] })], total: 1, page: 1, page_size: 24 });
      }),
      http.put('/api/shared/:id/sharing', async ({ request, params }) => {
        calls.push(`share ${params.id} ${JSON.stringify(await request.json())}`);
        return HttpResponse.json({ shared: false });
      }),
      http.put('/api/shared/:id/tags', async ({ request }) => {
        tagBody = await request.json();
        return HttpResponse.json({ video_id: 'dQw4w9WgXcQ', tags: ['Concert', 'Jazz'] });
      }),
      http.post('/api/shared/:id/delete', ({ params }) => {
        calls.push(`delete ${params.id}`);
        return HttpResponse.json({ video_id: 'dQw4w9WgXcQ', deleted_files: ['a.mp4', 'a.jpg'], like_removed: false, excluded: true, warnings: [] });
      }),
    );
    renderPage(<SharedPage />, ME);
    await userEvent.click(await screen.findByRole('button', { name: 'Stop sharing Shared Video' }));
    await waitFor(() => expect(calls).toEqual(['share dQw4w9WgXcQ {"shared":false}']));

    await userEvent.click(screen.getByRole('button', { name: 'Delete Shared Video' }));
    await userEvent.click(screen.getByRole('button', { name: 'Delete video' }));
    await waitFor(() => expect(calls).toContain('delete dQw4w9WgXcQ'));
    expect(await screen.findByText(/Deleted 2 files/)).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: 'Play Shared Video' }));
    const drawer = await screen.findByRole('dialog');
    await userEvent.type(within(drawer).getByPlaceholderText('Add a tag and press Enter'), 'Jazz{Enter}');
    await waitFor(() => expect(tagBody).toEqual({ tags: ['Concert', 'Jazz'] }));
    await userEvent.click(within(drawer).getByRole('button', { name: /close/i }));

    await userEvent.click(screen.getByRole('button', { name: 'Concert' }));  // a tag chip filters by it
    await waitFor(() => expect(queries.at(-1)).toContain('tag=Concert'));
  });

  it('gives viewers tags to filter by but no admin actions', async () => {
    server.use(
      http.get('/api/shared/channels', () => HttpResponse.json([])),
      http.get('/api/shared', () => HttpResponse.json({ items: [item({ tags: ['Concert'] })], total: 1, page: 1, page_size: 24 })),
    );
    renderPage(<SharedPage />, VIEWER);
    expect(await screen.findByRole('button', { name: 'Concert' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /stop sharing/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /delete/i })).not.toBeInTheDocument();
  });
});

describe('navigation by role', () => {
  it('gives viewers only the Shared section and admins the Users page', () => {
    expect(navFor(VIEWER).map((n) => n.label)).toEqual(['Shared']);
    expect(navFor(VIEWER)[0].to).toBe('/');
    expect(navFor(ME).map((n) => n.label)).toContain('Users');
    expect(navFor({ ...ME, role: 'member', is_admin: false }).map((n) => n.label)).not.toContain('Users');
    expect(navFor({ ...ME, role: 'member', is_admin: false }).map((n) => n.label)).toContain('Shared');
  });
});
