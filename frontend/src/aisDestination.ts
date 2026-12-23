/**
 * Purpose: What the AIS destination field of the briefing form will become, for
 *   the preview under the field.
 * Version: v1 (2026-12-05)
 * Scope: PRODUCTION - passage-planner web UI.
 * Architecture: passage-planner subsystem. Mirrors ais_text() in
 *   src/passage_planner/sa_push.py, which is what actually builds the route plan;
 *   the two share the cases in tests/fixtures/ais_destination_cases.json
 *   (checks/aisDestination.check.ts). Change one, change both.
 * Invocation: imported by App.tsx.
 */
export const AIS_DEST_MAX = 20
// the characters Ship's Automation will send as AIS voyage data
const AIS_CHAR = /^[A-Z0-9 .\-/()'&+:<>#?]$/
// typographic punctuation with a plain equivalent in that set
const EQUIVALENT: Record<string, string> = Object.fromEntries([
  ...[...'‐‒–—―−'].map((c) => [c, '-']),
  ...[...'‘’ʻʼ′'].map((c) => [c, "'"]),
])
const INVISIBLE_OR_ACCENT = /[\p{Mn}\p{Me}\p{Cf}]/gu

export interface AisText {
  /** what goes into the route plan; '' = nothing usable */
  text: string
  /** the characters that did not go through as typed */
  changed: string[]
}

export function aisText(raw: string): AisText {
  let out = ''
  const changed: string[] = []
  for (const char of raw) {
    if (/\s/.test(char)) {
      out += ' '
      continue
    }
    const plain = [...char.normalize('NFKD').replace(INVISIBLE_OR_ACCENT, '')]
      .map((c) => EQUIVALENT[c] ?? c)
      .join('')
      .toUpperCase()
    const kept = [...plain].map((c) => (AIS_CHAR.test(c) ? c : ' ')).join('')
    if (kept !== char.toUpperCase() && !changed.includes(char)) changed.push(char)
    out += kept
  }
  const text = out.split(' ').filter(Boolean).join(' ').slice(0, AIS_DEST_MAX).trimEnd()
  return { text, changed }
}
