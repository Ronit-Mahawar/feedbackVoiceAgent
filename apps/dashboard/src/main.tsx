import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import App from './App.tsx'
import { ThemeProvider } from './lib/theme'

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    {/* Light, dark or the computer's setting (D73); the switch is in the sidebar. */}
    <ThemeProvider>
      <App />
    </ThemeProvider>
  </StrictMode>,
)
