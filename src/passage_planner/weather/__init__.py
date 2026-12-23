"""Forecast acquisition for route analysis."""

from __future__ import annotations

from .compare import (
    ForecastComparison,
    compare_route_forecasts,
    fetch_forecast_comparison,
    render_confidence_markdown,
)
from .field import (
    Field,
    corridor_grid,
    fetch_field,
    fetch_synoptic_grids,
    fetch_synoptic_grids_sync,
)
from .fronts import (
    fetch_wpc_fronts,
    fetch_wpc_fronts_sync,
    panels_for_chart_times,
    parse_wpc_fronts_js,
)
from .model import ForecastPoint, FrontalAnalysis, FrontalBoundary, RouteForecast, SynopticGrid
from .openmeteo import OpenMeteoClient, OpenMeteoConfig, fetch_route_forecast
from .tropical import (
    TropicalOutlook,
    TropicalSystem,
    fetch_tropical_outlook,
    fetch_tropical_outlook_sync,
    render_tropical_markdown,
)

__all__ = [
    "Field",
    "ForecastComparison",
    "ForecastPoint",
    "FrontalAnalysis",
    "FrontalBoundary",
    "OpenMeteoClient",
    "OpenMeteoConfig",
    "RouteForecast",
    "SynopticGrid",
    "TropicalOutlook",
    "TropicalSystem",
    "compare_route_forecasts",
    "corridor_grid",
    "fetch_field",
    "fetch_forecast_comparison",
    "fetch_route_forecast",
    "fetch_synoptic_grids",
    "fetch_synoptic_grids_sync",
    "fetch_tropical_outlook",
    "fetch_tropical_outlook_sync",
    "fetch_wpc_fronts",
    "fetch_wpc_fronts_sync",
    "panels_for_chart_times",
    "parse_wpc_fronts_js",
    "render_confidence_markdown",
    "render_tropical_markdown",
]
