<!--
Purpose: Last data-quality report on the ProtectedSeas restricted-area store, the 12-02 gap re-check,
    and the upstream defect report (filed 12-04).
Version: v2 (2026-12-04) - v2: upstream report filed.
    v1 (2026-12-02)
Scope: STANDALONE UTILITY - dated report. The table part is output of hydro/restricted_audit.py.
Architecture: passage-planner wiki; linked from Home.md and Chart-Data-Pipeline.md.
Invocation: n/a (reference doc). Regenerate the report part with
    python -m passage_planner.hydro.restricted_audit --root charts/protectedseas
-->

# Restricted-area data audit - v2026.11.16 with overrides v2

## Gap re-check, 2026-12-02

- Latest upstream release checked 12-02: v2026.11.23. Both regional files are byte-identical to the
  installed v2026.11.16 (`--dry-run` reports both "reused"), so the gaps below are current.
- **Mississippi (118 polygons) and Alabama (268): still no anchoring code at all.**
- **Louisiana: 6 of 172 polygons carry an anchoring restriction.**
- **Bahamas: all 43 polygons read "allowed"** - no restriction signal. Treat as no data.
- ABC islands: 3 "prohibited" are our Bonaire overrides; the other 5 read "allowed".
- Of the two text-ban candidates left below, neither is overridden: the ban names Zones 1a / 1b only.
- Known noise: the Florida Keys National Marine Sanctuary (NMS4) is coded anchoring "restricted", so
  anchoring anywhere inside it gives a tier-2 "check" nudge.

## Report (scratch copy of the store, overrides v2)

26804 polygons, 6662 sites. Restricted-area data: ProtectedSeas Navigator (CC BY 4.0), dataset 2026-11-16 - advisory, verify with the managing authority.

### Anchoring coverage by area (polygons, effective level after our overrides)

| Area | Polygons | Sites | prohibited | restricted | allowed | unknown | suppressed |
|---|---|---|---|---|---|---|---|
| NOLA - Port B box (27-30.6 N, 90.5-82.5 W) | 3367 | 556 | 45 | 48 | 33 | 2975 | 266 |
| Louisiana | 172 | 45 | 5 | 1 | 0 | 166 | 0 |
| Mississippi | 118 | 29 | 0 | 0 | 0 | 118 | 0 |
| Alabama | 268 | 33 | 0 | 0 | 0 | 268 | 0 |
| Florida | 7746 | 1608 | 254 | 136 | 152 | 6518 | 686 |
| Bahamas | 43 | 24 | 0 | 0 | 43 | 0 | 0 |
| Turks and Caicos | 35 | 26 | 0 | 31 | 4 | 0 | 0 |
| Puerto Rico | 1207 | 77 | 9 | 114 | 0 | 1084 | 0 |
| US Virgin Islands | 127 | 109 | 10 | 9 | 0 | 108 | 0 |
| British Virgin Islands | 59 | 54 | 22 | 16 | 0 | 21 | 0 |
| Lesser Antilles (11.5-18.8 N, 63.5-60.5 W) | 916 | 180 | 10 | 31 | 15 | 860 | 0 |
| ABC islands (11.9-12.7 N, 70.2-68.1 W) | 8 | 7 | 3 | 0 | 5 | 0 | 0 |

### Text states an anchoring ban, code does not (read before overriding)

| Site | Name | Code | Text |
|---|---|---|---|
| AICAN321 | Laurentian Channel Marine Protected Area - Zone 2A | unknown | The following activities may be carried out in the Marine Protected Area: (a) the navigation of vessels provided that there is no anchoring in Zone 1a or 1b; (b) fishing, other than commercial fishing, that is... |
| AICAN322 | Laurentian Channel Marine Protected Area - Zone 2B | unknown | The following activities may be carried out in the Marine Protected Area: (a) the navigation of vessels provided that there is no anchoring in Zone 1a or 1b; (b) fishing, other than commercial fishing, that is... |

### Polygon more than 150 km from the rest of its site

| Site | Name | Gap km | Centre |
|---|---|---|---|
| AIEC11b | Stetson-Miami Terrace Golden Crab Fishery Access Areas | 151 | 24.21, -80.99 |

### Our overrides

| Override | Polygons matched |
|---|---|
| RO-001 | 1 |
| RO-002 | 2 |
| RO-003 | 1 |
| RO-004 | 3575 |
| RO-005 | 1 |
| RO-006 | 1 |
| RO-007 | 1 |
| RO-008 | 1 |
| RO-009 | 1 |
| RO-010 | 1 |

### Changes since the previous installed version

No previous version installed.

### Listed arrival places inside a flagged zone (46 of 339)

