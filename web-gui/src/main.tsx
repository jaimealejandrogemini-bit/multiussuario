import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import AppNuevo from './AppNuevo.tsx'

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <AppNuevo />
  </StrictMode>,
)
