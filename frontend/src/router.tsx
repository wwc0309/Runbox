/** 路由分片，重型代码预览与瀑布图按需加载。 */
import { lazy, Suspense } from 'react'
import { Routes, Route, Navigate } from 'react-router-dom'
const Session = lazy(() => import('./pages/SessionPage'))
const Runs = lazy(() => import('./pages/RunsPage'))
const Run = lazy(() => import('./pages/RunPage'))
const Trace = lazy(() => import('./pages/TracePage'))
const Files = lazy(() => import('./pages/FilesPage'))
const Approvals = lazy(() => import('./pages/ApprovalsPage'))
const Registry = lazy(() => import('./pages/RegistryPage'))
const RegistryCompare = lazy(() => import('./pages/RegistryComparePage'))
const Settings = lazy(() => import('./pages/SettingsPage'))
const NotFound = lazy(() => import('./pages/NotFoundPage'))
/** 声明页面路由。
 * @returns 路由树
 */
export default function Router() {
  return (
    <Suspense
      fallback={
        <div className="pad">
          <div className="skeleton" />
        </div>
      }
    >
      <Routes>
        <Route path="/" element={<Navigate replace to="/sessions" />} />
        <Route path="/sessions" element={<Session />} />
        <Route path="/sessions/:sessionId" element={<Session />} />
        <Route path="/runs" element={<Runs />} />
        <Route path="/runs/:runId" element={<Run />} />
        <Route path="/runs/:runId/trace" element={<Trace />} />
        <Route path="/runs/:runId/files" element={<Files />} />
        <Route path="/approvals" element={<Approvals />} />
        <Route path="/registry" element={<Registry />} />
        <Route path="/registry/:registryRunId" element={<RegistryCompare />} />
        <Route path="/settings" element={<Settings />} />
        <Route path="*" element={<NotFound />} />
      </Routes>
    </Suspense>
  )
}
