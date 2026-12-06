import { http, HttpResponse } from 'msw';
import { screen, within } from '@testing-library/react';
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
  created_at: '2026-01-01T00:00:00Z', published_at: '2025-06-15T12:00:00Z', ...over,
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

describe('navigation by role', () => {
  it('gives viewers only the Shared section and admins the Users page', () => {
    expect(navFor(VIEWER).map((n) => n.label)).toEqual(['Shared']);
    expect(navFor(VIEWER)[0].to).toBe('/');
    expect(navFor(ME).map((n) => n.label)).toContain('Users');
    expect(navFor({ ...ME, role: 'member', is_admin: false }).map((n) => n.label)).not.toContain('Users');
    expect(navFor({ ...ME, role: 'member', is_admin: false }).map((n) => n.label)).toContain('Shared');
  });
});
