import { useCallback, useEffect, useRef, useState } from 'react'

const API_BASE = `${import.meta.env.BASE_URL}api`

// --- Types ---

interface IsobarPath {
  level: number
  paths: number[][][] // [[[lat,lon],...],...]
}
interface PressureCenter {
  type: 'H' | 'L'
  lat: number
  lon: number
  pressure: number
}
interface WindGrid {
  lats: number[]
  lons: number[]
  speed_kn: (number | null)[][]
  from_deg: (number | null)[][]
}
interface PressureGrid {
  lats: number[]
  lons: number[]
  hpa: (number | null)[][]
}
interface DayData {
  day: number
  valid_time_utc: string
  label: string
  model: string
  isobars: IsobarPath[]
  centers: PressureCenter[]
  wind: WindGrid
  pressure: PressureGrid
}
interface FrontBoundary {
  type: string
  coords: number[][] // [[lat,lon],...]
}
interface ParkerData {
  subject: string
  received_utc: string
  age_hours: number | null
  body_text: string
}
interface CoastPolygon {
  coords: number[][] // [[lat,lon],...]
}
interface DashboardData {
  generated_utc: string
  vessel_position: { lat: number; lon: number } | null
  days: DayData[]
  fronts: FrontBoundary[]
  coastline: CoastPolygon[]
  parker: ParkerData | null
}

// --- Constants ---

const BBOX = { latMin: 0, latMax: 55, lonMin: -103, lonMax: -40 }
const FRONT_COLORS: Record<string, string> = {
  cold: '#2255bb',
  warm: '#cc2200',
  stationary: '#7733aa',
  occluded: '#7733aa',
  trough: '#996633',
}
const MIN_ZOOM = 1
const MAX_ZOOM = 8

// --- Projection helpers (equirectangular) ---

function lonToX(lon: number): number {
  return lon - BBOX.lonMin
}
function latToY(lat: number): number {
  return BBOX.latMax - lat // flip: north is up
}

// --- Wind barb SVG ---

function windBarbPath(speed: number): string {
  if (speed < 2.5) {
    // calm: circle
    return 'M-3,0 a3,3 0 1,0 6,0 a3,3 0 1,0 -6,0'
  }
  const staff = 20
  let remaining = Math.round(speed / 5) * 5
  const parts: string[] = [`M0,0 L0,-${staff}`]
  let y = -staff
  const gap = 4

  // pennants (50 kn)
  while (remaining >= 50) {
    parts.push(`M0,${y} L8,${y + 3} L0,${y + 6}Z`)
    y += 6
    remaining -= 50
  }
  // long barbs (10 kn)
  while (remaining >= 10) {
    parts.push(`M0,${y} L8,${y + 3}`)
    y += gap
    remaining -= 10
  }
  // short barb (5 kn)
  if (remaining >= 5) {
    parts.push(`M0,${y} L4,${y + 1.5}`)
  }

  return parts.join(' ')
}

// --- Graticule ---

function graticuleLines(zoom: number): { lat: number[]; lon: number[] } {
  const step = zoom >= 4 ? 5 : zoom >= 2 ? 10 : 15
  const lats: number[] = []
  const lons: number[] = []
  for (let lat = Math.ceil(BBOX.latMin / step) * step; lat <= BBOX.latMax; lat += step) lats.push(lat)
  for (let lon = Math.ceil(BBOX.lonMin / step) * step; lon <= BBOX.lonMax; lon += step) lons.push(lon)
  return { lat: lats, lon: lons }
}

// --- Isobar label placement ---

function isobarLabelPos(
  path: number[][],
): { x: number; y: number; angle: number } | null {
  if (path.length < 3) return null
  const mid = Math.floor(path.length / 2)
  const [lat, lon] = path[mid]
  const [prevLat, prevLon] = path[Math.max(0, mid - 1)]
  const [nextLat, nextLon] = path[Math.min(path.length - 1, mid + 1)]
  const dx = lonToX(nextLon) - lonToX(prevLon)
  const dy = latToY(nextLat) - latToY(prevLat)
  let angle = (Math.atan2(dy, dx) * 180) / Math.PI
  if (angle > 90) angle -= 180
  if (angle < -90) angle += 180
  return { x: lonToX(lon), y: latToY(lat), angle }
}

