import { UserButton } from '@clerk/react'
import { NavLink, Outlet } from 'react-router'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Skeleton } from '@/components/ui/skeleton'
import { ApiError, useApiQuery } from '@/lib/api'
import type { Me } from '@/lib/types'
import { cn } from '@/lib/utils'

export function Logo() {
  return (
    <span className="flex items-center gap-2 font-heading text-xl">
      <svg width="22" height="22" viewBox="0 0 22 22" aria-hidden="true">
        {[0, 1, 2, 3].flatMap((r) => [0, 1, 2, 3].map((c) => (
          <rect key={`${r}${c}`} x={2 + c * 4.5} y={2 + r * 4.5} width="3" height="3" rx="0.6"
            fill={r === 1 && c === 2 ? '#e8823a' : 'currentColor'} opacity={r === 3 && c > 1 ? 0 : 1} />
        )))}
      </svg>
      charcha
    </span>
  )
}

const links = [
  { to: '/', label: 'Overview', end: true },
  { to: '/escalations', label: 'Escalations' },
  { to: '/campaigns', label: 'Campaigns' },
  { to: '/customers', label: 'Customers' },
  { to: '/talk', label: 'Talk' },
]

/** Signed in with Clerk; now check the API lets this email in, then show the app. */
export function Layout() {
  const me = useApiQuery<Me>('/api/me')

  return (
    <div className="min-h-svh">
      <header className="sticky top-0 z-10 border-b bg-background/85 backdrop-blur">
        <div className="mx-auto flex h-14 max-w-7xl items-center gap-3 px-4 sm:gap-8 sm:px-6">
          <Logo />
          <nav className="flex min-w-0 gap-0.5 overflow-x-auto text-sm sm:gap-1">
            {me.data && links.map((l) => (
              <NavLink key={l.to} to={l.to} end={l.end}
                className={({ isActive }) => cn('shrink-0 rounded-md px-2 py-1.5 sm:px-3 text-muted-foreground hover:bg-muted hover:text-foreground',
                  isActive && 'bg-muted text-foreground')}>
                {l.label}
              </NavLink>
            ))}
          </nav>
          <div className="ml-auto flex items-center gap-3 text-sm text-muted-foreground">
            {me.data && <span className="hidden sm:inline">{me.data.email}</span>}
            <UserButton />
          </div>
        </div>
      </header>
      <main className="mx-auto max-w-7xl space-y-6 px-4 py-8 sm:px-6">
        {me.isPending && <Skeleton className="h-40 w-full" />}
        {me.error && <AccessProblem error={me.error} />}
        {me.data?.is_demo && (
          <Alert>
            <AlertTitle>Demo data</AlertTitle>
            <AlertDescription>
              These calls and their feedback are hand-written samples (<code>python -m db.demo</code>), not real extractions.
            </AlertDescription>
          </Alert>
        )}
        {me.data && <Outlet />}
      </main>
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
  return <div className="grid gap-4 md:grid-cols-3">{[0, 1, 2].map((i) => <Skeleton key={i} className="h-32" />)}</div>
}
