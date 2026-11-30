"""Cypher for the impact dashboard.

Two entry points, a geopolitical event or a disruption, reach the same impact:
    (GeopoliticalEvent)-[:TRIGGERS|MAY_CAUSE]->(Disruption)-[:AFFECTS]->(InfrastructurePoint | SupplyCorridor)
    (Disruption)-[:AFFECTS]->(InfrastructurePoint | SupplyCorridor)
Flow at risk walks a border crossing with the same borderFlowId on both links
(the correct-traversal rule from the FLOWS_TO template), so gas is not double counted.
"""
from __future__ import annotations

# The MATCH prefix that binds `d` (the disruption(s)) for each mode. Everything
# downstream (AFFECTS, FLOWS_TO) is shared, so the impact queries differ only here.
_EVENT_PREFIX = (
    "MATCH (e:GeopoliticalEvent {geoEventId: $id})-[:TRIGGERS|MAY_CAUSE]->(d:Disruption)"
)
_DISRUPTION_PREFIX = "MATCH (d:Disruption {disruptionId: $id})"


def _prefix(mode: str) -> str:
    return _EVENT_PREFIX if mode == "event" else _DISRUPTION_PREFIX


# ---- Pickers (populate the dropdowns) -------------------------------------

EVENTS_LIST = """
MATCH (e:GeopoliticalEvent)
OPTIONAL MATCH (e)-[:TRIGGERS|MAY_CAUSE]->(d:Disruption)
RETURN e.geoEventId AS id,
       e.title AS title,
       e.eventType AS eventType,
       e.measureType AS measureType,
       toString(e.startDate) AS startDate,
       e.confidence AS confidence,
       e.dataNature AS dataNature,
       count(DISTINCT d) AS disruptions
ORDER BY startDate DESC, title
"""

DISRUPTIONS_LIST = """
MATCH (d:Disruption)
RETURN d.disruptionId AS id,
       d.title AS title,
       d.eventCategory AS category,
       d.cause AS cause,
       toString(d.startDate) AS startDate,
       d.isOngoing AS ongoing,
       d.confidence AS confidence
ORDER BY d.startDate DESC, title
"""


# ---- Header (details of the chosen item) ----------------------------------

EVENT_HEADER = """
MATCH (e:GeopoliticalEvent {geoEventId: $id})
RETURN e.title AS title, e.eventType AS eventType, e.measureType AS measureType,
       toString(e.startDate) AS startDate, toString(e.endDate) AS endDate,
       e.isOngoing AS ongoing, e.confidence AS confidence, e.dataNature AS dataNature,
       e.description AS description
"""

DISRUPTION_HEADER = """
MATCH (d:Disruption {disruptionId: $id})
RETURN d.title AS title, d.eventCategory AS eventCategory, d.cause AS cause,
       d.disruptionType AS disruptionType, d.assetType AS assetType,
       toString(d.startDate) AS startDate, toString(d.endDate) AS endDate,
       d.isOngoing AS ongoing, d.confidence AS confidence, d.description AS description
"""


# ---- Impact ----------------------------------------------------------------

def kpis(mode: str) -> str:
    return f"""
{_prefix(mode)}
OPTIONAL MATCH (d)-[:AFFECTS]->(ip:InfrastructurePoint)
OPTIONAL MATCH (d)-[:AFFECTS]->(c:SupplyCorridor)
RETURN count(DISTINCT d)  AS disruptions,
       count(DISTINCT ip) AS sites,
       count(DISTINCT c)  AS corridors
"""


def countries(mode: str) -> str:
    # Countries explicitly concerned by an event; for a disruption, the origin/destination it names.
    if mode == "event":
        return """
MATCH (e:GeopoliticalEvent {geoEventId: $id})-[r:CONCERNS]->(co:Country)
RETURN co.countryId AS Country, co.countryName AS Name, r.role AS Role
ORDER BY Role, Name
"""
    return """
MATCH (d:Disruption {disruptionId: $id})
RETURN d.originCountryKey AS Origin, d.destinationCountryKey AS Destination
"""


def sites(mode: str) -> str:
    return f"""
{_prefix(mode)}
MATCH (d)-[:AFFECTS]->(ip:InfrastructurePoint)
RETURN DISTINCT ip.pointLabel AS Point,
       ip.infrastructureType AS Type,
       ip.countryId AS Country,
       ip.isInterconnection AS `Interconnection`,
       ip.isCrossBorder AS `Cross-border`
ORDER BY Point
"""


