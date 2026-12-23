"""Chris Parker (MWXC) professional forecast text: parse it, compare its
peak wind figure against the model picture, render a briefing section.

Purpose: turn an MWXC "Wx Update" email (plain text, markdown or HTML) into
    sections plus a peak wind figure with a parse CONFIDENCE, compare that
    figure against the model forecast, and - when the format is not
    recognised - fall back to showing his raw text verbatim.
Version: v2 (2026-12-23) - v2: drift-tolerant (case, markdown, HTML, section
    order), confidence + "not parsed" fallback, patterns in config/parker.toml.
    v1 (2026-09-22).
Scope: PRODUCTION - passage-planner subsystem (briefing section 3d, dashboard).
Architecture: consumes `analysis.PassageAnalysis.peak_wind_kn`; called by
    briefing.py; text comes from parker_ingest.py (drop folder) or
    `brief --parker-file`. Every pattern lives in config/parker.toml (loaded
    once into ``FORMAT``; defaults below match the file).
Invocation: imported; `parse()` never raises.

Checked 2026-12-23 against the four 2024 emails in the owner's Gmail (not committed):
section names, "WIND:" body lines like ``NE-E@12-24g30k/4-8' today`` and the
bare gust ``g22/2-5'`` (no k) all matched; Interim Tropical updates have NO
WIND section (storm max-wind figures are not regional wind), so no comparison
is made for them - their text is shown raw.

**Always optional, absent means omitted** (the owner is subscribed only seasonally).
**Why a peak-wind comparison**: MWXC names different areas each update with
ranges per time window; the max knot figure in WIND is a defensible "worst wind
described" cross-check, not a per-leg number.
"""

from __future__ import annotations

import html as _html
import logging
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .analysis import PassageAnalysis

log = logging.getLogger("passage_planner.parker")

CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "parker.toml"

_DEFAULTS: dict[str, dict[str, Any]] = {
    "sections": {
        "known": ["TROPICS", "ASCAT", "BUOYS", "IMAGERY", "SYNOPSIS", "OUTLOOK", "SUGGEST",
                  "PRECIP", "WIND", "SWELLS"],
        "wind": ["WIND"],
    },
    "wind": {"units": ["k", "kt", "kts", "knot", "knots"], "bare_gust": True,
             "sane_min_kn": 3.0, "sane_max_kn": 80.0},
    "confidence": {"min_parsed": 0.8, "min_text_chars": 40},
    "freshness": {"window_hours": 48},
}


@dataclass(frozen=True, slots=True)
class ParkerFormat:
    """Everything format-specific, loaded from config/parker.toml."""

    known_sections: tuple[str, ...]
    wind_sections: tuple[str, ...]
    section_re: re.Pattern[str]
    knot_re: re.Pattern[str]
    gust_re: re.Pattern[str] | None
    sane_min_kn: float
    sane_max_kn: float
    min_parsed: float
    min_text_chars: int
    freshness_window_hours: float


def load_format(path: Path | None = CONFIG_PATH) -> ParkerFormat:
    """Build the format from the TOML file; a missing or broken file (or a bad
    pattern) falls back to the built-in defaults and logs a warning."""
    merged: dict[str, dict[str, Any]] = {k: dict(v) for k, v in _DEFAULTS.items()}
    if path is not None and path.is_file():
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
            for sect, vals in data.items():
                if sect in merged and isinstance(vals, dict):
                    merged[sect].update(vals)
            return _build_format(merged)
        except (tomllib.TOMLDecodeError, OSError, re.error, ValueError, TypeError) as exc:
            log.warning("parker.toml unusable (%s) - using built-in defaults", exc)
            merged = {k: dict(v) for k, v in _DEFAULTS.items()}
    return _build_format(merged)


