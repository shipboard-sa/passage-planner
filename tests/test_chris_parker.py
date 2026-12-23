"""Tests for passage_planner.chris_parker (weather-routing step 6).

The fixture `parker_sample.txt` is an original, structurally-faithful
synthetic MWXC-style update (same section headers and wind notation the
real emails use), not a republished subscriber excerpt - see the module
docstring's note on why real archived text isn't committed here.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest

from passage_planner.analysis import PassageAnalysis
from passage_planner.chris_parker import (
    DEFAULT_DISAGREEMENT_THRESHOLD_KN,
    ParkerForecast,
    compare_with_model,
    parse,
    render_parker_markdown,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"
SAMPLE = (FIXTURES / "parker_sample.txt").read_text(encoding="utf-8")


@dataclass(frozen=True, slots=True)
class _FakeAnalysis:
    peak_wind_kn: float


def _analysis(peak_wind_kn: float) -> PassageAnalysis:
    return _FakeAnalysis(peak_wind_kn=peak_wind_kn)  # type: ignore[return-value]


# -- parse() ----------------------------------------------------------------


def test_parse_extracts_header() -> None:
    p = parse(SAMPLE)
    assert p.header == "Wx Update, E Caribbean, Mon15, 8am"


def test_parse_splits_known_sections() -> None:
    p = parse(SAMPLE)
    for name in ("TROPICS", "ASCAT", "BUOYS", "IMAGERY", "SYNOPSIS", "OUTLOOK",
                 "SUGGEST", "PRECIP", "WIND", "SWELLS"):
        assert name in p.sections, name
    assert "trough near 55W" in p.sections["TROPICS"]
    assert "Trinidad-StVincent" in p.sections["SUGGEST"]


def test_parse_section_bodies_do_not_bleed_into_each_other() -> None:
    p = parse(SAMPLE)
    assert "OUTLOOK" not in p.sections["SYNOPSIS"]
    assert "SUGGEST" not in p.sections["OUTLOOK"]


def test_parse_peak_wind_from_wind_section() -> None:
    p = parse(SAMPLE)
    # WIND section's highest g<n>k figure is 27 (E-SE@14-22g27k/4-6' Tue16).
    assert p.peak_wind_kn == pytest.approx(27.0)


def test_parse_ignores_precip_coverage_numbers() -> None:
    # PRECIP's "30k"/"35k" are coverage figures, not wind - must not leak
    # into the wind figure when a WIND section is present.
    p = parse(SAMPLE)
    assert p.peak_wind_kn is not None
    assert p.peak_wind_kn < 35.0 or p.peak_wind_kn == pytest.approx(27.0)


def test_parse_handles_unrecognized_text_without_raising() -> None:
    p = parse("Just some plain text with no MWXC structure at all.")
    assert p.sections == {}
    assert p.peak_wind_kn is None
    assert p.raw_text.startswith("Just some plain text")


def test_parse_handles_empty_string() -> None:
    p = parse("")
    assert p.header == ""
    assert p.sections == {}
    assert p.peak_wind_kn is None


def test_no_wind_header_means_no_number_and_not_parsed() -> None:
    """Without a WIND section a figure could be a storm's max wind: never shown."""
    p = parse("Blowing hard out there, 25-30g35k expected offshore tonight, says the forecast.")
    assert p.peak_wind_kn is None
    assert not p.parsed


# -- compare_with_model() ----------------------------------------------------


def test_compare_flags_a_large_disagreement() -> None:
    parker = parse(SAMPLE)  # peak 27 kn
    cmp = compare_with_model(parker, _analysis(peak_wind_kn=14.0))
    assert cmp.parker_peak_wind_kn == pytest.approx(27.0)
    assert cmp.model_peak_wind_kn == pytest.approx(14.0)
    assert cmp.delta_kn == pytest.approx(13.0)
    assert cmp.disagreement is True


def test_compare_does_not_flag_a_close_match() -> None:
    parker = parse(SAMPLE)  # peak 27 kn
    cmp = compare_with_model(parker, _analysis(peak_wind_kn=24.0))
    assert cmp.delta_kn == pytest.approx(3.0)
    assert cmp.disagreement is False


def test_compare_threshold_is_configurable() -> None:
    parker = parse(SAMPLE)  # peak 27 kn
    cmp = compare_with_model(parker, _analysis(peak_wind_kn=24.0), disagreement_threshold_kn=2.0)
    assert cmp.disagreement is True


def test_compare_exactly_at_threshold_counts_as_disagreement() -> None:
    parker = ParkerForecast(raw_text="", header="", sections={}, peak_wind_kn=22.0, parsed=True)
    cmp = compare_with_model(
        parker, _analysis(peak_wind_kn=14.0),
        disagreement_threshold_kn=DEFAULT_DISAGREEMENT_THRESHOLD_KN,
    )
    assert cmp.delta_kn == pytest.approx(8.0)
    assert cmp.disagreement is True


def test_compare_with_no_parker_wind_figure_never_disagrees() -> None:
    parker = ParkerForecast(raw_text="no numbers here", header="h", sections={}, peak_wind_kn=None)
    cmp = compare_with_model(parker, _analysis(peak_wind_kn=40.0))
    assert cmp.parker_peak_wind_kn is None
    assert cmp.delta_kn is None
    assert cmp.disagreement is False


# -- render_parker_markdown() ------------------------------------------------


def test_render_includes_provenance_tag_and_header() -> None:
    parker = parse(SAMPLE)
    cmp = compare_with_model(parker, _analysis(peak_wind_kn=14.0))
    md = render_parker_markdown(parker, cmp)
    assert "[Professional Forecast: Marine Weather Center]" in md
    assert "Wx Update, E Caribbean, Mon15, 8am" in md


