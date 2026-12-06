import { useState } from 'react';
import { Link, NavLink, Outlet, useLocation } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Download, Heart, Library, LayoutDashboard, LogOut, Menu, Settings, Share2, UserCog, Users, X, AlertTriangle } from 'lucide-react';
import type { LucideIcon } from 'lucide-react';
import { endpoints } from '../api/endpoints';
import type { Me } from '../api/types';
import { ME_KEY, useMe } from '../auth';
import { LogoMark } from './ui';

interface NavItem { to: string; label: string; icon: LucideIcon; end?: boolean }

const MEMBER_NAV: NavItem[] = [
  { to: '/', label: 'Dashboard', icon: LayoutDashboard, end: true },
  { to: '/subscriptions', label: 'Subscriptions', icon: Users },
  { to: '/likes', label: 'Liked videos', icon: Heart },
  { to: '/downloads', label: 'Downloads', icon: Download },
  { to: '/library', label: 'Library', icon: Library },
  { to: '/shared', label: 'Shared', icon: Share2 },
  { to: '/settings', label: 'Settings', icon: Settings },
];
const ADMIN_NAV: NavItem[] = [{ to: '/users', label: 'Users', icon: UserCog }];
// Viewers (accounts not on the allowlist) only have the Shared section, as their home page.
const VIEWER_NAV: NavItem[] = [{ to: '/', label: 'Shared', icon: Share2, end: true }];

export function navFor(me: Me): NavItem[] {
  if (me.role === 'viewer') return VIEWER_NAV;
  return me.role === 'admin' ? [...MEMBER_NAV, ...ADMIN_NAV] : MEMBER_NAV;
}

function SignOut() {
  const qc = useQueryClient();
  return (
    <button className="btn mt-2 w-full justify-center" onClick={async () => { await endpoints.logout(); qc.setQueryData(ME_KEY, null); }}>
      <LogOut size={16} aria-hidden /> Sign out
    </button>
  );
}

/** Administrators: number of sign-ups waiting for approval (polled every minute). */
export function usePendingSignups(): number {
  const me = useMe();
  const q = useQuery({
    queryKey: ['users-summary'],
    queryFn: endpoints.usersSummary,
    enabled: me.role === 'admin',
    refetchInterval: 60_000,
  });
  return me.role === 'admin' ? q.data?.pending ?? 0 : 0;
}

function NavList({ onNavigate }: { onNavigate?: () => void }) {
  const me = useMe();
  const pending = usePendingSignups();
  return (
    <ul className="space-y-1">
      {navFor(me).map(({ to, label, icon: Icon, end }) => (
        <li key={to}>
          <NavLink to={to} end={end} onClick={onNavigate}
            className={({ isActive }) => `flex items-center gap-2 rounded-md px-3 py-2 text-sm font-medium ${isActive ? 'bg-brand-600 text-white' : 'hover:bg-slate-200 dark:hover:bg-slate-800'}`}>
            <Icon size={18} aria-hidden /> {label}
            {to === '/users' && pending > 0 && (
              <span className="ml-auto rounded-full bg-amber-500 px-1.5 text-xs font-semibold text-white" aria-label={`${pending} waiting for approval`}>{pending}</span>
            )}
          </NavLink>
        </li>
      ))}
    </ul>
  );
}

export function Layout() {
  const me = useMe();
  const pending = usePendingSignups();
  const { pathname } = useLocation();
  const [open, setOpen] = useState(false);
  return (
    <div className="min-h-screen md:flex">
      <aside className="hidden w-60 shrink-0 border-r border-slate-200 p-4 dark:border-slate-800 md:block">
        <div className="mb-6 flex items-center gap-2 text-xl font-bold text-brand-600"><LogoMark size={32} />DownTube</div>
        <nav aria-label="Main"><NavList /></nav>
        <p className="mt-6 truncate text-xs text-slate-500" title={me.email}>{me.email}</p>
        {me.role === 'viewer' && <SignOut />}
      </aside>
      <header className="flex items-center justify-between border-b border-slate-200 p-3 dark:border-slate-800 md:hidden">
        <span className="flex items-center gap-2 text-lg font-bold text-brand-600"><LogoMark size={28} />DownTube</span>
        <button className="btn" aria-expanded={open} aria-controls="mobile-nav" aria-label={open ? 'Close menu' : 'Open menu'} onClick={() => setOpen(!open)}>
          {open ? <X size={18} /> : <Menu size={18} />}
        </button>
      </header>
      {open && (
        <nav id="mobile-nav" aria-label="Main" className="border-b border-slate-200 p-3 dark:border-slate-800 md:hidden">
          <NavList onNavigate={() => setOpen(false)} />
          {me.role === 'viewer' && <SignOut />}
        </nav>
      )}
      <main className="min-w-0 flex-1 p-4 md:p-6">
        {me.role !== 'viewer' && me.account_status === 'reauth_required' && (
          <div role="alert" className="mb-4 flex flex-wrap items-center gap-3 rounded-md border border-amber-400 bg-amber-50 p-3 text-sm text-amber-900 dark:border-amber-700 dark:bg-amber-950 dark:text-amber-100">
            <AlertTriangle size={18} aria-hidden />
            <span>Your Google connection needs to be renewed. Syncing is paused until you reconnect.</span>
            <a className="btn btn-primary" href="/api/auth/login?youtube=true">Reconnect Google account</a>
          </div>
        )}
        {pending > 0 && pathname !== '/users' && (
          <div role="status" className="mb-4 flex flex-wrap items-center gap-3 rounded-md border border-amber-400 bg-amber-50 p-3 text-sm text-amber-900 dark:border-amber-700 dark:bg-amber-950 dark:text-amber-100">
            <span>{pending === 1 ? '1 person is' : `${pending} people are`} waiting for access to the Shared section.</span>
            <Link className="btn" to="/users">Review</Link>
          </div>
        )}
        <Outlet />
      </main>
    </div>
  );
}