// --- Main component ---

export function WeatherDashboard() {
  const [data, setData] = useState<DashboardData | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [activeDay, setActiveDay] = useState(0)
  const [parkerOpen, setParkerOpen] = useState(false)
  const [popup, setPopup] = useState<{
    lat: number; lon: number; speed: number | null; dir: number | null; pressure: number | null
  } | null>(null)

  // Zoom/pan state
  const [zoom, setZoom] = useState(1)
  const [pan, setPan] = useState({ x: 0, y: 0 })
  const isPanning = useRef(false)
  const panStart = useRef({ x: 0, y: 0, panX: 0, panY: 0 })
  const svgRef = useRef<SVGSVGElement>(null)

  // Fetch data
  useEffect(() => {
    setLoading(true)
    setError(null)
    fetch(`${API_BASE}/wx-dashboard`)
      .then((r) => {
        if (!r.ok) throw new Error(`HTTP ${r.status}`)
        return r.json()
      })
      .then((d: DashboardData) => {
        setData(d)
        setLoading(false)
      })
      .catch((e) => {
        setError(e.message)
        setLoading(false)
      })
  }, [])

  // Zoom handler
  const handleWheel = useCallback(
    (e: React.WheelEvent) => {
      e.preventDefault()
      const delta = e.deltaY > 0 ? -0.3 : 0.3
      setZoom((z) => Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, z + delta)))
    },
    [],
  )

  // Pan handlers
  const handlePointerDown = useCallback(
    (e: React.PointerEvent) => {
      if (e.button !== 0) return
      isPanning.current = true
      panStart.current = { x: e.clientX, y: e.clientY, panX: pan.x, panY: pan.y }
      ;(e.target as Element).setPointerCapture(e.pointerId)
    },
    [pan],
  )
  const handlePointerMove = useCallback((e: React.PointerEvent) => {
    if (!isPanning.current) return
    const dx = e.clientX - panStart.current.x
    const dy = e.clientY - panStart.current.y
    setPan({ x: panStart.current.panX + dx, y: panStart.current.panY + dy })
  }, [])
  const handlePointerUp = useCallback(() => {
    isPanning.current = false
  }, [])

  // Click on map for popup
  const handleMapClick = useCallback(
    (e: React.MouseEvent<SVGSVGElement>) => {
      if (!data || !data.days[activeDay]) return
      const svg = svgRef.current
      if (!svg) return
      const pt = svg.createSVGPoint()
      pt.x = e.clientX
      pt.y = e.clientY
      const ctm = svg.getScreenCTM()
      if (!ctm) return
      const svgPt = pt.matrixTransform(ctm.inverse())

      const mapW = BBOX.lonMax - BBOX.lonMin
      const mapH = BBOX.latMax - BBOX.latMin
      const mapLon = BBOX.lonMin + (svgPt.x / mapW) * mapW / zoom - pan.x / zoom / (svg.clientWidth / mapW)
      const mapLat = BBOX.latMax - (svgPt.y / mapH) * mapH / zoom + pan.y / zoom / (svg.clientHeight / mapH)

      // Find nearest grid point
      const day = data.days[activeDay]
      const wind = day.wind
      let bestDist = Infinity
      let bestI = 0, bestJ = 0
      for (let i = 0; i < wind.lats.length; i++) {
        for (let j = 0; j < wind.lons.length; j++) {
          const d = (wind.lats[i] - mapLat) ** 2 + (wind.lons[j] - mapLon) ** 2
          if (d < bestDist) {
            bestDist = d
            bestI = i
            bestJ = j
          }
        }
      }
      if (bestDist < 9) {
        setPopup({
          lat: wind.lats[bestI],
          lon: wind.lons[bestJ],
          speed: wind.speed_kn[bestI]?.[bestJ] ?? null,
          dir: wind.from_deg[bestI]?.[bestJ] ?? null,
          pressure: day.pressure?.hpa?.[bestI]?.[bestJ] ?? null,
        })
      } else {
        setPopup(null)
      }
    },
    [data, activeDay, zoom, pan],
  )

  if (loading) {
    return (
      <div style={styles.loadingContainer}>
        <div style={styles.spinner} />
        <p>Loading weather data...</p>
      </div>
    )
  }
  if (error) {
    return (
      <div style={styles.errorContainer}>
        <h2>Weather Dashboard</h2>
        <p style={{ color: '#cc3333' }}>Failed to load: {error}</p>
        <button onClick={() => window.location.reload()} style={styles.retryBtn}>
          Retry
        </button>
      </div>
    )
  }
  if (!data) return null

  const day = data.days[activeDay]
  const mapW = BBOX.lonMax - BBOX.lonMin // 63
  const mapH = BBOX.latMax - BBOX.latMin // 55
  const grat = graticuleLines(zoom)

  // Wind barb thinning: at zoom 1 show every 5th point, at max show all
  const barbStep = Math.max(1, Math.round(6 / zoom))

  return (
    <div style={styles.container}>
      {/* Header bar */}
      <div style={styles.header}>
        <a href={`${import.meta.env.BASE_URL}`} style={styles.backLink}>
          ← Briefing
        </a>
        <h1 style={styles.title}>Weather Dashboard</h1>
        <div style={styles.dayTabs}>
          {data.days.map((d, i) => (
            <button
              key={i}
              onClick={() => { setActiveDay(i); setPopup(null) }}
              style={{
                ...styles.dayTab,
                ...(i === activeDay ? styles.dayTabActive : {}),
              }}
            >
              {d.label}
            </button>
          ))}
        </div>
        <button
          onClick={() => setParkerOpen(!parkerOpen)}
          style={styles.parkerToggle}
        >
          Parker {data.parker ? (parkerOpen ? '▼' : '▶') : '(none)'}
        </button>
      </div>

      <div style={styles.mapRow}>
        {/* SVG Map */}
        <svg
          ref={svgRef}
          viewBox={`0 0 ${mapW} ${mapH}`}
          style={styles.svg}
          onWheel={handleWheel}
          onPointerDown={handlePointerDown}
          onPointerMove={handlePointerMove}
          onPointerUp={handlePointerUp}
          onClick={handleMapClick}
        >
          <g
            transform={`translate(${pan.x / (svgRef.current?.clientWidth ?? 1) * mapW},${pan.y / (svgRef.current?.clientHeight ?? 1) * mapH}) scale(${zoom})`}
            style={{ transformOrigin: `${mapW / 2}px ${mapH / 2}px` }}
          >
            {/* Water background */}
            <rect x={0} y={0} width={mapW} height={mapH} fill="#d4e6f1" />

            {/* Coastline fill (land) */}
            {data.coastline.map((poly, i) => {
              const pts = poly.coords
                .map(([lat, lon]) => `${lonToX(lon)},${latToY(lat)}`)
                .join(' ')
              return (
                <polygon
                  key={`coast-${i}`}
                  points={pts}
                  fill="#e8dcc8"
                  stroke="#b0a090"
                  strokeWidth={0.15 / zoom}
                />
              )
            })}

            {/* Graticule */}
            <g stroke="#88a0b8" strokeWidth={0.1 / zoom} opacity={0.5}>
              {grat.lat.map((lat) => (
                <line
                  key={`glat-${lat}`}
                  x1={0}
                  y1={latToY(lat)}
                  x2={mapW}
                  y2={latToY(lat)}
                />
              ))}
              {grat.lon.map((lon) => (
                <line
                  key={`glon-${lon}`}
                  x1={lonToX(lon)}
                  y1={0}
                  x2={lonToX(lon)}
                  y2={mapH}
                />
              ))}
            </g>
            {/* Graticule labels */}
            {zoom >= 1.5 && (
              <g fontSize={1.2 / zoom} fill="#556677" fontFamily="sans-serif">
                {grat.lat.map((lat) => (
                  <text key={`glt-${lat}`} x={0.5 / zoom} y={latToY(lat) - 0.3 / zoom}>
                    {lat}°N
                  </text>
                ))}
                {grat.lon.map((lon) => (
                  <text key={`glt-${lon}`} x={lonToX(lon) + 0.3 / zoom} y={mapH - 0.5 / zoom}>
                    {lon}°W
                  </text>
                ))}
              </g>
            )}

            {/* Isobars */}
            {day?.isobars.map((iso) =>
              iso.paths.map((path, pi) => {
                const d = path
                  .map(([lat, lon], k) =>
                    `${k === 0 ? 'M' : 'L'}${lonToX(lon)},${latToY(lat)}`,
                  )
                  .join(' ')
                return (
                  <path
                    key={`iso-${iso.level}-${pi}`}
                    d={d}
                    fill="none"
                    stroke="#445566"
                    strokeWidth={0.2 / zoom}
                    opacity={0.7}
                  />
                )
              }),
            )}
            {/* Isobar labels */}
            {zoom >= 1.3 &&
              day?.isobars.map((iso) =>
                iso.paths.map((path, pi) => {
                  const pos = isobarLabelPos(path)
                  if (!pos) return null
                  return (
                    <text
                      key={`isol-${iso.level}-${pi}`}
                      x={pos.x}
                      y={pos.y}
                      transform={`rotate(${pos.angle},${pos.x},${pos.y})`}
                      fontSize={1 / zoom}
                      fill="#334455"
                      textAnchor="middle"
                      dominantBaseline="middle"
                      fontFamily="sans-serif"
                    >
                      {iso.level}
                    </text>
                  )
                }),
              )}

            {/* WPC Fronts */}
            {data.fronts.map((front, i) => {
              const d = front.coords
                .map(([lat, lon], k) =>
                  `${k === 0 ? 'M' : 'L'}${lonToX(lon)},${latToY(lat)}`,
                )
                .join(' ')
              return (
                <path
                  key={`front-${i}`}
                  d={d}
                  fill="none"
                  stroke={FRONT_COLORS[front.type] || '#666'}
                  strokeWidth={0.4 / zoom}
                  strokeLinecap="round"
                />
              )
            })}

            {/* H/L Centers */}
            {day?.centers.map((c, i) => (
              <g key={`hl-${i}`}>
                <text
                  x={lonToX(c.lon)}
                  y={latToY(c.lat)}
                  fontSize={2.5 / zoom}
                  fontWeight="bold"
                  fill={c.type === 'H' ? '#2244aa' : '#cc2200'}
                  textAnchor="middle"
                  dominantBaseline="middle"
                  fontFamily="sans-serif"
                >
                  {c.type}
                </text>
                <text
                  x={lonToX(c.lon)}
                  y={latToY(c.lat) + 2 / zoom}
                  fontSize={1 / zoom}
                  fill={c.type === 'H' ? '#2244aa' : '#cc2200'}
                  textAnchor="middle"
                  fontFamily="sans-serif"
                >
                  {c.pressure}
                </text>
              </g>
            ))}

            {/* Wind barbs (thinned by zoom) */}
            {zoom >= 1.5 &&
              day?.wind.lats
                .filter((_, i) => i % barbStep === 0)
                .map((lat, ri) => {
                  const origI = ri * barbStep
                  return day.wind.lons
                    .filter((_, j) => j % barbStep === 0)
                    .map((lon, ci) => {
                      const origJ = ci * barbStep
                      const spd = day.wind.speed_kn[origI]?.[origJ]
                      const dir = day.wind.from_deg[origI]?.[origJ]
                      if (spd == null || dir == null) return null
                      const x = lonToX(lon)
                      const y = latToY(lat)
                      const scale = 0.06 / zoom
                      return (
                        <g
                          key={`barb-${origI}-${origJ}`}
                          transform={`translate(${x},${y}) rotate(${dir}) scale(${scale})`}
                        >
                          <path
                            d={windBarbPath(spd)}
                            fill="none"
                            stroke="#333"
                            strokeWidth={1.5}
                          />
                        </g>
                      )
                    })
                })}

            {/* Vessel position */}
            {data.vessel_position && (
              <g>
                <circle
                  cx={lonToX(data.vessel_position.lon)}
                  cy={latToY(data.vessel_position.lat)}
                  r={0.8 / zoom}
                  fill="#e63946"
                  stroke="#fff"
                  strokeWidth={0.15 / zoom}
                />
                <text
                  x={lonToX(data.vessel_position.lon) + 1.2 / zoom}
                  y={latToY(data.vessel_position.lat) + 0.3 / zoom}
                  fontSize={1.2 / zoom}
                  fill="#e63946"
                  fontWeight="bold"
                  fontFamily="sans-serif"
                >
                  ⚓
                </text>
              </g>
            )}
          </g>

          {/* Popup */}
          {popup && (
            <g>
              <rect
                x={lonToX(popup.lon) * zoom + pan.x / (svgRef.current?.clientWidth ?? 1) * mapW + 1}
                y={latToY(popup.lat) * zoom + pan.y / (svgRef.current?.clientHeight ?? 1) * mapH - 4}
                width={14}
                height={5}
                rx={0.5}
                fill="white"
                stroke="#aaa"
                strokeWidth={0.1}
              />
              <text
                x={lonToX(popup.lon) * zoom + pan.x / (svgRef.current?.clientWidth ?? 1) * mapW + 1.5}
                y={latToY(popup.lat) * zoom + pan.y / (svgRef.current?.clientHeight ?? 1) * mapH - 2.5}
                fontSize={1}
                fill="#333"
                fontFamily="sans-serif"
              >
                {popup.speed != null ? `${popup.speed} kn` : '—'}{' '}
                {popup.dir != null ? `from ${popup.dir}°` : ''}{' '}
                {popup.pressure != null ? `${popup.pressure} hPa` : ''}
              </text>
              <text
                x={lonToX(popup.lon) * zoom + pan.x / (svgRef.current?.clientWidth ?? 1) * mapW + 1.5}
                y={latToY(popup.lat) * zoom + pan.y / (svgRef.current?.clientHeight ?? 1) * mapH - 0.8}
                fontSize={0.8}
                fill="#666"
                fontFamily="sans-serif"
              >
                {popup.lat.toFixed(1)}°N {Math.abs(popup.lon).toFixed(1)}°W
              </text>
            </g>
          )}
        </svg>

        {/* Parker panel */}
        {parkerOpen && data.parker && (
          <div style={styles.parkerPanel}>
            <div style={styles.parkerHeader}>
              <strong>{data.parker.subject}</strong>
              <span style={styles.parkerAge}>
                {data.parker.age_hours != null
                  ? `${data.parker.age_hours}h ago`
                  : data.parker.received_utc || 'unknown age'}
              </span>
            </div>
            <pre style={styles.parkerText}>{data.parker.body_text}</pre>
          </div>
        )}
        {parkerOpen && !data.parker && (
          <div style={styles.parkerPanel}>
            <p style={{ padding: '1rem', color: '#888' }}>
              No recent Parker forecast available.
            </p>
          </div>
        )}
      </div>

      {/* Zoom controls */}
      <div style={styles.zoomControls}>
        <button
          style={styles.zoomBtn}
          onClick={() => setZoom((z) => Math.min(MAX_ZOOM, z + 0.5))}
        >
          +
        </button>
        <button
          style={styles.zoomBtn}
          onClick={() => setZoom((z) => Math.max(MIN_ZOOM, z - 0.5))}
        >
          −
        </button>
        <button
          style={styles.zoomBtn}
          onClick={() => { setZoom(1); setPan({ x: 0, y: 0 }) }}
        >
          ⌂
        </button>
      </div>

      {/* Status bar */}
      <div style={styles.statusBar}>
        <span>
          {day?.label} · {day?.model} · Zoom {zoom.toFixed(1)}x
        </span>
        <span style={{ opacity: 0.6 }}>
          Generated {data.generated_utc}
        </span>
      </div>
    </div>
  )
}