| Place | Kind | Zones |
|---|---|---|
| Little Bay | anchorage | Little Bay Marine Park (check) |
| Sandy Island | anchorage | Sandy Island Marine Park (check) |
| The Baths | anchorage | Devil's Bay National Park (check) |
| Bloody Bay | anchorage | Bloody Bay Marine Park (check) |
| San Andres | port_of_entry | Seaflower (check) |
| Monte Cristi | anchorage | Montecristi Underwater National Park (check) |
| Paradise Beach | anchorage | Sandy Island-Oyster Bed Marine Protected Area (banned) |
| Sandy Island | anchorage | Sandy Island-Oyster Bed Marine Protected Area (banned) |
| Clarke's Court Bay (Woburn) | harbour | Woburn Clarkes Court Bay Marine Protected Area (check) |
| Le Phare Bleu Marina | harbour | Woburn Clarkes Court Bay Marine Protected Area (check) |
| Deshaies | port_of_entry | Guadeloupe Specially Protected Area (Cartagena Convention) (check) |
| Malendure | anchorage | Guadeloupe Specially Protected Area (Cartagena Convention) (check) |
| Riviere Sens | port_of_entry | Guadeloupe Specially Protected Area (Cartagena Convention) (check) |
| French Harbour | harbour | Bay Islands Marine National Park - ZDE French Harbour (check) |
| Oakridge | harbour | Bay Islands Marine National Park - ZDE Oak Ridge (check) |
| Manatee Bay | anchorage | Portland Bight Protected Area (check) |
| Negril | anchorage | Negril Marine Mark (check) |
| Punta Allen | anchorage | Sian Ka'an (check) |
| Xcalak | harbour | Arrecifes de Xcalak (check) |
| Isla Mujeres | port_of_entry | Costa Occidental de Isla Mujeres, Punta Cancun and Punta Nizuc (check); Costa Occidental de Isla Mujeres, Punta Cancun and Punta Nizuc - Isla Mujeres - Subzona de Uso Público Pastos Marinos y Arenales (check) |
| Esperanza | anchorage | Reserva Natural de las Bahías Bioluminiscentes de Vieques Natural Reserve (check) |
| Anse de Colombier | anchorage | Saint Barthélémy National Nature Reserve (check) |
| Anse de Grand Cul-de-Sac | anchorage | Saint Barthélémy National Nature Reserve (check) |
| Anse Cochon | anchorage | The Canaries/Anse la Raye Marine Management Area (check) |
| Anse des Pitons | anchorage | Pitons Management Area (check); Soufriere Marine Management Area (check) |
| Marigot Bay | port_of_entry | The Canaries/Anse la Raye Marine Management Area (check) |
| Soufriere | port_of_entry | Soufriere Marine Management Area (check) |
| Tobago Cays | anchorage | Tobago Cays Marine Park Protection Zone (check) |
| West Caicos | anchorage | West Caicos Marine National Park (check) |
| Buck Island | anchorage | Buck Island Reef National Monument (banned); St Croix Management Area (check) |
| Christiansted | port_of_entry | St Croix Management Area (check) |
| Frederiksted | harbour | St Croix Management Area (check) |
| Salt River Bay | anchorage | Salt River Bay National Historical Park and Ecological Preserve (check); Salt River Marine Reserve and Wildlife Sanctuary (check); St Croix Management Area (check) |
| Cruz Bay | port_of_entry | St Thomas / St John Management Area (check) |
| Francis Bay | anchorage | St Thomas / St John Management Area (check); Virgin Islands National Park (check) |
| Hawksnest Bay | anchorage | St Thomas / St John Management Area (check); Virgin Islands National Park (check) |
| Charlotte Amalie | port_of_entry | St Thomas / St John Management Area (check) |
| Christmas Cove | anchorage | St Thomas / St John Management Area (check) |
| Magens Bay | anchorage | St Thomas / St John Management Area (check) |
| Red Hook | harbour | St Thomas / St John Management Area (check) |

... and 6 more.


## Report to the data maintainer (dirkwa/restricted-areas-data) - FILED 2026-12-04

Posted as https://github.com/dirkwa/restricted-areas-data/issues/29 (the owner: "Post it", after seeing the text; account hutchel). The posted text is an
expanded form of the table below, each record re-read from the raw `.fgb` files first. When it is answered or a
new release changes these sites, re-check overrides RO-001..RO-010 against it.

Dataset v2026.11.16. Possible errors found while using the extracts (source: ProtectedSeas Navigator):

| Site | Observation |
|---|---|
| AIFL1051 Terra Ceia Aquatic Preserve | one polygon lies in St. Joseph Bay (about 29.8 N 85.4 W), far from Port B Bay |
| AIAN16, AIAN22 Bonaire / Klein Bonaire | anchoring coded allowed; the summary says anchoring is prohibited in the Marine Park |
| AIAN33, AIAN32 Statia National Marine Park reserves | anchoring coded allowed; summary: "Fishing and anchoring is prohibited." |
| FLBSZ906 Newfound Harbor Channel | anchoring coded allowed; the site name is a no-anchoring zone for masted vessels |
| NPS14a Dry Tortugas Research Natural Area | anchoring coded unknown; summary: "Anchoring is prohibited." |
| AIJM29 Portland Bight, AIJM15 Negril | anchoring coded allowed; summary prohibits anchoring outside designated facilities or zones |
