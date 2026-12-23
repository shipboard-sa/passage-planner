<!--
Purpose: Source of the public passage-planner "Acknowledgements" page: data sources and their required attributions.
Version: v1 (2026-12-23)
Scope: PRODUCTION - published into shipboard-sa/passage-planner as ACKNOWLEDGEMENTS.md through the publication pipeline.
Architecture: routing/wiki; private source is session-notes/influences-register.md (ships-pc repo). Public text only: no tracking ids.
Invocation: n/a (reference doc)
-->

# Acknowledgements

The passage planner stands on open data and on other people's published work. Credit is given here; a credit is not an endorsement by the data owner.

## Data

- **Restricted and protected areas:** ProtectedSeas Navigator (CC BY 4.0), distributed as ready-to-use files by [dirkwa/restricted-areas-data](https://github.com/dirkwa/restricted-areas-data). Required attribution: *Data: ProtectedSeas Navigator (CC BY 4.0). Zetterlind, V. et al. (2025). Navigator - a global database of verified marine protected and managed area regulations and boundaries. Scientific Data, 12, 1212. https://doi.org/10.1038/s41597-025-05535-2 The ProtectedSeas Navigator Map of Conservation Regulations, ProtectedSeas, https://map.navigatormap.org.* The data is summary data, may be incomplete or out of date, and is not a legal or compliance document; verify against official sources.
- **Charts:** [NOAA Electronic Navigational Charts](https://charts.noaa.gov/ENCs/ENCs.shtml) (US public domain).
- **Bathymetry:** [GEBCO](https://www.gebco.net/) global grid (attribution required).
- **Coastline:** [OpenStreetMap water polygons](https://osmdata.openstreetmap.de/) (ODbL, (c) OpenStreetMap contributors).
- **Coral reef extent:** UNEP-WCMC General Data License (excluding WDPA), https://www.unep-wcmc.org/en/general-data-license. No commercial use of the data or of work derived from it without written permission from UNEP-WCMC, and the data may not be redistributed; for that reason this repository ships no reef data, you download it from UNEP-WCMC yourself and use it under their terms. Required citation: *UNEP-WCMC, WorldFish Centre, WRI, TNC (2021). Global distribution of coral reefs, compiled from multiple sources including the Millennium Coral Reef Mapping Project. Version 4.1, updated by UNEP-WCMC. Includes contributions from IMaRS-USF and IRD (2005), IMaRS-USF (2005) and Spalding et al. (2001). Cambridge (UK): UN Environment Programme World Conservation Monitoring Centre. Data DOI: https://doi.org/10.34892/t2wk-5t34.*
- **Weather fronts:** NOAA Weather Prediction Center national forecast chart.
- **Forecast ensembles:** [Open-Meteo](https://open-meteo.com/).

This repository does not ship these datasets; you download them under their own terms.

## Ideas

- **WindSloth** by antmail123, a boat automation system built on these shared repositories (a private project, so there is no link). Two of its ideas shaped this planner: the local chart-data pipeline behind the obstacle checks, and the synoptic weather chart with isobars and fronts. Ideas only: the code here was written for this project.

Other credits are added with a link and licence when an idea from another project changes our design.

## Missing a credit?

Open an issue and say which part of your work shaped this one.