def corridors(mode: str) -> str:
    return f"""
{_prefix(mode)}
MATCH (d)-[:AFFECTS]->(c:SupplyCorridor)
RETURN DISTINCT c.name AS Corridor,
       c.corridorType AS Type,
       c.originCountryId AS Origin,
       c.destinationCountryId AS Destination,
       c.avgPhysicalFlowKwhD AS FlowKwhD,
       c.qualityFlags AS Quality
ORDER BY FlowKwhD DESC
"""


def flow_at_risk(mode: str) -> str:
    # One row per border crossing (deduped on borderFlowId) at an affected site.
    return f"""
{_prefix(mode)}
MATCH (d)-[:AFFECTS]->(ip:InfrastructurePoint)
MATCH (a:Country)-[i:FLOWS_TO]->(ip)-[o:FLOWS_TO]->(b:Country)
WHERE i.borderFlowId = o.borderFlowId AND i.isActive
WITH DISTINCT i.borderFlowId AS bf, ip.pointLabel AS Point,
     a.countryId AS `From`, b.countryId AS `To`, i.avgFlowKwhD AS FlowKwhD
RETURN Point, `From`, `To`, FlowKwhD
ORDER BY FlowKwhD DESC
"""


def flow_total(mode: str) -> str:
    return f"""
{_prefix(mode)}
MATCH (d)-[:AFFECTS]->(ip:InfrastructurePoint)
MATCH (a:Country)-[i:FLOWS_TO]->(ip)-[o:FLOWS_TO]->(b:Country)
WHERE i.borderFlowId = o.borderFlowId AND i.isActive
WITH DISTINCT i.borderFlowId AS bf, i.avgFlowKwhD AS flow
RETURN sum(flow) AS totalFlowKwhD, count(bf) AS crossings
"""


def sites_geo(mode: str) -> str:
    # One row per affected site, with its per-site flow at risk (deduped on borderFlowId).
    return f"""
{_prefix(mode)}
MATCH (d)-[:AFFECTS]->(ip:InfrastructurePoint)
OPTIONAL MATCH (a:Country)-[i:FLOWS_TO]->(ip)-[o:FLOWS_TO]->(b:Country)
WHERE i.borderFlowId = o.borderFlowId AND i.isActive
WITH ip, collect(DISTINCT [i.borderFlowId, i.avgFlowKwhD]) AS flows
RETURN ip.sourcePointKey AS pointKey,
       ip.pointLabel AS label,
       ip.countryId AS country,
       ip.infrastructureType AS type,
       reduce(s = 0.0, x IN flows | s + coalesce(x[1], 0.0)) AS flowKwhD,
       size([x IN flows WHERE x[0] IS NOT NULL]) AS crossings
ORDER BY flowKwhD DESC
"""


def origins(mode: str) -> str:
    # Where the event/disruption comes from, to draw arcs toward the impacted sites.
    if mode == "event":
        return """
MATCH (e:GeopoliticalEvent {geoEventId: $id})-[r:CONCERNS]->(co:Country)
RETURN co.countryId AS country, r.role AS role
"""
    return """
MATCH (d:Disruption {disruptionId: $id})
RETURN d.originCountryKey AS origin, d.destinationCountryKey AS destination
"""


def map_countries(mode: str) -> str:
    # Countries the selection involves, with a role, for shading on the map.
    if mode == "event":
        return """
MATCH (e:GeopoliticalEvent {geoEventId: $id})-[r:CONCERNS]->(co:Country)
RETURN co.isoAlpha3 AS a3, co.countryName AS name, r.role AS role
UNION
MATCH (e:GeopoliticalEvent {geoEventId: $id})-[:TRIGGERS|MAY_CAUSE]->(:Disruption)-[:AFFECTS]->(c:SupplyCorridor)-[:ORIGIN_COUNTRY]->(oc:Country)
RETURN oc.isoAlpha3 AS a3, oc.countryName AS name, 'ORIGIN' AS role
UNION
MATCH (e:GeopoliticalEvent {geoEventId: $id})-[:TRIGGERS|MAY_CAUSE]->(:Disruption)-[:AFFECTS]->(c:SupplyCorridor)-[:DESTINATION_COUNTRY]->(dc:Country)
RETURN dc.isoAlpha3 AS a3, dc.countryName AS name, 'DESTINATION' AS role
"""
    return """
MATCH (d:Disruption {disruptionId: $id})-[:AFFECTS]->(c:SupplyCorridor)-[:ORIGIN_COUNTRY]->(oc:Country)
RETURN oc.isoAlpha3 AS a3, oc.countryName AS name, 'ORIGIN' AS role
UNION
MATCH (d:Disruption {disruptionId: $id})-[:AFFECTS]->(c:SupplyCorridor)-[:DESTINATION_COUNTRY]->(dc:Country)
RETURN dc.isoAlpha3 AS a3, dc.countryName AS name, 'DESTINATION' AS role
UNION
MATCH (d:Disruption {disruptionId: $id})-[:AFFECTS]->(ip:InfrastructurePoint)
MATCH (co:Country {countryId: ip.countryId})
RETURN co.isoAlpha3 AS a3, co.countryName AS name, 'AFFECTED' AS role
"""


