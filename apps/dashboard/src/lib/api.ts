// Talks to the FastAPI JSON API (web/app.py). Every request carries the Clerk session token;
// the API checks it and the email allow-list (web/auth.py).
import { useAuth } from '@clerk/react'
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useCallback } from 'react'

const BASE = (import.meta.env.VITE_API_URL as string | undefined)?.replace(/\/$/, '') ?? ''

export class ApiError extends Error {
  status: number
  code: string
  problems: string[]
  constructor(status: number, code: string, message: string, problems: string[] = []) {
    super(message)
    this.status = status
    this.code = code
    this.problems = problems
  }
}

type Detail = string | { code?: string; message?: string; problems?: string[] } | undefined

async function toError(res: Response): Promise<ApiError> {
  let detail: Detail
  try {
    detail = ((await res.json()) as { detail?: Detail }).detail
  } catch {
    detail = undefined
  }
  if (typeof detail === 'object' && detail) {
    return new ApiError(res.status, detail.code ?? 'error', detail.message ?? res.statusText, detail.problems ?? [])
  }
  return new ApiError(res.status, 'error', detail ?? `Request failed (${res.status})`)
}

export function useApi() {
  const { getToken } = useAuth()
  return useCallback(
    async <T>(path: string, init: { method?: string; body?: unknown } = {}): Promise<T> => {
      const token = await getToken()
      let res: Response
      try {
        res = await fetch(BASE + path, {
          method: init.method ?? 'GET',
          headers: {
            ...(token ? { Authorization: `Bearer ${token}` } : {}),
            ...(init.body !== undefined ? { 'Content-Type': 'application/json' } : {}),
          },
          body: init.body !== undefined ? JSON.stringify(init.body) : undefined,
        })
      } catch {
        throw new ApiError(0, 'api_unreachable', "Can't reach the API. Start it with: uv run python -m web")
      }
      // Vite's proxy answers 502/504 when FastAPI isn't running.
      if (res.status === 502 || res.status === 504) {
        throw new ApiError(0, 'api_unreachable', "Can't reach the API. Start it with: uv run python -m web")
      }
      if (!res.ok) throw await toError(res)
      return (await res.json()) as T
    },
    [getToken],
  )
}

/** A file from the API (CSV export, a call's recording) as a blob, with the login token (D70). */
export function useApiBlob() {
  const { getToken } = useAuth()
  return useCallback(async (path: string): Promise<Blob> => {
    const token = await getToken()
    const res = await fetch(BASE + path, { headers: token ? { Authorization: `Bearer ${token}` } : {} })
    if (!res.ok) throw await toError(res)
    return res.blob()
  }, [getToken])
}

/** Saves a blob as a file in the browser's downloads. */
export function saveBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob)
  const a = Object.assign(document.createElement('a'), { href: url, download: filename })
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

/** `keepPrevious` (D71): while a changed filter loads, keep showing what's on screen instead of
 *  going back to placeholders. Only for pages whose key changes by filters, not by record. */
export function useApiQuery<T>(path: string, { keepPrevious = false, poll }: {
  keepPrevious?: boolean
  /** How often to refresh, given what's loaded: e.g. every few seconds while a call rings (D74). */
  poll?: (data: T | undefined) => number | false
} = {}) {
  const api = useApi()
  return useQuery({
    queryKey: [path],
    queryFn: () => api<T>(path),
    placeholderData: keepPrevious ? keepPreviousData : undefined,
    refetchInterval: poll ? (q) => poll(q.state.data) : undefined,
  })
}

/** A write that refreshes every cached read afterwards (the data is small). */
export function useApiMutation<TBody, TResult>(method: string, path: (body: TBody) => string, body?: (b: TBody) => unknown) {
  const api = useApi()
  const qc = useQueryClient()
  return useMutation<TResult, ApiError, TBody>({
    mutationFn: (b) => api<TResult>(path(b), { method, body: body ? body(b) : undefined }),
    onSuccess: () => qc.invalidateQueries(),
  })
}
