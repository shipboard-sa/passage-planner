/**
 * Purpose: Departure-trade page - pick a route and window, run the departure sweep on two
 *   models plus the ECMWF/GFS ensembles, and compare departure times in a grid and a chart.
 * Version: v1 (2026-12-23) - RT-D-25..28, TODO-430.
 * Scope: PRODUCTION - passage-planner web frontend (departure.html).
 * Architecture: POST /api/departure-trade starts a background job; GET /api/departure-trade/{id}
 *   is polled until it finishes. Static SVG chart and table, no map and no animation (the
 *   animated-map non-goal stands). Advisory badges inform and never hide or disable a row.
 * Invocation: mounted by departure-main.tsx; reached from the briefing form's header link.
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import './DepartureTrade.css'

const API_BASE = `${import.meta.env.BASE_URL}api`

interface Spread { p10: number; p50: number; p90: number }
interface Row {
  eta: string; duration_h: number; peak_wind_kn: number
  peak_wave_hs_ft: number | null; peak_wave_period_s: number | null
  motor_h: number; fuel_gal: number; fuel_shortfall: boolean; sail_pct: number
  warnings: number; over_wind: boolean; over_seas: boolean
}
interface Ensemble {
  n_members: number
  peak_wind_kn?: Spread; duration_h?: Spread
  arrival?: { p10: string; p50: string; p90: string }
  worst_case?: { percentile: number; peak_wind_kn: number; duration_h: number; arrival: string }
  share_wind_over?: number
}
interface Advisory { kind: string; text: string }
interface Departure {
  depart: string
  rows: Record<string, Row>
  ensemble: Record<string, Ensemble>
  worst_case: Ensemble['worst_case'] | null
  advisories: Advisory[]
}
interface TradeResult {
  route_name: string
  window: { start: string; end: string }
  thresholds: { wind_kn: number; seas_ft: number; worst_case_percentile: number }
  models: string[]
  ensemble_models: string[]
  departures: Departure[]
  failures: { depart: string; model: string; error: string }[]
  ensemble_errors: Record<string, string>
  notes: string[]
}
interface Job {
  id: string; status: string; phase: string; done: number; total: number
  error: string | null; result: TradeResult | null
}

const LABEL: Record<string, string> = {
  gfs_seamless: 'GFS', ecmwf_ifs025: 'ECMWF', gfs025: 'GFS ensemble (31)',
}
const ENS_LABEL: Record<string, string> = {
  ecmwf_ifs025: 'ECMWF ensemble (51)', gfs025: 'GFS ensemble (31)',
}
// Fixed colours per series (validated against both light and dark panels).
const COLOR: Record<string, string> = {
  gfs_seamless: '#2f6fed', ecmwf_ifs025: '#d9730d', gfs025: '#1a9a6b', all: '#7a4ec9',
}

const fmtTime = (iso: string) => {
  const d = new Date(iso)
  return d.toLocaleString([], { weekday: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
}
const tzAbbr = () =>
  new Intl.DateTimeFormat([], { timeZoneName: 'short' }).formatToParts(new Date())
    .find((p) => p.type === 'timeZoneName')?.value ?? ''

function WindChart({ r }: { r: TradeResult }) {
  const W = 1000, H = 300, L = 46, R = 14, T = 14, B = 36
  const deps = r.departures
  if (deps.length < 2) return null
  const xs = deps.map((d) => new Date(d.depart).getTime())
  const x0 = xs[0], x1 = xs[xs.length - 1]
  const vals: number[] = [r.thresholds.wind_kn]
  deps.forEach((d) => {
    Object.values(d.rows).forEach((row) => vals.push(row.peak_wind_kn))
    Object.values(d.ensemble).forEach((e) => {
      if (e.peak_wind_kn) vals.push(e.peak_wind_kn.p10, e.peak_wind_kn.p90)
    })
  })
  const yMax = Math.ceil((Math.max(...vals) + 2) / 5) * 5
  const X = (t: number) => L + ((t - x0) / (x1 - x0)) * (W - L - R)
  const Y = (v: number) => T + (1 - v / yMax) * (H - T - B)
  const line = (pts: [number, number][]) =>
    pts.map(([t, v], i) => `${i ? 'L' : 'M'}${X(t).toFixed(1)},${Y(v).toFixed(1)}`).join(' ')
  const ticks = Array.from({ length: yMax / 5 + 1 }, (_, i) => i * 5)
  return (
    <div className="dt-chart">
      <svg viewBox={`0 0 ${W} ${H}`} width="100%" role="img"
           aria-label="Peak wind versus departure time, per model">
        {ticks.map((v) => (
          <g key={v}>
            <line x1={L} x2={W - R} y1={Y(v)} y2={Y(v)} stroke="currentColor" opacity={0.12} />
            <text x={L - 6} y={Y(v) + 4} fontSize="11" textAnchor="end" fill="currentColor">{v}</text>
          </g>
        ))}
        <text x={12} y={T + 6} fontSize="11" fill="currentColor">kn</text>
        {deps.map((d, i) => (
          <text key={d.depart} x={X(xs[i])} y={H - B + 16} fontSize="10" textAnchor="middle"
                fill="currentColor">{fmtTime(d.depart)}</text>
        ))}
        <line x1={L} x2={W - R} y1={Y(r.thresholds.wind_kn)} y2={Y(r.thresholds.wind_kn)}
              stroke="#b3261e" strokeDasharray="6 4" />
        <text x={W - R} y={Y(r.thresholds.wind_kn) - 4} fontSize="11" textAnchor="end"
              fill="#b3261e">advisory {r.thresholds.wind_kn} kn</text>
        {r.ensemble_models.map((m) => {
          const pts = deps.map((d, i) => [xs[i], d.ensemble[m]] as const)
            .filter(([, e]) => e && e.peak_wind_kn)
          if (pts.length < 2) return null
          const up = pts.map(([t, e]) => [t, e!.peak_wind_kn!.p90] as [number, number])
          const dn = pts.map(([t, e]) => [t, e!.peak_wind_kn!.p10] as [number, number]).reverse()
          const path = line(up) + ' ' + line(dn).replace(/^M/, 'L') + ' Z'
          return <path key={m} d={path} fill={COLOR[m]} opacity={0.14} />
        })}
        {r.ensemble_models.map((m) => {
          const pts = deps.map((d, i) => [xs[i], d.ensemble[m]?.peak_wind_kn?.p50] as const)
            .filter((p): p is readonly [number, number] => p[1] !== undefined)
          return pts.length > 1
            ? <path key={`${m}-p50`} d={line(pts.map((p) => [p[0], p[1]]))} fill="none"
                    stroke={COLOR[m]} strokeWidth={1.5} strokeDasharray="2 3" /> : null
        })}
        {r.models.map((m) => {
          const pts = deps.map((d, i) => [xs[i], d.rows[m]?.peak_wind_kn] as const)
            .filter((p): p is readonly [number, number] => p[1] !== undefined)
          return pts.length > 0 ? (
            <g key={m}>
              <path d={line(pts.map((p) => [p[0], p[1]]))} fill="none" stroke={COLOR[m]}
                    strokeWidth={2.5} />
              {pts.map((p) => <circle key={p[0]} cx={X(p[0])} cy={Y(p[1])} r={3} fill={COLOR[m]} />)}
            </g>
          ) : null
        })}
      </svg>
      <div className="dt-legend">
        {r.models.map((m) => (
          <span key={m}><i className="dt-swatch" style={{ background: COLOR[m] }} />
            {LABEL[m] ?? m} (deterministic peak wind)</span>
        ))}
        {r.ensemble_models.map((m) => (
          <span key={m}><i className="dt-swatch" style={{ background: COLOR[m], opacity: 0.35 }} />
            {ENS_LABEL[m] ?? m} p10–p90 band, dotted = median</span>
        ))}
      </div>
    </div>
  )
}

export function DepartureTrade() {
  const [route, setRoute] = useState<File | null>(null)
  const [depart, setDepart] = useState('')
  const [windowDays, setWindowDays] = useState('5')
  const [stepHours, setStepHours] = useState('6')
  const [job, setJob] = useState<Job | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const timer = useRef<number | null>(null)

  const poll = useCallback(async (id: string) => {
    try {
      const res = await fetch(`${API_BASE}/departure-trade/${id}`)
      if (!res.ok) throw new Error(`Poll failed (${res.status})`)
      const snap: Job = await res.json()
      setJob(snap)
      if (snap.status === 'running') {
        timer.current = window.setTimeout(() => poll(id), 2000)
      } else {
        setBusy(false)
        if (snap.error) setError(snap.error)
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
      setBusy(false)
    }
  }, [])

  useEffect(() => () => { if (timer.current) window.clearTimeout(timer.current) }, [])

  // Re-open a saved result: departure.html?job=<id>
  useEffect(() => {
    const id = new URLSearchParams(window.location.search).get('job')
    if (id) { setBusy(true); poll(id) }
  }, [poll])

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!route) return
    const form = new FormData()
    form.append('route', route)
    form.append('depart', depart)
    form.append('window_days', windowDays)
    form.append('step_hours', stepHours)
    setBusy(true); setError(null); setJob(null)
    try {
      const res = await fetch(`${API_BASE}/departure-trade`, { method: 'POST', body: form })
      const body = await res.json().catch(() => null)
      if (!res.ok) throw new Error(body?.detail ?? `Request failed (${res.status})`)
      poll(body.id)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
      setBusy(false)
    }
  }

  const r = job?.result ?? null
  const cols = r ? r.models : []
  const ensCols = r ? r.ensemble_models : []

  return (
    <div className="dt">
      <div className="dt-head">
        <h1>Departure Trade</h1>
        <a href={`${import.meta.env.BASE_URL}`}>← Passage Briefing</a>
      </div>
      <p className="dt-sub">
        The same route solved at every candidate departure on two models, with the ECMWF and GFS
        ensemble spread. Notes are advisory: every departure stays listed.
      </p>
      <form onSubmit={submit}>
        <label>Route (GPX)
          <input type="file" accept=".gpx" required
                 onChange={(e) => setRoute(e.target.files?.[0] ?? null)} />
        </label>
        <label>First departure (local time at WP1)
          <input type="datetime-local" required value={depart}
                 onChange={(e) => setDepart(e.target.value)} />
        </label>
        <label>Window (days)
          <input type="number" min="0.25" max="10" step="0.25" value={windowDays}
                 onChange={(e) => setWindowDays(e.target.value)} />
        </label>
        <label>Step (hours)
          <input type="number" min="1" max="24" step="1" value={stepHours}
                 onChange={(e) => setStepHours(e.target.value)} />
        </label>
        <button type="submit" disabled={busy || !route || !depart}>
          {busy ? 'Running…' : 'Compare departures'}
        </button>
      </form>
      {error && <div className="dt-error">{error}</div>}
      {job && job.status === 'running' && (
        <div className="dt-progress">
          {job.phase === 'sweep'
            ? `Solving departures… ${job.done} of ${job.total || '?'} (paced to stay under the weather service's limit)`
            : 'Fetching ensemble members…'}
        </div>
      )}

      {r && (
        <>
          <h2>{r.route_name}</h2>
          <p className="dt-small">
            Times in this browser's zone ({tzAbbr()}). Worst case = p{r.thresholds.worst_case_percentile} of the
            ensemble members. Advisory limits: wind {r.thresholds.wind_kn} kn, seas {r.thresholds.seas_ft} ft.
          </p>
          <WindChart r={r} />
          <div className="dt-scroll">
            <table>
              <thead>
                <tr>
                  <th>Depart</th>
                  {cols.map((m) => <th key={m}>{LABEL[m] ?? m}<div className="dt-small">arrival · peak wind</div></th>)}
                  {ensCols.map((m) => <th key={m}>{ENS_LABEL[m] ?? m}<div className="dt-small">peak wind p10 / p50 / p90</div></th>)}
                  {ensCols.length > 0 && <th>Worst case<div className="dt-small">p{r.thresholds.worst_case_percentile}, all members</div></th>}
                  <th>Advisory</th>
                </tr>
              </thead>
              <tbody>
                {r.departures.map((d) => (
                  <tr key={d.depart}>
                    <td className="dt-dep">{fmtTime(d.depart)}</td>
                    {cols.map((m) => {
                      const row = d.rows[m]
                      if (!row) return <td key={m} className="dt-small">no forecast</td>
                      return (
                        <td key={m}>
                          <div className="dt-big">{fmtTime(row.eta)}</div>
                          <div className={row.over_wind ? 'dt-over' : ''}>
                            {row.peak_wind_kn.toFixed(0)} kn peak · {row.duration_h.toFixed(0)} h
                          </div>
                          <div className={`dt-small ${row.over_seas ? 'dt-over' : ''}`}>
                            {row.peak_wave_hs_ft === null ? 'seas n/a'
                              : `seas ${row.peak_wave_hs_ft.toFixed(0)} ft`}
                            {row.peak_wave_period_s !== null && ` @ ${row.peak_wave_period_s.toFixed(0)} s`}
                            {' · '}motor {row.motor_h.toFixed(0)} h · {row.fuel_gal.toFixed(0)} gal
                            {row.fuel_shortfall && ' · FUEL SHORT'}
                          </div>
                        </td>
                      )
                    })}
                    {ensCols.map((m) => {
                      const e = d.ensemble[m]
                      if (!e || !e.n_members || !e.peak_wind_kn || !e.arrival)
                        return <td key={m} className="dt-small">{r.ensemble_errors[m] ? 'unavailable' : 'no members'}</td>
                      return (
                        <td key={m}>
                          <div className="dt-big">
                            {e.peak_wind_kn.p10.toFixed(0)} / {e.peak_wind_kn.p50.toFixed(0)} / {e.peak_wind_kn.p90.toFixed(0)} kn
                          </div>
                          <div className="dt-small">
                            arrive {fmtTime(e.arrival.p10)} – {fmtTime(e.arrival.p90)} (median {fmtTime(e.arrival.p50)})
                          </div>
                          <div className="dt-small">
                            {e.duration_h!.p10.toFixed(0)} / {e.duration_h!.p50.toFixed(0)} / {e.duration_h!.p90.toFixed(0)} h · {e.n_members} members
                          </div>
                        </td>
                      )
                    })}
                    {ensCols.length > 0 && (
                      <td>
                        {d.worst_case ? (
                          <>
                            <div className="dt-big">{d.worst_case.peak_wind_kn.toFixed(0)} kn</div>
                            <div className="dt-small">
                              {d.worst_case.duration_h.toFixed(0)} h · arrive {fmtTime(d.worst_case.arrival)}
                            </div>
                          </>
                        ) : <span className="dt-small">n/a</span>}
                      </td>
                    )}
                    <td>
                      {d.advisories.map((a) => (
                        <div key={a.kind}>
                          <span className="dt-badge">{a.kind === 'wind' ? `wind > ${r.thresholds.wind_kn} kn` : `seas > ${r.thresholds.seas_ft} ft`}</span>
                          <p className="dt-advisory">{a.text}</p>
                        </div>
                      ))}
                      {d.advisories.length === 0 && <span className="dt-small">none</span>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="dt-notes">
            {r.notes.map((n) => <p key={n}>{n}</p>)}
            {Object.entries(r.ensemble_errors).map(([m, msg]) => (
              <p key={m} className="dt-over">{ENS_LABEL[m] ?? m} unavailable: {msg}</p>
            ))}
            {r.failures.length > 0 && (
              <p className="dt-over">{r.failures.length} forecast fetch(es) failed (a missing cell above reads "no forecast"); try again in a few minutes.</p>
            )}
          </div>
        </>
      )}
    </div>
  )
}