def _build_format(c: dict[str, dict[str, Any]]) -> ParkerFormat:
    known = tuple(str(x).upper() for x in c["sections"]["known"])
    wind = tuple(str(x).upper() for x in c["sections"]["wind"])
    units = "|".join(re.escape(str(u)) for u in c["wind"]["units"])
    return ParkerFormat(
        known_sections=known,
        wind_sections=wind,
        # Line start, optional markdown/quote decoration, a known name, optional
        # detail up to the colon on that line, optional closing decoration.
        section_re=re.compile(
            r"^[ \t>#*_]*(" + "|".join(re.escape(n) for n in known)
            + r")\b[^:\n]{0,120}:[*_ \t]*", re.MULTILINE | re.IGNORECASE),
        knot_re=re.compile(r"(?<![\d.])(\d{1,3})\s*(?:" + units + r")\b", re.IGNORECASE),
        gust_re=(re.compile(r"(?<=\d)g(\d{1,3})(?!\d)", re.IGNORECASE)
                 if c["wind"]["bare_gust"] else None),
        sane_min_kn=float(c["wind"]["sane_min_kn"]),
        sane_max_kn=float(c["wind"]["sane_max_kn"]),
        min_parsed=float(c["confidence"]["min_parsed"]),
        min_text_chars=int(c["confidence"]["min_text_chars"]),
        freshness_window_hours=float(c["freshness"]["window_hours"]),
    )


FORMAT = load_format()
_KNOWN_SECTIONS = FORMAT.known_sections

# Default: a professional peak-wind figure this far above the model's peak
# (in either direction) is worth a callout. PROVISIONAL, not calibrated.
DEFAULT_DISAGREEMENT_THRESHOLD_KN = 8.0

_HTML_HINT_RE = re.compile(r"<\s*(html|body|div|p|br|table|span|td|li|h\d)\b", re.IGNORECASE)


def to_plain_text(raw: str) -> str:
    """HTML email bodies to plain text (line breaks kept); plain text and
    markdown pass through unchanged."""
    if not _HTML_HINT_RE.search(raw):
        return raw
    t = re.sub(r"(?is)<(script|style)\b.*?</\1>", "", raw)
    t = re.sub(r"(?i)<\s*br\s*/?>|</\s*(p|div|tr|li|h\d|table)\s*>", "\n", t)
    t = re.sub(r"<[^>]+>", "", t)
    return re.sub(r"\n{3,}", "\n\n", _html.unescape(t))


@dataclass(frozen=True, slots=True)
class ParkerForecast:
    raw_text: str
    header: str                  # first non-blank line, e.g. "Wx Update, E Caribbean, Fri20, 8am"
    sections: dict[str, str]     # section name -> body text, only sections actually present
    peak_wind_kn: float | None   # max knot figure in the WIND section; None unless confident
    confidence: float = 0.0      # 0..1, see config/parker.toml [confidence]
    parsed: bool = False         # True only when confidence >= min_parsed
    notes: tuple[str, ...] = ()  # why it was not parsed / what looked odd


def parse(raw_text: str, fmt: ParkerFormat | None = None) -> ParkerForecast:
    """Parse an MWXC email body. Never raises: anything unrecognised yields
    ``parsed=False`` with the raw text preserved, so a caller can always show
    Parker's own words and say the format was not understood. A wind figure is
    only reported when the WIND section was found AND the number is sane."""
    f = fmt or FORMAT
    try:
        return _parse(raw_text, f)
    except Exception as exc:  # belt and braces: the briefing must never crash on this
        log.warning("Parker text parse failed unexpectedly: %r", exc)
        return ParkerForecast(raw_text=raw_text, header="", sections={}, peak_wind_kn=None,
                              confidence=0.0, parsed=False, notes=(f"parser error: {exc}",))


