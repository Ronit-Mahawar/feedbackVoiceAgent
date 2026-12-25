import { UserButton } from '@clerk/react'
import { NavLink, Outlet } from 'react-router'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Skeleton } from '@/components/ui/skeleton'
import { Building2, LayoutDashboard, Megaphone, Mic, PhoneCall, TriangleAlert, Users, type LucideIcon } from 'lucide-react'
import { ThemeSwitch } from '@/components/theme-switch'
import { ApiError, useApiQuery } from '@/lib/api'
import type { Me } from '@/lib/types'
import { cn } from '@/lib/utils'

export function Logo() {
  return (
    <span className="flex items-center gap-2 font-heading text-xl">
      <svg width="22" height="22" viewBox="0 0 22 22" aria-hidden="true">
        {[0, 1, 2, 3].flatMap((r) => [0, 1, 2, 3].map((c) => (
          <rect key={`${r}${c}`} x={2 + c * 4.5} y={2 + r * 4.5} width="3" height="3" rx="0.6"
            fill={r === 1 && c === 2 ? 'var(--brand)' : 'currentColor'} opacity={r === 3 && c > 1 ? 0 : 1} />
        )))}
      </svg>
      charcha
    </span>
  )
}

// The account menu takes its colours from the page, so it follows light and dark too (D73).
const accountMenuLook = {
  variables: {
    colorBackground: 'var(--popover)',
    colorForeground: 'var(--popover-foreground)',
    colorMutedForeground: 'var(--muted-foreground)',
    colorMuted: 'var(--muted)',
    colorNeutral: 'var(--foreground)',
    colorBorder: 'var(--border)',
    colorInput: 'var(--background)',
    colorInputForeground: 'var(--foreground)',
    colorPrimary: 'var(--brand)',
    colorRing: 'var(--ring)',
    colorDanger: 'var(--neg)',
  },
}

function AccountButton() {
  return <UserButton appearance={accountMenuLook} userProfileProps={{ appearance: accountMenuLook }} />
}

type NavItem = { to: string; label: string; icon: LucideIcon; end?: boolean }

// Grouped like other call platforms' dashboards (D70): results first, then setup, then testing.
const groups: { title: string; items: NavItem[] }[] = [
  { title: 'Results', items: [
    { to: '/', label: 'Overview', icon: LayoutDashboard, end: true },
    { to: '/calls', label: 'Calls', icon: PhoneCall },
    { to: '/escalations', label: 'Escalations', icon: TriangleAlert },
  ] },
  { title: 'Setup', items: [
    { to: '/company', label: 'Company', icon: Building2 },
    { to: '/campaigns', label: 'Campaigns', icon: Megaphone },
    { to: '/customers', label: 'Customers', icon: Users },
  ] },
  { title: 'Try it', items: [{ to: '/talk', label: 'Test call', icon: Mic }] },
]

function NavItems({ compact = false }: { compact?: boolean }) {
  return (
    <>
      {groups.map((g) => (
        <div key={g.title} className={compact ? 'contents' : 'space-y-0.5'}>
          {!compact && <div className="px-3 pt-4 pb-1 font-mono text-[10px] tracking-wider text-muted-foreground uppercase">{g.title}</div>}
          {g.items.map((l) => (
            <NavLink key={l.to} to={l.to} end={l.end}
              className={({ isActive }) => cn(
                'flex shrink-0 items-center gap-2.5 rounded-md px-3 py-2 text-sm text-muted-foreground transition-colors hover:bg-sidebar-accent hover:text-foreground',
                isActive && 'bg-sidebar-accent font-medium text-foreground',
              )}>
              <l.icon className="size-4" aria-hidden="true" />
              {l.label}
            </NavLink>
          ))}
        </div>
      ))}
    </>
  )
}

/** Signed in with Clerk; now check the API lets this email in, then show the app. */
export function Layout() {
  const me = useApiQuery<Me>('/api/me')
  // The page loads its data at the same time as /api/me instead of after it (D70): a refused
  // login fails both, and the page shows the same message.
  const ready = !me.error

  return (
    <div className="flex min-h-svh bg-background">
      <aside className="sticky top-0 hidden h-svh w-60 shrink-0 flex-col border-r border-sidebar-border bg-sidebar md:flex">
        <div className="flex h-16 items-center px-5"><Logo /></div>
        <nav className="flex-1 overflow-y-auto px-2" aria-label="Main"><NavItems /></nav>
        <div className="space-y-3 border-t border-sidebar-border p-3 text-xs text-muted-foreground">
          <div className="flex items-center justify-between pl-1">
            <span>Theme</span>
            <ThemeSwitch />
          </div>
          <div className="flex items-center gap-2.5">
            <AccountButton />
            <span className="min-w-0 truncate" title={me.data?.email}>{me.data?.email}</span>
          </div>
        </div>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-10 flex h-14 items-center gap-3 border-b bg-background/90 px-4 backdrop-blur md:hidden">
          <Logo />
          <div className="ml-auto flex items-center gap-3"><ThemeSwitch /><AccountButton /></div>
        </header>
        <nav className="flex gap-1 overflow-x-auto border-b px-2 py-1.5 md:hidden" aria-label="Main"><NavItems compact /></nav>

        <main className="mx-auto w-full max-w-7xl space-y-6 px-4 py-6 sm:px-8 sm:py-8">
          {me.error && <AccessProblem error={me.error} />}
          {me.data?.is_demo && (
            <Alert>
              <AlertTitle>Demo data</AlertTitle>
              <AlertDescription>
                These calls and their feedback are hand-written samples (<code>python -m db.demo</code>), not real extractions.
              </AlertDescription>
            </Alert>
          )}
          {ready && <Outlet />}
        </main>
      </div>
    </div>
  )
}

export function AccessProblem({ error }: { error: Error }) {
  const e = error instanceof ApiError ? error : new ApiError(0, 'error', error.message)
  const title = {
    not_allowed: "You don't have access",
    no_email_claim: 'Login needs one more setting',
    login_not_configured: "Login isn't set up on the API",
    api_unreachable: 'The API is not running',
  }[e.code] ?? 'Something went wrong'
  return (
    <Alert variant={e.status === 403 ? 'default' : 'destructive'} className="max-w-2xl">
      <AlertTitle>{title}</AlertTitle>
      <AlertDescription>
        <p>{e.message}</p>
        {e.code === 'not_allowed' && <p>Ask the owner to add your email to <code>ALLOWED_EMAILS</code>, or sign in with another account.</p>}
      </AlertDescription>
    </Alert>
  )
}

export function Loading() {
  return (
    <div className="space-y-6" aria-busy="true" aria-label="Loading">
      <div className="space-y-2"><Skeleton className="h-8 w-56" /><Skeleton className="h-4 w-96 max-w-full" /></div>
      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">{[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-24" />)}</div>
      <Skeleton className="h-72 w-full" />
    </div>
  )
}
