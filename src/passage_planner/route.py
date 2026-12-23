"""GPX route ingest and the in-memory route model.

Version: v2 (2026-12-02) - passage legs partition the route: every waypoint leg is
    in exactly one of them, so a stop is a waypoint where one passage ends and the
    next begins, not a run of legs left out (RT-F-22). Named stops set the breaks;
    without them they are taken from the route shape.

A planning route is an ordered list of waypoints (from a Garmin MFD / ActiveCaptain
/ OpenCPN GPX export) turned into a sequence of :class:`Leg` objects carrying
great-circle distance and initial bearing, plus helpers the weather and analysis
layers need — a corridor bounding box and position-at-distance interpolation.

The parser is namespace-agnostic (it matches on XML local names) and reads a
``<rte>`` if present, otherwise falls back to the first ``<trk>``. It does not
depend on any third-party GPX library.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import dataclass, replace
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING

from .errors import RouteContentError, RouteFileError
from .geo import great_circle_nm, initial_bearing_deg

if TYPE_CHECKING:
    from .arrival import ArrivalPlace

# Two waypoints closer than this are treated as a duplicate click, not a leg.
_MIN_LEG_NM: float = 0.02

# A waypoint leg shorter than this is "short": a run of them between two longer
# legs is read as harbor maneuvering around a stop.
_PASSAGE_THRESHOLD_NM: float = 8.0

# A turn-back: the track this far before and after a waypoint lies on itself.
_TURNBACK_PROBES_NM: tuple[float, ...] = (0.5, 1.0, 1.5)
_TURNBACK_TOLERANCE_NM: float = 0.25

# Named stops: how far off the track one may lie, how near a turn-back must be to
# be taken as the stop, and how near a route end it must fall to be that end.
_STOP_MATCH_NM: float = 10.0
_STOP_TURNBACK_NM: float = 3.0
_STOP_END_NM: float = 3.0

# A break taken from the route shape is named from a listed place this near.
_STOP_NAME_NM: float = 15.0


@dataclass(frozen=True, slots=True)
class Waypoint:
    name: str
    lat: float
    lon: float
    description: str | None = None

    def __post_init__(self) -> None:
        if not -90.0 <= self.lat <= 90.0:
            raise RouteContentError(f"waypoint {self.name!r} latitude out of range: {self.lat}")
        if not -180.0 <= self.lon <= 180.0:
            raise RouteContentError(f"waypoint {self.name!r} longitude out of range: {self.lon}")


@dataclass(frozen=True, slots=True)
class Leg:
    index: int
    start: Waypoint
    end: Waypoint
    distance_nm: float
    bearing_deg: float
    cumulative_start_nm: float
    cumulative_end_nm: float


@dataclass(frozen=True, slots=True)
class PassageSegment:
    """One passage between two stops: a contiguous run of waypoint legs."""

    index: int
    from_name: str
    to_name: str
    from_wp: Waypoint
    to_wp: Waypoint
    legs: tuple[Leg, ...]
    total_nm: float


@dataclass(frozen=True, slots=True)
class StopPlan:
    """The route cut into passage legs, and how the cuts were chosen."""

    segments: tuple[PassageSegment, ...]
    named: bool = False  # True when a named stop set a break between the route ends
    unplaced: tuple[str, ...] = ()  # named stops that set nothing, each with why


@dataclass(frozen=True, slots=True)
class Route:
    name: str
    waypoints: tuple[Waypoint, ...]
    legs: tuple[Leg, ...]

    @property
    def total_nm(self) -> float:
        return self.legs[-1].cumulative_end_nm if self.legs else 0.0

    def bounding_box(self, margin_deg: float = 1.0) -> tuple[float, float, float, float]:
        """(min_lat, min_lon, max_lat, max_lon) over all waypoints, padded.

        ``margin_deg`` widens the box so a corridor forecast pull covers the
        water either side of the rhumb line, not just the track itself.
        Latitude is clamped to the poles; longitude is left unclamped so the
        caller can decide how to handle an antimeridian crossing (not a case
        that arises in the FL / Bahamas / Caribbean grounds).
        """
        if margin_deg < 0.0:
            raise ValueError("margin_deg must be >= 0")
        lats = [w.lat for w in self.waypoints]
        lons = [w.lon for w in self.waypoints]
        return (
            max(-90.0, min(lats) - margin_deg),
            min(lons) - margin_deg,
            min(90.0, max(lats) + margin_deg),
            max(lons) + margin_deg,
        )

    def leg_at_distance(self, cumulative_nm: float) -> Leg:
        """The leg containing the given cumulative along-route distance."""
        if cumulative_nm < 0.0 or cumulative_nm > self.total_nm + 1e-6:
            raise ValueError(
                f"distance {cumulative_nm} nm is outside the route (0..{self.total_nm:.1f})"
            )
        i = bisect_left(self.legs, cumulative_nm - 1e-6, key=lambda lg: lg.cumulative_end_nm)
        return self.legs[min(i, len(self.legs) - 1)]

    def position_at_distance(self, cumulative_nm: float) -> tuple[float, float]:
        """Interpolated (lat, lon) at a cumulative along-route distance.

        Linear interpolation in lat/lon within the containing leg. Legs are
        short enough (a few tens of nm) that the error against a true
        great-circle interior point is negligible for forecast sampling.
        """
        leg = self.leg_at_distance(cumulative_nm)
        span = leg.cumulative_end_nm - leg.cumulative_start_nm
        if span <= 0.0:
            return leg.start.lat, leg.start.lon
        frac = (cumulative_nm - leg.cumulative_start_nm) / span
        frac = max(0.0, min(1.0, frac))
        lat = leg.start.lat + frac * (leg.end.lat - leg.start.lat)
        lon = leg.start.lon + frac * (leg.end.lon - leg.start.lon)
        return lat, lon

    def distance_to_waypoint(self, index: int) -> float:
        """Along-route distance from the start to ``waypoints[index]``."""
        return self.legs[index - 1].cumulative_end_nm if index > 0 else 0.0

    def turn_backs(self) -> list[int]:
        """Waypoint indices where the track goes out and comes back on itself, as
        it does into a harbour and out the same channel."""
        reach = max(_TURNBACK_PROBES_NM)
        found: list[tuple[int, float]] = []  # (waypoint index, widest gap)
        for i in range(1, len(self.legs)):
            at = self.distance_to_waypoint(i)
            if at < reach or at + reach > self.total_nm:
                continue
            gap = 0.0
            for d in _TURNBACK_PROBES_NM:
                gap = max(gap, great_circle_nm(
                    *self.position_at_distance(at - d), *self.position_at_distance(at + d)
                ))
                if gap > _TURNBACK_TOLERANCE_NM:
                    break
            else:
                # Neighbouring waypoints can pass too: keep the tightest of them.
                if found and at - self.distance_to_waypoint(found[-1][0]) <= reach:
                    if gap < found[-1][1]:
                        found[-1] = (i, gap)
                else:
                    found.append((i, gap))
        return [i for i, _ in found]

    def _shape_breaks(
        self, threshold_nm: float, taken: Sequence[int], *, clusters: bool,
    ) -> list[int]:
        """Waypoint indices where the route shape says a passage ends: each
        turn-back and, with ``clusters``, one point inside each run of two or more
        short legs that has longer legs on both sides. None falls within
        ``threshold_nm`` of a route end, of a break in ``taken`` or of another."""
        n = len(self.legs)

        def clear(i: int, others: list[int]) -> bool:
            at = self.distance_to_waypoint(i)
            return all(
                abs(at - self.distance_to_waypoint(o)) >= threshold_nm
                for o in (0, n, *others)
            )

        breaks: list[int] = []
        turns = self.turn_backs()
        for i in turns:
            if clear(i, [*taken, *breaks]):
                breaks.append(i)
        if not clusters:
            return breaks
        first = 0
        while first < n:
            if self.legs[first].distance_nm >= threshold_nm:
                first += 1
                continue
            last = first  # one past the run
            while last < n and self.legs[last].distance_nm < threshold_nm:
                last += 1
            if first > 0 and last < n and last - first >= 2 and not any(
                first <= i <= last for i in turns
            ):
                middle = (self.distance_to_waypoint(first) + self.distance_to_waypoint(last)) / 2
                breaks.append(min(
                    range(first, last + 1),
                    key=lambda i: abs(self.distance_to_waypoint(i) - middle),
                ))
            first = last
        return breaks

    def split_at(self, breaks: Sequence[int]) -> list[PassageSegment]:
        """Cut the route at these waypoint indices. The passage legs returned hold
        every waypoint leg exactly once, in order; names are the waypoint names."""
        n = len(self.legs)
        if not n:
            return []
        cuts = [0, *sorted({i for i in breaks if 0 < i < n}), n]
        segments: list[PassageSegment] = []
        for first, last in pairwise(cuts):
            legs = self.legs[first:last]
            from_wp, to_wp = legs[0].start, legs[-1].end
            segments.append(
                PassageSegment(
                    index=len(segments),
                    from_name=from_wp.name,
                    to_name=to_wp.name,
                    from_wp=from_wp,
                    to_wp=to_wp,
                    legs=legs,
                    total_nm=sum(lg.distance_nm for lg in legs),
                )
            )
        return segments

    def detect_stops(
        self,
        threshold_nm: float = _PASSAGE_THRESHOLD_NM,
    ) -> list[PassageSegment]:
        """Passage legs between the stops the route shape shows (see
        :meth:`plan_stops`, which also takes named stops)."""
        return self.split_at(self._shape_breaks(threshold_nm, (), clusters=True))

    def plan_stops(
        self,
        places: Sequence[ArrivalPlace] = (),
        picked: Sequence[str] = (),
        threshold_nm: float = _PASSAGE_THRESHOLD_NM,
    ) -> StopPlan:
        """Cut the route into named passage legs.

        Each of the *picked* stop names (picker label, place name or alternate
        spelling) breaks the route at its closest waypoint, or at a turn-back close
        to it. Turn-backs elsewhere still break it. Runs of short legs do only when
        no picked stop set a break between the route ends. Other breaks and the
        route ends are named from the nearest of *places*, else the waypoint name.
        """
        from .arrival import matching, nearest  # arrival imports this module

        n = len(self.legs)
        names: dict[int, str] = {}  # waypoint index -> picked stop name
        unplaced: list[str] = []
        turns = self.turn_backs() if picked else []

        def off(place: ArrivalPlace, i: int) -> float:
            wp = self.waypoints[i]
            return great_circle_nm(place.lat, place.lon, wp.lat, wp.lon)

        for text in picked:
            candidates = matching(places, text)
            if not candidates:
                unplaced.append(f"{text} (not on the arrival list)")
                continue
            # A name used in two countries means the one the route goes to.
            gap, i, place = min(
                ((off(p, i), i, p) for p in candidates for i in range(len(self.waypoints))),
                key=lambda hit: hit[:2],
            )
            if gap > _STOP_MATCH_NM:
                unplaced.append(f"{text} (route passes {gap:.0f} NM off)")
                continue
            near_turns = [t for t in turns if off(place, t) <= _STOP_TURNBACK_NM]
            if near_turns:
                i = min(near_turns, key=lambda t: off(place, t))
            at = self.distance_to_waypoint(i)
            # A round trip ends where it began: the departure name goes first.
            if at <= _STOP_END_NM:
                i = 0
            elif self.total_nm - at <= _STOP_END_NM:
                i = n
            if i in names:
                if names[i] != place.name:
                    unplaced.append(f"{text} (same point on the route as {names[i]})")
                continue
            names[i] = place.name

        chosen = [i for i in names if 0 < i < n]
        breaks = chosen + self._shape_breaks(threshold_nm, chosen, clusters=not chosen)

        def name_of(i: int) -> str:
            if i in names:
                return names[i]
            wp = self.waypoints[i]
            hits = nearest(places, wp.lat, wp.lon, n=1, max_nm=_STOP_NAME_NM) if places else []
            return hits[0][0].name if hits else wp.name

        cuts = [0, *sorted(breaks), n]
        segments = tuple(
            replace(seg, from_name=name_of(first), to_name=name_of(last))
            for seg, (first, last) in zip(self.split_at(breaks), pairwise(cuts), strict=True)
        )
        return StopPlan(segments=segments, named=bool(chosen), unplaced=tuple(unplaced))

    def sample_points(self, step_nm: float) -> list[tuple[float, float, float]]:
        """Evenly spaced (cumulative_nm, lat, lon) samples, endpoints included."""
        if step_nm <= 0.0:
            raise ValueError("step_nm must be > 0")
        out: list[tuple[float, float, float]] = []
        d = 0.0
        while d < self.total_nm:
            lat, lon = self.position_at_distance(d)
            out.append((d, lat, lon))
            d += step_nm
        lat, lon = self.position_at_distance(self.total_nm)
        out.append((self.total_nm, lat, lon))
        return out


# ---------------------------------------------------------------------------
# GPX parsing
# ---------------------------------------------------------------------------


def _local(tag: str) -> str:
    """Strip an XML namespace: ``{ns}rtept`` -> ``rtept``."""
    return tag.rsplit("}", 1)[-1]


def _find_child_text(elem: ET.Element, name: str) -> str | None:
    for child in elem:
        if _local(child.tag) == name and child.text is not None:
            text = child.text.strip()
            return text or None
    return None


def _parse_points(container: ET.Element, point_tag: str) -> list[Waypoint]:
    points: list[Waypoint] = []
    seq = 0
    for elem in container:
        if _local(elem.tag) != point_tag:
            continue
        seq += 1
        try:
            lat = float(elem.attrib["lat"])
            lon = float(elem.attrib["lon"])
        except (KeyError, ValueError) as exc:
            raise RouteContentError(
                f"{point_tag} #{seq} is missing a numeric lat/lon"
            ) from exc
        # The Navionics Boating app exports <rtept> with no <name> child, so
        # fall back to a plain sequence label the briefing can print.
        name = _find_child_text(elem, "name") or f"WP{seq}"
        desc = _find_child_text(elem, "desc")
        points.append(Waypoint(name=name, lat=lat, lon=lon, description=desc))
    return points


def _build_legs(
    points: list[Waypoint],
) -> tuple[tuple[Waypoint, ...], tuple[Leg, ...]]:
    kept: list[Waypoint] = []
    legs: list[Leg] = []
    cumulative = 0.0
    for wp in points:
        if not kept:
            kept.append(wp)
            continue
        prev = kept[-1]
        dist = great_circle_nm(prev.lat, prev.lon, wp.lat, wp.lon)
        if dist < _MIN_LEG_NM:
            # Duplicate / coincident point — drop it rather than emit a zero leg.
            continue
        bearing = initial_bearing_deg(prev.lat, prev.lon, wp.lat, wp.lon)
        legs.append(
            Leg(
                index=len(legs),
                start=prev,
                end=wp,
                distance_nm=dist,
                bearing_deg=bearing,
                cumulative_start_nm=cumulative,
                cumulative_end_nm=cumulative + dist,
            )
        )
        cumulative += dist
        kept.append(wp)
    return tuple(kept), tuple(legs)


def parse_gpx(path: str | Path) -> Route:
    """Parse a GPX file into a :class:`Route`.

    Prefers a ``<rte>`` element; falls back to the first ``<trk>`` (its points
    are the concatenation of every ``<trkseg>``). Raises
    :class:`RouteFileError` for I/O or XML problems and
    :class:`RouteContentError` when the file holds no usable route.
    """
    p = Path(path)
    try:
        tree = ET.parse(p)
    except FileNotFoundError as exc:
        raise RouteFileError(f"GPX file not found: {p}") from exc
    except OSError as exc:
        raise RouteFileError(f"cannot read {p}: {exc}") from exc
    except ET.ParseError as exc:
        raise RouteFileError(f"{p} is not valid XML: {exc}") from exc

    root = tree.getroot()
    if _local(root.tag) != "gpx":
        raise RouteContentError(f"{p}: root element is <{_local(root.tag)}>, expected <gpx>")

    # <rte> path
    for elem in root:
        if _local(elem.tag) == "rte":
            name = _find_child_text(elem, "name") or p.stem
            points = _parse_points(elem, "rtept")
            if len(points) < 2:
                raise RouteContentError(f"{p}: <rte> {name!r} has fewer than 2 route points")
            waypoints, legs = _build_legs(points)
            if not legs:
                raise RouteContentError(f"{p}: <rte> {name!r} collapses to a single point")
            return Route(name=name, waypoints=waypoints, legs=legs)

    # <trk> fallback
    for elem in root:
        if _local(elem.tag) != "trk":
            continue
        name = _find_child_text(elem, "name") or p.stem
        trk_points: list[Waypoint] = []
        for seg in elem:
            if _local(seg.tag) == "trkseg":
                trk_points.extend(_parse_points(seg, "trkpt"))
        if len(trk_points) < 2:
            raise RouteContentError(f"{p}: <trk> {name!r} has fewer than 2 track points")
        waypoints, legs = _build_legs(trk_points)
        if not legs:
            raise RouteContentError(f"{p}: <trk> {name!r} collapses to a single point")
        return Route(name=name, waypoints=waypoints, legs=legs)

    raise RouteContentError(f"{p}: no <rte> or <trk> element found")


def load_route(path: str | Path) -> Route:
    """Public alias for :func:`parse_gpx`."""
    return parse_gpx(path)
