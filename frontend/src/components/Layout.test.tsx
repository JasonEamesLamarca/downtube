import { http, HttpResponse } from 'msw';
import { screen } from '@testing-library/react';
import { Route, Routes } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { server } from '../test/server';
import { ME, renderPage } from '../test/utils';
import { Layout } from './Layout';

describe('Layout approval notice', () => {
  it('tells admins about waiting sign-ups with a badge and a review link', async () => {
    server.use(http.get('/api/users/summary', () => HttpResponse.json({ pending: 2 })));
    renderPage(<Routes><Route path="*" element={<Layout />} /></Routes>);
    expect(await screen.findByText('2 people are waiting for access to the Shared section.')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Review' })).toHaveAttribute('href', '/users');
    expect(screen.getAllByLabelText('2 waiting for approval').length).toBeGreaterThan(0);
  });

  it('does not poll for members', async () => {
    let calls = 0;
    server.use(http.get('/api/users/summary', () => { calls += 1; return HttpResponse.json({ pending: 2 }); }));
    renderPage(<Routes><Route path="*" element={<Layout />} /></Routes>, { ...ME, role: 'member', is_admin: false });
    expect(await screen.findByText('Shared')).toBeInTheDocument();
    expect(calls).toBe(0);
    expect(screen.queryByText(/waiting for access/)).not.toBeInTheDocument();
  });
});
