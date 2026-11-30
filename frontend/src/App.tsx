// App shell + client-side routing (react-router-dom).
// The Layout renders the persistent sidebar + top bar and an <Outlet> for the
// active route. "/" is the home page (Dashboard). Each stock has its own URL
// at /stock/:ticker so links are shareable and indexable.

import { Component, lazy, Suspense, useState, type ReactNode } from 'react'
import { Navigate, Outlet, Route, Routes, useLocation } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { Sidebar } from './components/Sidebar'
import { TopBar } from './components/TopBar'
import { Footer } from './components/Footer'
import { DashboardPage } from './pages/DashboardPage'
import { usePageSeo } from './lib/seo'
import { CLASSIC_VSA_ENABLED } from './lib/methodStatus'

// Keep the dashboard ready on the first load. Charts, portfolio tools and the
// Markdown reader/articles are downloaded only when their route is opened.
const JournalPage = lazy(() => import('./pages/JournalPage').then(m => ({ default: m.JournalPage })))
const PortfolioPage = lazy(() => import('./pages/PortfolioPage').then(m => ({ default: m.PortfolioPage })))
const ChartsPage = lazy(() => import('./pages/ChartsPage').then(m => ({ default: m.ChartsPage })))
const ScannerPage = lazy(() => import('./pages/ScannerPage').then(m => ({ default: m.ScannerPage })))
const SectorHeatmapPage = lazy(() => import('./pages/SectorHeatmapPage').then(m => ({ default: m.SectorHeatmapPage })))
const VolumeSurgePage = lazy(() => import('./pages/VolumeSurgePage').then(m => ({ default: m.VolumeSurgePage })))
const CapexPage = lazy(() => import('./pages/CapexPage').then(m => ({ default: m.CapexPage })))
const LongTermPage = lazy(() => import('./pages/LongTermPage').then(m => ({ default: m.LongTermPage })))
const FiltersPage = lazy(() => import('./pages/FiltersPage').then(m => ({ default: m.FiltersPage })))
const SettingsPage = lazy(() => import('./pages/SettingsPage').then(m => ({ default: m.SettingsPage })))
const SystemPage = lazy(() => import('./pages/SystemPage').then(m => ({ default: m.SystemPage })))
const HelpPage = lazy(() => import('./pages/HelpPage').then(m => ({ default: m.HelpPage })))
const VsaKompendiumPage = lazy(() => import('./pages/VsaKompendiumPage').then(m => ({ default: m.VsaKompendiumPage })))
const EducationPage = lazy(() => import('./pages/EducationPage').then(m => ({ default: m.EducationPage })))
const EducationArticlePage = lazy(() => import('./pages/EducationArticlePage').then(m => ({ default: m.EducationArticlePage })))
const LegalPage = lazy(() => import('./pages/LegalPage').then(m => ({ default: m.LegalPage })))
const LoginPage = lazy(() => import('./pages/LoginPage').then(m => ({ default: m.LoginPage })))

// A tab opened before a deployment may ask for an old page chunk. Keep the
// navigation available and let the reader reload the current build explicitly.
class PageBoundary extends Component<{ children: ReactNode; fallback: ReactNode }, { failed: boolean }> {
  state = { failed: false }
  static getDerivedStateFromError() { return { failed: true } }
  render() { return this.state.failed ? this.props.fallback : this.props.children }
}

