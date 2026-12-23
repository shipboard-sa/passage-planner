/**
 * Purpose: Assertion script for src/aisDestination.ts - the form's AIS destination
 *   preview must agree with the push (sa_push.ais_text) on the shared cases.
 * Version: v1 (2026-12-05)
 * Scope: STANDALONE UTILITY - not imported by the app, not part of the build
 *   (lives outside src/ so tsc -b ignores it); safe to delete.
 * Architecture: Reads ../../tests/fixtures/ais_destination_cases.json, the same
 *   cases tests/test_sa_push.py runs.
 * Invocation: `node checks/aisDestination.check.ts` from routing/frontend/.
 *   Prints a line and exits 0 when everything holds.
 */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { aisText } from '../src/aisDestination.ts'

const file = new URL('../../tests/fixtures/ais_destination_cases.json', import.meta.url)
const { cases } = JSON.parse(readFileSync(file, 'utf8')) as { cases: [string, string, string[]][] }
for (const [entered, text, changed] of cases) {
  assert.deepEqual(aisText(entered), { text, changed }, JSON.stringify(entered))
}
console.log(`ais destination: all ${cases.length} cases passed`)
