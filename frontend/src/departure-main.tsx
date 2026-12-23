/**
 * Purpose: entry point of the departure-trade page (departure.html).
 * Version: v1 (2026-12-23) - RT-D-25, TODO-430.
 * Scope: PRODUCTION - passage-planner web frontend, third page of the multi-page Vite build.
 * Architecture: mounts DepartureTrade.tsx; index.css supplies the shared colour variables.
 * Invocation: loaded by departure.html; built with `npm run build`.
 */
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import { DepartureTrade } from './DepartureTrade'

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <DepartureTrade />
  </StrictMode>,
)
