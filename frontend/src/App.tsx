import { lazy, Suspense, useEffect, useState, type ReactNode } from 'react';
import { Navigate, Route, Routes } from 'react-router-dom';
import { ME_KEY, MeProvider, useMe, useSession } from './auth';
import { Layout } from './components/Layout';
import { AckDialog } from './components/AckDialog';
import { Spinner } from './components/ui';
import { LoginPage } from './pages/Login';
import { SetupPage } from './pages/Setup';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { endpoints } from './api/endpoints';

const DashboardPage = lazy(() => import('./pages/Dashboard'));
const SubscriptionsPage = lazy(() => import('./pages/Subscriptions'));
const LikesPage = lazy(() => import('./pages/Likes'));
const DownloadsPage = lazy(() => import('./pages/Downloads'));
const LibraryPage = lazy(() => import('./pages/Library'));
const SettingsPage = lazy(() => import('./pages/Settings'));
const SharedPage = lazy(() => import('./pages/Shared'));
const UsersPage = lazy(() => import('./pages/Users'));

const page = (el: ReactNode) => <Suspense fallback={<Spinner />}>{el}</Suspense>;

export function App() {
  const [justSetUp, setJustSetUp] = useState(false);
  const setup = useQuery({ queryKey: ['setup-status'], queryFn: endpoints.setupStatus, staleTime: 0 });
  if (setup.isLoading) return <Spinner />;
  if (setup.data?.needs_setup) {
    return (
      <Routes>
        <Route path="/setup" element={<SetupPage status={setup.data} onComplete={() => setJustSetUp(true)} />} />
        <Route path="*" element={<Navigate to="/setup" replace />} />
      </Routes>
    );
  }
  return <ConfiguredApp setupComplete={justSetUp} />;
}

function ConfiguredApp({ setupComplete }: { setupComplete: boolean }) {
  const session = useSession();
  if (session.isLoading) return <Spinner />;
  const me = session.data ?? null;
  if (me?.role === 'viewer') {
    // Viewers: the Shared section is their home page and the only one they can open.
    return (
      <Routes>
        <Route path="/login" element={<Navigate to="/" replace />} />
        <Route element={<MeProvider value={me}><Layout /></MeProvider>}>
          <Route index element={me.status === 'pending' ? <PendingApproval /> : page(<SharedPage />)} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Route>
      </Routes>
    );
  }
  return (
    <Routes>
      <Route path="/setup" element={<Navigate to={me ? '/' : '/login'} replace />} />
      <Route path="/login" element={me ? <Navigate to="/" replace /> : <LoginPage setupComplete={setupComplete} />} />
      <Route
        element={me ? (
          <MeProvider value={me}>
            <Layout />
            {!me.acknowledged_terms && <AckDialog />}
          </MeProvider>
        ) : <Navigate to="/login" replace />}
      >
        <Route index element={<Suspense fallback={<Spinner />}><DashboardPage /></Suspense>} />
        <Route path="subscriptions" element={<Suspense fallback={<Spinner />}><SubscriptionsPage /></Suspense>} />
        <Route path="likes" element={<Suspense fallback={<Spinner />}><LikesPage /></Suspense>} />
        <Route path="downloads" element={<Suspense fallback={<Spinner />}><DownloadsPage /></Suspense>} />
        <Route path="library" element={<Suspense fallback={<Spinner />}><LibraryPage /></Suspense>} />
        <Route path="shared" element={page(<SharedPage />)} />
        <Route path="settings" element={<Suspense fallback={<Spinner />}><SettingsPage /></Suspense>} />
        {me?.role === 'admin' && <Route path="users" element={page(<UsersPage />)} />}
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  );
}

export function PendingApproval() {
  const me = useMe();
  const qc = useQueryClient();
  // Check every 30 s: once approved, the Shared section opens without a reload.
  useEffect(() => {
    const t = setInterval(() => qc.invalidateQueries({ queryKey: ME_KEY }), 30_000);
    return () => clearInterval(t);
  }, [qc]);
  return (
    <div className="card mx-auto mt-10 max-w-md space-y-2 text-center">
      <h1 className="text-xl font-bold">Waiting for approval</h1>
      <p className="text-sm text-slate-600 dark:text-slate-400">
        You are signed in as <strong>{me.email}</strong>. An administrator of this DownTube instance has to approve your
        request before you can watch shared videos. This page opens the Shared section by itself once you are approved.
      </p>
    </div>
  );
}