def test_render_shows_the_comparison_line() -> None:
    parker = parse(SAMPLE)
    cmp = compare_with_model(parker, _analysis(peak_wind_kn=14.0))
    md = render_parker_markdown(parker, cmp)
    assert "27 kn" in md
    assert "14 kn" in md
    assert "+13 kn" in md
    assert "disagree" in md.lower()


def test_render_omits_disagreement_callout_on_agreement() -> None:
    parker = parse(SAMPLE)
    cmp = compare_with_model(parker, _analysis(peak_wind_kn=25.0))
    md = render_parker_markdown(parker, cmp)
    assert "disagree" not in md.lower()


def test_render_includes_known_sections() -> None:
    parker = parse(SAMPLE)
    cmp = compare_with_model(parker, _analysis(peak_wind_kn=14.0))
    md = render_parker_markdown(parker, cmp)
    assert "*Synopsis:*" in md
    assert "*Suggest:*" in md


def test_render_falls_back_to_raw_text_when_unrecognized() -> None:
    parker = parse("No structure here, just a note.")
    cmp = compare_with_model(parker, _analysis(peak_wind_kn=10.0))
    md = render_parker_markdown(parker, cmp)
    assert "No structure here, just a note." in md


# -- format drift (2026-12-23) ------------------------------------------------

_BODY = (
    "Wx Update, Test Area, Mon1, 8am\n\n"
    "TROPICS: Nothing expected for the next five days across the basin.\n\n"
    "SYNOPSIS:\nA ridge sits well north, trades light and variable.\n\n"
    "WIND:\nZoneA: NE@10-16g22k/3-5' today; E@8-14g18/2-4' Tue2.\n\n"
    "SWELLS:\nZoneA: 3-5'/8sec NE today.\n"
)


def test_sample_is_parsed_with_full_confidence() -> None:
    p = parse(SAMPLE)
    assert p.parsed and p.confidence >= 0.8 and p.peak_wind_kn is not None


def test_bare_gust_without_k_counts() -> None:
    p = parse(_BODY.replace("g22k", "g12k").replace("g18/", "g31/"))
    assert p.parsed and p.peak_wind_kn == pytest.approx(31.0)


def test_lowercase_markdown_headers_parse() -> None:
    md = (_BODY.replace("TROPICS:", "**Tropics:**").replace("SYNOPSIS:", "## Synopsis:")
          .replace("WIND:", "**Wind:**").replace("SWELLS:", "_Swells:_"))
    p = parse(md)
    assert p.parsed and p.peak_wind_kn == pytest.approx(22.0)
    assert set(p.sections) >= {"TROPICS", "SYNOPSIS", "WIND", "SWELLS"}


def test_html_email_parses() -> None:
    html = "<html><body>" + "".join(
        f"<p>{ln}</p>" for ln in _BODY.replace("WIND:", "<b>WIND:</b>").split("\n\n")
    ) + "</body></html>"
    p = parse(html)
    assert p.parsed and p.peak_wind_kn == pytest.approx(22.0)


def test_sections_in_a_different_order_parse() -> None:
    parts = _BODY.split("\n\n")
    p = parse("\n\n".join([parts[0], *reversed(parts[1:])]))
    assert p.parsed and p.peak_wind_kn == pytest.approx(22.0)


def test_knots_spelled_out_parse() -> None:
    p = parse(_BODY.replace("g22k", "g22 kt"))
    assert p.peak_wind_kn == pytest.approx(22.0)


def test_mangled_input_degrades_and_shows_raw_text() -> None:
    """Headers renamed, numbers in a new notation: no crash, no guessed number."""
    mangled = (
        "Weather Briefing for the E Caribbean, issued Monday morning\n\n"
        "Outlook for tropical activity: quiet.\n\n"
        "Breeze: northeast 10 to 16 mph with gusts near 25 mph\n\n"
        "Seas: 3 to 5 feet\n"
    )
    p = parse(mangled)
    assert not p.parsed and p.peak_wind_kn is None and p.notes
    cmp = compare_with_model(p, _analysis(peak_wind_kn=15.0))
    assert cmp.delta_kn is None and not cmp.disagreement
    md = render_parker_markdown(p, cmp)
    assert "Not parsed - format changed" in md
    assert "Breeze: northeast 10 to 16 mph" in md          # verbatim
    assert "Peak wind mentioned" not in md


def test_garbage_and_binary_never_raise() -> None:
    for junk in ("", "   ", "\x00\x01\x02" * 50, "WIND:" * 30, "<html><" * 40, "k" * 500):
        p = parse(junk)
        assert not p.parsed
        render_parker_markdown(p, compare_with_model(p, _analysis(10.0)))


def test_insane_peak_is_not_shown() -> None:
    p = parse(_BODY.replace("g22k", "g400k").replace("g18/", "g20/"))
    assert not p.parsed and p.peak_wind_kn is None


def test_broken_config_falls_back_to_defaults(tmp_path: Path) -> None:
    from passage_planner.chris_parker import load_format
    bad = tmp_path / "parker.toml"
    bad.write_text("[sections\nknown = ", encoding="utf-8")
    fmt = load_format(bad)
    assert "WIND" in fmt.known_sections
    bad.write_text('[sections]\nknown = ["WIND"]\n[wind]\nunits = ["k"]\n', encoding="utf-8")
    assert load_format(bad).known_sections == ("WIND",)


def test_interim_tropical_has_no_wind_section_so_no_comparison() -> None:
    p = parse("Wx Update, Interim Tropical, Tue1, 4pm\n\nTS Test is near 16N / 73W with "
              "max sustained winds of 45k, moving W at 12k. Further strengthening likely.\n")
    assert not p.parsed and p.peak_wind_kn is None