def map_corridors(mode: str) -> str:
    # Affected corridors with their endpoints and the points along them (for routes).
    return f"""
{_prefix(mode)}
MATCH (d)-[:AFFECTS]->(c:SupplyCorridor)
OPTIONAL MATCH (c)-[:INCLUDES_POINT]->(p:InfrastructurePoint)
RETURN c.name AS name, c.corridorType AS ctype,
       c.originCountryId AS originA2, c.destinationCountryId AS destA2,
       c.observedAvgPhysicalFlowKwhD AS flowKwhD,
       collect(DISTINCT [p.sourcePointKey, p.pointLabel]) AS points
"""


# ---- Point drill-down (click a point on the map) --------------------------

POINT_META = """
MATCH (p:InfrastructurePoint {sourcePointKey: $k})
RETURN p.pointLabel AS label, p.infrastructureType AS type, p.countryId AS country,
       p.tsoCountryIds AS tsoCountries, p.isInterconnection AS interconnection,
       p.isCrossBorder AS crossBorder, p.commercialType AS commercial
"""

POINT_OPERATORS = """
MATCH (p:InfrastructurePoint {sourcePointKey: $k})<-[:REFERS_TO_POINT]-(:MeasurementPoint)<-[:OPERATES]-(o:Operator)
RETURN DISTINCT coalesce(o.operatorLabel, o.operatorKey) AS operator
ORDER BY operator
"""

POINT_ZONES = """
MATCH (p:InfrastructurePoint {sourcePointKey: $k})<-[:REFERS_TO_POINT]-(:MeasurementPoint)-[:BELONGS_TO]->(z:BalancingZone)
RETURN DISTINCT z.label AS zone ORDER BY zone
"""

POINT_FLOWS = """
MATCH (a:Country)-[i:FLOWS_TO]->(p:InfrastructurePoint {sourcePointKey: $k})-[o:FLOWS_TO]->(b:Country)
WHERE i.borderFlowId = o.borderFlowId
RETURN a.countryId AS `From`, b.countryId AS `To`,
       round(coalesce(i.avgFlowKwhD, 0) / 1000000.0, 2) AS `GWh/d`, i.isActive AS active
ORDER BY `GWh/d` DESC
"""

POINT_CORRIDORS = """
MATCH (c:SupplyCorridor)-[:INCLUDES_POINT]->(p:InfrastructurePoint {sourcePointKey: $k})
RETURN DISTINCT c.name AS corridor, c.corridorType AS type ORDER BY corridor
"""

POINT_DISRUPTIONS = """
MATCH (d:Disruption)-[:AFFECTS]->(p:InfrastructurePoint {sourcePointKey: $k})
RETURN d.title AS title, d.eventCategory AS category, toString(d.startDate) AS start,
       d.isOngoing AS ongoing
ORDER BY start DESC LIMIT 15
"""

POINT_FLOW_SERIES = """
MATCH (p:InfrastructurePoint {sourcePointKey: $k})<-[:REFERS_TO_POINT]-(:MeasurementPoint)<-[:OBSERVED_FOR]-(f:FlowObservation)
WHERE f.indicatorId = 'Physical Flow'
RETURN toString(f.gasDay) AS day, round(sum(f.value) / 1000000.0, 2) AS `GWh/d`
ORDER BY day
"""

# The operator's own stated reason, from the market message a disruption was built from.
DISRUPTION_UMM = """
MATCH (d:Disruption {disruptionId: $id})-[:DERIVED_FROM]->(u:UrgentMarketMessage)
RETURN u.unavailabilityReason AS reason, u.affectedAssetName AS asset,
       u.participantName AS operator, u.unavailabilityType AS type,
       toString(u.eventStart) AS start, toString(u.eventEnd) AS end
ORDER BY u.publicationAt DESC LIMIT 1
"""


# ---- Overview (graph-wide) -------------------------------------------------

