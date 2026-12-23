/**
 * Purpose: "Chris Parker forecast" paste box: stores one MWXC email in the
 *   routing service's drop folder, the same place the Gmail grab writes.
 * Version: v1 (2026-12-23)
 * Scope: PRODUCTION - passage-planner web UI.
 * Architecture: Child of App.tsx (collapsible section). POST /api/parker saves
 *   the text (git-ignored var/parker/drop/); GET /api/parker shows the newest
 *   email's age and how it parsed. Briefing section 3d and the weather
 *   dashboard use the newest email inside the freshness window.
 * Invocation: imported by App.tsx; built with `npm run build`.
 */
import { useCallback, useEffect, useState } from 'react'

const API_BASE = `${import.meta.env.BASE_URL}api`

interface Status {
  latest: {
    received_utc: string
    source: string
    age_hours: number
    fresh: boolean
    parsed: boolean
    confidence: number
    notes: string[]
  } | null
  window_hours: number
}

export default function ParkerPanel() {
  const [text, setText] = useState('')
  const [status, setStatus] = useState<Status | null>(null)
  const [msg, setMsg] = useState('')

  const load = useCallback(() => {
    fetch(`${API_BASE}/parker`)
      .then((r) => r.json())
      .then(setStatus)
      .catch(() => setStatus(null))
  }, [])
  useEffect(load, [load])

  const save = async () => {
    setMsg('')
    const r = await fetch(`${API_BASE}/parker`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text }),
    })
    const j = await r.json()
    if (!r.ok) {
      setMsg(`Not saved: ${j.detail ?? r.status}`)
      return
    }
    setMsg(
      j.parsed
        ? `Saved. Understood (confidence ${j.confidence}); peak wind ${j.peak_wind_kn} kn.`
        : `Saved, but NOT parsed - format changed (${(j.notes as string[]).join('; ') || 'unrecognised'}). ` +
            `His text will be shown as received; no wind comparison.`,
    )
    setText('')
    load()
  }

  const l = status?.latest
  return (
    <div>
      <p>
        {l
          ? `Newest on file: ${l.received_utc.slice(0, 16).replace('T', ' ')} UTC (${l.age_hours} h old, ${l.source}); ` +
            `${l.fresh ? 'used' : `older than ${status?.window_hours} h - not used`}; ` +
            `${l.parsed ? 'parsed' : 'NOT parsed - format changed'}.`
          : 'No Parker email on file.'}
      </p>
      <textarea
        rows={8}
        style={{ width: '100%' }}
        placeholder="Paste the whole Wx Update email text here"
        value={text}
        onChange={(e) => setText(e.target.value)}
      />
      <div>
        <button type="button" disabled={!text.trim()} onClick={save}>
          Save Parker forecast
        </button>{' '}
        {msg}
      </div>
    </div>
  )
}
