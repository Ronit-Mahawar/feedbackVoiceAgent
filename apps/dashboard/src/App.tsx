import { ClerkProvider, Show, SignIn } from '@clerk/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { lazy, Suspense } from 'react'
import { BrowserRouter, Route, Routes } from 'react-router'
import { Layout, Loading, Logo } from '@/components/layout'
import { Toaster } from '@/components/ui/sonner'
import { ApiError } from '@/lib/api'
import { CallPage } from '@/pages/call'
import { CallsPage } from '@/pages/calls'
import { CampaignPage } from '@/pages/campaign'
import { CampaignsPage } from '@/pages/campaigns'
import { CompanyPage } from '@/pages/company'
import { CustomersPage } from '@/pages/customers'
import { EscalationsPage } from '@/pages/escalations'
import { OverviewPage } from '@/pages/overview'

// The call client (Daily) is big and only this page needs it, so it loads on first visit.
const TalkPage = lazy(() => import('@/pages/talk').then((m) => ({ default: m.TalkPage })))

const PUBLISHABLE_KEY = import.meta.env.VITE_CLERK_PUBLISHABLE_KEY as string | undefined

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 15_000,
      // Login and access errors won't fix themselves by retrying.
      retry: (n, e) => n < 2 && !(e instanceof ApiError && [0, 401, 403, 404, 503].includes(e.status)),
    },
  },
})

function Centered({ children }: { children: React.ReactNode }) {
  return (
    <div className="flex min-h-svh flex-col items-center justify-center gap-8 bg-[#1c1a19] p-6 text-[#f5f3ef]">
      <Logo />
      {children}
    </div>
  )
}

function SetupNeeded() {
  return (
    <Centered>
      <div className="max-w-md space-y-3 text-center text-sm text-[#f5f3ef]/80">
        <p className="font-heading text-2xl text-[#f5f3ef]">Login isn't set up yet</p>
        <p>Add your Clerk publishable key to <code>apps/dashboard/.env.local</code>:</p>
        <pre className="rounded-md bg-black/40 p-3 text-left text-xs">VITE_CLERK_PUBLISHABLE_KEY=pk_test_…</pre>
        <p>Then restart <code>pnpm dev:app</code>. The steps are in guide.md.</p>
      </div>
    </Centered>
  )
}

export default function App() {
  if (!PUBLISHABLE_KEY) return <SetupNeeded />
  return (
    <ClerkProvider publishableKey={PUBLISHABLE_KEY} afterSignOutUrl="/">
      <QueryClientProvider client={queryClient}>
        <BrowserRouter>
          <Show when="signed-out">
            <Centered><SignIn routing="hash" /></Centered>
          </Show>
          <Show when="signed-in">
            <Routes>
              <Route element={<Layout />}>
                <Route index element={<OverviewPage />} />
                <Route path="calls" element={<CallsPage />} />
                <Route path="calls/:id" element={<CallPage />} />
                <Route path="escalations" element={<EscalationsPage />} />
                <Route path="company" element={<CompanyPage />} />
                <Route path="campaigns" element={<CampaignsPage />} />
                <Route path="campaigns/:id" element={<CampaignPage />} />
                <Route path="customers" element={<CustomersPage />} />
                <Route path="talk" element={<Suspense fallback={<Loading />}><TalkPage /></Suspense>} />
              </Route>
            </Routes>
          </Show>
          <Toaster position="bottom-right" />
        </BrowserRouter>
      </QueryClientProvider>
    </ClerkProvider>
  )
}