OVERVIEW_COUNTS = """
RETURN COUNT { (x:Country) } AS countries,
       COUNT { (x:InfrastructurePoint) } AS points,
       COUNT { (x:Operator) } AS operators,
       COUNT { (x:SupplyCorridor) } AS corridors,
       COUNT { (x:Disruption) } AS disruptions,
       COUNT { (x:Disruption) WHERE x.isOngoing } AS ongoing,
       COUNT { (x:GeopoliticalEvent) } AS events
"""

DISRUPTION_TIMELINE = """
MATCH (d:Disruption) WHERE d.startDate IS NOT NULL
RETURN substring(toString(d.startDate), 0, 7) AS month,
       d.eventCategory AS category, count(*) AS n
ORDER BY month
"""

TOP_CORRIDORS = """
MATCH (c:SupplyCorridor)
RETURN c.name AS corridor,
       round(coalesce(c.observedAvgPhysicalFlowKwhD, 0) / 1000000.0, 1) AS gwhd
ORDER BY gwhd DESC LIMIT 12
"""

TOP_IMPORTERS = """
MATCH (a:Country)-[i:FLOWS_TO]->(:InfrastructurePoint)-[o:FLOWS_TO]->(b:Country)
WHERE i.borderFlowId = o.borderFlowId AND i.isActive
WITH DISTINCT i.borderFlowId AS bf, b.countryName AS country, i.avgFlowKwhD AS f
RETURN country, round(sum(f) / 1000000.0, 1) AS gwhd ORDER BY gwhd DESC LIMIT 12
"""

TOP_EXPORTERS = """
MATCH (c:SupplyCorridor) WHERE c.originCountryId IS NOT NULL
MATCH (oc:Country {countryId: c.originCountryId})
RETURN oc.countryName AS origin,
       round(sum(coalesce(c.observedAvgPhysicalFlowKwhD, 0)) / 1000000.0, 1) AS gwhd
ORDER BY gwhd DESC LIMIT 12
"""

ONGOING_DISRUPTIONS = """
MATCH (d:Disruption) WHERE d.isOngoing
RETURN d.title AS Title, d.eventCategory AS Category, d.assetType AS Asset,
       toString(d.startDate) AS Start
ORDER BY Start DESC LIMIT 100
"""


# ---- Supply & resilience (what-if) -----------------------------------------

EXPORTERS_LIST = """
MATCH (c:SupplyCorridor) WHERE c.originCountryId IS NOT NULL
MATCH (oc:Country {countryId: c.originCountryId})
RETURN DISTINCT c.originCountryId AS code, oc.countryName AS name ORDER BY name
"""

EXPORTER_IMPACT = """
MATCH (c:SupplyCorridor {originCountryId: $code})
OPTIONAL MATCH (c)-[:INCLUDES_POINT]->(p:InfrastructurePoint)
OPTIONAL MATCH (dc:Country {countryId: c.destinationCountryId})
RETURN c.name AS corridor, c.destinationCountryId AS destCode, dc.countryName AS dest,
       c.corridorType AS type,
       round(coalesce(c.observedAvgPhysicalFlowKwhD, 0) / 1000000.0, 1) AS gwhd,
       collect(DISTINCT [p.sourcePointKey, p.pointLabel]) AS points
ORDER BY gwhd DESC
"""

IMPORTERS_LIST = """
MATCH (:InfrastructurePoint)-[o:FLOWS_TO]->(b:Country) WHERE o.isActive
RETURN DISTINCT b.countryId AS code, b.countryName AS name ORDER BY name
"""

COUNTRY_IMPORT_MIX = """
MATCH (a:Country)-[i:FLOWS_TO]->(:InfrastructurePoint)-[o:FLOWS_TO]->(b:Country {countryId: $code})
WHERE i.borderFlowId = o.borderFlowId AND i.isActive
WITH DISTINCT i.borderFlowId AS bf, a.countryName AS source, i.avgFlowKwhD AS f
RETURN source AS Source, round(sum(f) / 1000000.0, 1) AS `GWh/d` ORDER BY `GWh/d` DESC
"""


def subgraph(mode: str) -> str:
    # Rows to build the impact graph: one per (disruption, affected thing).
    return f"""
{_prefix(mode)}
OPTIONAL MATCH (d)-[:AFFECTS]->(ip:InfrastructurePoint)
OPTIONAL MATCH (d)-[:AFFECTS]->(c:SupplyCorridor)
RETURN d.title AS disruption,
       collect(DISTINCT ip.pointLabel) AS sites,
       collect(DISTINCT c.name) AS corridors
"""