def _parse(raw_text: str, f: ParkerFormat) -> ParkerForecast:
    text = to_plain_text(raw_text).strip()
    header = next((ln.strip(" *#_>\t") for ln in text.splitlines() if ln.strip()), "")
    notes: list[str] = []
    if len(text) < f.min_text_chars:
        notes.append("text too short to be a forecast")
        return ParkerForecast(raw_text, header, {}, None, 0.0, False, tuple(notes))

    sections: dict[str, str] = {}
    matches = list(f.section_re.finditer(text))
    for i, m in enumerate(matches):
        name = m.group(1).upper()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        body = text[m.end():end].strip()
        sections[name] = f"{sections[name]}\n{body}" if name in sections else body

    wind_text = "\n".join(sections[n] for n in f.wind_sections if n in sections)
    peak = _peak_knots(wind_text, f) if wind_text else None
    score = 0.0
    if not wind_text:
        notes.append("no WIND section found")
    elif peak is None:
        notes.append("WIND section has no knot figures")
    elif not f.sane_min_kn <= peak <= f.sane_max_kn:
        notes.append(f"peak {peak:.0f} kn outside sane range")
        peak = None
    else:
        score = 0.6
    if score:
        others = len([n for n in sections if n not in f.wind_sections])
        score += 0.1 * min(others, 4)
    else:
        peak = None
    parsed = score >= f.min_parsed
    if score and not parsed:
        notes.append(f"only {len(sections)} known section(s) recognised")
        peak = None
    return ParkerForecast(raw_text, header, sections, peak, round(score, 2), parsed, tuple(notes))


def _peak_knots(text: str, f: ParkerFormat) -> float | None:
    values = [float(v) for v in f.knot_re.findall(text)]
    if f.gust_re is not None:
        values += [float(v) for v in f.gust_re.findall(text)]
    return max(values) if values else None


@dataclass(frozen=True, slots=True)
class ParkerComparison:
    parker_peak_wind_kn: float | None
    model_peak_wind_kn: float
    delta_kn: float | None   # parker - model; None if Parker's text had no wind figure
    disagreement: bool
    parsed: bool = True


def compare_with_model(
    parker: ParkerForecast,
    analysis: PassageAnalysis,
    *,
    disagreement_threshold_kn: float = DEFAULT_DISAGREEMENT_THRESHOLD_KN,
) -> ParkerComparison:
    """Compare Parker's peak wind figure against ``analysis.peak_wind_kn``
    (the model picture this tool already computed for the same passage)."""
    model_peak = analysis.peak_wind_kn
    if parker.peak_wind_kn is None or not parker.parsed:
        return ParkerComparison(
            parker_peak_wind_kn=None, model_peak_wind_kn=model_peak,
            delta_kn=None, disagreement=False, parsed=parker.parsed,
        )
    delta = parker.peak_wind_kn - model_peak
    return ParkerComparison(
        parker_peak_wind_kn=parker.peak_wind_kn, model_peak_wind_kn=model_peak,
        delta_kn=delta, disagreement=abs(delta) >= disagreement_threshold_kn,
    )


def render_parker_markdown(parker: ParkerForecast, comparison: ParkerComparison) -> str:
    """Terse-facts Markdown for briefing section 3d. Recognised format: the
    comparison line plus the known sections. Not recognised: a clear "not
    parsed - format changed" notice and Parker's raw text verbatim (fenced),
    never a guessed number."""
    lines = [f"**[Professional Forecast: Marine Weather Center]** {parker.header}".rstrip()]
    if not parker.parsed:
        why = "; ".join(parker.notes) or "format not recognised"
        log.warning("Parker text not parsed - format changed? (%s)", why)
        lines += [
            f"- **Not parsed - format changed.** Wind comparison skipped ({why}). "
            f"Model peak {comparison.model_peak_wind_kn:.0f} kn. Parker's text, as received:",
            "", "```text", parker.raw_text.strip(), "```",
        ]
        return "\n".join(lines)
    delta = comparison.delta_kn
    if comparison.parker_peak_wind_kn is not None and delta is not None:
        lines.append(
            f"- Peak wind mentioned: {comparison.parker_peak_wind_kn:.0f} kn "
            f"vs model peak {comparison.model_peak_wind_kn:.0f} kn "
            f"({delta:+.0f} kn)"
        )
        if comparison.disagreement:
            lines.append(
                "- \u26a0\ufe0f Professional and model peak winds disagree by "
                f"{abs(delta):.0f} kn - read the full text below before relying on "
                "either alone."
            )
    for name in _KNOWN_SECTIONS:
        body = parker.sections.get(name)
        if body:
            lines += ["", f"*{name.title()}:* {body}"]
    return "\n".join(lines)