/** Translation key (under `pageTitles`) for the top-bar title of the current path. */
function titleKeyForPath(pathname: string): string {
  if (pathname === '/') return 'pageTitles.dashboard'
  if (pathname.startsWith('/journal')) return 'journal.title'
  if (pathname.startsWith('/portfolio')) return 'portfolio.title'
  if (pathname.startsWith('/scanner')) return 'pageTitles.scanner'
  if (pathname.startsWith('/heatmap')) return 'pageTitles.heatmap'
  if (pathname.startsWith('/volume-surge')) return 'pageTitles.volumeSurge'
  if (pathname.startsWith('/capex')) return 'pageTitles.investment'
  if (pathname.startsWith('/long-term')) return 'pageTitles.longTerm'
  if (pathname.startsWith('/stock/')) return 'pageTitles.stock'
  if (pathname.startsWith('/filters')) return 'pageTitles.filters'
  if (pathname.startsWith('/settings')) return 'pageTitles.settings'
  if (pathname.startsWith('/system')) return 'pageTitles.system'
  if (pathname.startsWith('/help')) return 'pageTitles.help'
  if (pathname.startsWith('/education')) return 'pageTitles.education'
  if (pathname.startsWith('/legal')) return 'pageTitles.legal'
  if (pathname.startsWith('/login')) return 'pageTitles.login'
  return 'pageTitles.app'
}

function Layout() {
  const [menuOpen, setMenuOpen] = useState(false)
  const { pathname } = useLocation()
  const { t } = useTranslation()

  // Keep the document title + meta description in sync with the active route.
  usePageSeo(pathname)

  return (
    <div className="flex h-screen overflow-hidden bg-slate-950 text-slate-100">
      <Sidebar open={menuOpen} onClose={() => setMenuOpen(false)} />

      <div className="flex min-w-0 flex-1 flex-col">
        <TopBar
          title={t(titleKeyForPath(pathname))}
          onMenuClick={() => setMenuOpen(true)}
        />

        <main className="min-h-0 flex-1 overflow-y-auto">
          <PageBoundary key={pathname} fallback={
            <div role="alert" className="space-y-3 p-6 text-sm text-slate-400">
              <p>{t('common.pageLoadError')}</p>
              <button type="button" className="text-emerald-400 underline" onClick={() => window.location.reload()}>
                {t('common.reload')}
              </button>
            </div>
          }>
            <Suspense fallback={<p role="status" className="p-6 text-sm text-slate-400">{t('common.loading')}</p>}>
              <Outlet />
            </Suspense>
          </PageBoundary>
          {/* Legal notice + publisher contact, on every page. */}
          <Footer />
        </main>
      </div>
    </div>
  )
}

export default function App() {
  return (
    <Routes>
      <Route element={<Layout />}>
        {/* Home / main page */}
        <Route index element={<DashboardPage />} />
        {/* /dashboard is an alias for the home page */}
        <Route path="dashboard" element={<Navigate to="/" replace />} />
        <Route path="journal" element={<JournalPage />} />
        <Route path="portfolio" element={<PortfolioPage />} />
        <Route path="scanner" element={CLASSIC_VSA_ENABLED ? <ScannerPage /> : <Navigate to="/" replace />} />
        <Route path="heatmap" element={<SectorHeatmapPage />} />
        <Route path="volume-surge" element={<VolumeSurgePage />} />
        <Route path="capex" element={<CapexPage />} />
        <Route path="long-term" element={<LongTermPage />} />
        <Route path="stock/:ticker" element={<ChartsPage />} />
        <Route path="filters" element={<FiltersPage />} />
        <Route path="settings" element={<SettingsPage />} />
        <Route path="system" element={<SystemPage />} />
        <Route path="help" element={<HelpPage />} />
        {/* Education section (agent/ROADMAP.md #32). The Kompendium used to
            live at /vsa-kompendium; that address keeps working as a redirect. */}
        <Route path="education" element={<EducationPage />} />
        <Route path="education/vsa-kompendium" element={<VsaKompendiumPage />} />
        <Route path="education/:slug" element={<EducationArticlePage />} />
        <Route path="education/*" element={<Navigate to="/education" replace />} />
        <Route
          path="vsa-kompendium"
          element={<Navigate to="/education/vsa-kompendium" replace />}
        />
        <Route path="legal" element={<LegalPage />} />
        {/* Sign in / create an account. Optional: every other page works
            signed out, so this is a normal page, not a gate. */}
        <Route path="login" element={<LoginPage />} />
        {/* Unknown paths fall back to the home page */}
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  )
}
