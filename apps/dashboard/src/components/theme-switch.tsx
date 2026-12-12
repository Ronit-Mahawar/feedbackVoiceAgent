import { Monitor, Moon, Sun } from 'lucide-react'
import { useTheme } from 'next-themes'
import { cn } from '@/lib/utils'

const options = [
  { value: 'light', label: 'Light', icon: Sun },
  { value: 'dark', label: 'Dark', icon: Moon },
  { value: 'system', label: 'Match my computer', icon: Monitor },
] as const

/** Light, dark, or follow the computer's setting (D73). next-themes keeps the choice in this
 *  browser and sets the `dark` class on <html> before the page draws, so there is no flash. */
export function ThemeSwitch({ className }: { className?: string }) {
  const { theme = 'system', setTheme } = useTheme()
  return (
    <div role="group" aria-label="Theme"
      className={cn('inline-flex items-center gap-0.5 rounded-md border bg-background p-0.5', className)}>
      {options.map((o) => {
        const on = theme === o.value
        return (
          <button key={o.value} type="button" aria-pressed={on} aria-label={o.label} title={o.label}
            onClick={() => setTheme(o.value)}
            className={cn(
              'grid size-6 place-items-center rounded-sm text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring',
              on && 'bg-sidebar-accent text-foreground',
            )}>
            <o.icon className="size-3.5" aria-hidden="true" />
          </button>
        )
      })}
    </div>
  )
}