// --- Inline styles ---

const styles: Record<string, React.CSSProperties> = {
  container: {
    display: 'flex',
    flexDirection: 'column',
    height: '100vh',
    background: '#1a2332',
    color: '#e0e8f0',
    fontFamily: 'system-ui, sans-serif',
    overflow: 'hidden',
  },
  header: {
    display: 'flex',
    alignItems: 'center',
    gap: '1rem',
    padding: '0.5rem 1rem',
    background: '#1e2d3d',
    borderBottom: '1px solid #2a3a4a',
    flexWrap: 'wrap',
  },
  backLink: {
    color: '#6aa0d0',
    textDecoration: 'none',
    fontSize: '0.9rem',
  },
  title: {
    fontSize: '1.1rem',
    fontWeight: 600,
    margin: 0,
    whiteSpace: 'nowrap',
  },
  dayTabs: {
    display: 'flex',
    gap: '0.25rem',
  },
  dayTab: {
    padding: '0.3rem 0.6rem',
    border: '1px solid #3a4a5a',
    borderRadius: '4px',
    background: 'transparent',
    color: '#b0c0d0',
    cursor: 'pointer',
    fontSize: '0.8rem',
    whiteSpace: 'nowrap',
  },
  dayTabActive: {
    background: '#2a5a8a',
    color: '#fff',
    borderColor: '#4a8abb',
  },
  parkerToggle: {
    marginLeft: 'auto',
    padding: '0.3rem 0.8rem',
    border: '1px solid #3a4a5a',
    borderRadius: '4px',
    background: 'transparent',
    color: '#b0c0d0',
    cursor: 'pointer',
    fontSize: '0.8rem',
  },
  mapRow: {
    display: 'flex',
    flex: 1,
    overflow: 'hidden',
  },
  svg: {
    flex: 1,
    touchAction: 'none',
    cursor: 'grab',
  },
  parkerPanel: {
    width: '320px',
    background: '#1e2d3d',
    borderLeft: '1px solid #2a3a4a',
    overflowY: 'auto',
  },
  parkerHeader: {
    padding: '0.8rem',
    borderBottom: '1px solid #2a3a4a',
    display: 'flex',
    flexDirection: 'column',
    gap: '0.3rem',
  },
  parkerAge: {
    fontSize: '0.8rem',
    color: '#889',
  },
  parkerText: {
    padding: '0.8rem',
    fontSize: '0.75rem',
    lineHeight: 1.5,
    whiteSpace: 'pre-wrap',
    wordBreak: 'break-word',
    margin: 0,
    color: '#c0c8d0',
  },
  zoomControls: {
    position: 'absolute',
    right: '1rem',
    bottom: '3rem',
    display: 'flex',
    flexDirection: 'column',
    gap: '0.25rem',
  },
  zoomBtn: {
    width: '2rem',
    height: '2rem',
    border: '1px solid #3a4a5a',
    borderRadius: '4px',
    background: '#1e2d3d',
    color: '#e0e8f0',
    fontSize: '1.2rem',
    cursor: 'pointer',
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'center',
  },
  statusBar: {
    display: 'flex',
    justifyContent: 'space-between',
    padding: '0.3rem 1rem',
    fontSize: '0.75rem',
    background: '#1e2d3d',
    borderTop: '1px solid #2a3a4a',
    color: '#889',
  },
  loadingContainer: {
    display: 'flex',
    flexDirection: 'column',
    alignItems: 'center',
    justifyContent: 'center',
    height: '100vh',
    background: '#1a2332',
    color: '#e0e8f0',
  },
  spinner: {
    width: '2rem',
    height: '2rem',
    border: '3px solid #2a3a4a',
    borderTopColor: '#4a8abb',
    borderRadius: '50%',
    animation: 'spin 1s linear infinite',
  },
  errorContainer: {
    display: 'flex',
    flexDirection: 'column',
    alignItems: 'center',
    justifyContent: 'center',
    height: '100vh',
    background: '#1a2332',
    color: '#e0e8f0',
  },
  retryBtn: {
    padding: '0.5rem 1.5rem',
    border: '1px solid #3a4a5a',
    borderRadius: '4px',
    background: '#2a5a8a',
    color: '#fff',
    cursor: 'pointer',
  },
}
