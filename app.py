"""GeoResilience — Impact Explorer.

Pick a geopolitical event or a disruption and see its impact across the gas
supply graph: the disruptions it drives, the infrastructure points and supply
corridors affected, the countries concerned, and the border-flow volume at risk.

Run from the repo root (or this folder):
    streamlit run dashboard/app.py
Needs NEO4J_URI / NEO4J_PASSWORD (see dashboard/.env.example).
"""
from __future__ import annotations

import csv
import html
import json
import math
import os

import pandas as pd
import pydeck as pdk
import streamlit as st

from neo4j_client import Neo4jClient, Neo4jError
import geo
import queries as Q

# Streamlit reruns app.py on change but keeps imported sub-modules cached; reload
# the pure data/helper modules each run so edits to them take effect without a
# full server restart.
import importlib
importlib.reload(geo)
importlib.reload(Q)

st.set_page_config(
    page_title="GeoResilience — Impact Explorer",
    page_icon="🛰️",
    layout="wide",
)

# When deployed (e.g. Streamlit Community Cloud) there is no .env; connection
# values come from st.secrets. Mirror them into the environment so neo4j_client's
# os.getenv path works identically locally and in the cloud.
try:
    for _k in ("NEO4J_URI", "NEO4J_USER", "NEO4J_USERNAME", "NEO4J_PASSWORD", "NEO4J_DATABASE"):
        if not os.getenv(_k) and _k in st.secrets:
            os.environ[_k] = str(st.secrets[_k])
except Exception:
    pass

KWH_PER_GWH = 1_000_000


# --- data access (cached) ---------------------------------------------------

@st.cache_resource(show_spinner=False)
def get_client() -> Neo4jClient:
    client = Neo4jClient()
    client.verify()
    return client


@st.cache_data(ttl=300, show_spinner=False)
def run(statement: str, params: dict | None = None) -> list[dict]:
    return get_client().run(statement, params)


def df(rows: list[dict]) -> pd.DataFrame:
    return pd.DataFrame(rows)


def gwh(kwh: float | None) -> float:
    return round((kwh or 0) / KWH_PER_GWH, 2)


# --- small UI helpers -------------------------------------------------------

def badge(text: str) -> str:
    return (
        f"<span style='background:#1f2a44;color:#9db4ff;padding:2px 8px;"
        f"border-radius:10px;font-size:0.8rem;margin-right:6px'>{html.escape(str(text))}</span>"
    )


def impact_graph_dot(mode: str, item_label: str, rows: list[dict]) -> str:
    """A left-to-right impact graph: item -> disruptions -> sites / corridors."""
    lines = [
        "digraph G {",
        "rankdir=LR; bgcolor=transparent;",
        'node [style=filled, fontname="Helvetica", fontcolor="#e6e9f0", color="#2b3658"];',
        'edge [color="#5b68aa", arrowsize=0.7];',
    ]
    root_color = "#b23b5e" if mode == "event" else "#c0632a"
    root_id = "root"
    lines.append(
        f'{root_id} [label="{_esc(item_label)}", shape=box, fillcolor="{root_color}"];'
    )
    seen: set[str] = set()
    for i, r in enumerate(rows):
        d_id = f"d{i}"
        lines.append(
            f'{d_id} [label="{_esc(r.get("disruption") or "disruption")}", '
            f'shape=box, fillcolor="#2d4a7c"];'
        )
        lines.append(f"{root_id} -> {d_id};")
        for j, s in enumerate(r.get("sites") or []):
            nid = f"s{i}_{j}"
            if nid in seen:
                continue
            seen.add(nid)
            lines.append(f'{nid} [label="{_esc(s)}", shape=ellipse, fillcolor="#2f6b4f"];')
            lines.append(f"{d_id} -> {nid};")
        for j, c in enumerate(r.get("corridors") or []):
            nid = f"c{i}_{j}"
            if nid in seen:
                continue
            seen.add(nid)
            lines.append(f'{nid} [label="{_esc(c)}", shape=parallelogram, fillcolor="#6b5a2f"];')
            lines.append(f"{d_id} -> {nid};")
    lines.append("}")
    return "\n".join(lines)


def _esc(text: str) -> str:
    return str(text).replace('"', "'")


# --- map ---------------------------------------------------------------------

@st.cache_data(show_spinner=False)
def load_coords() -> dict[str, tuple[float, float]]:
    """pointKey -> (lat, lon) from the pre-built point_coords.csv."""
    path = os.path.join(os.path.dirname(__file__), "point_coords.csv")
    coords: dict[str, tuple[float, float]] = {}
    try:
        with open(path, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                try:
                    coords[row["pointKey"]] = (float(row["lat"]), float(row["lon"]))
                except (TypeError, ValueError, KeyError):
                    pass
    except FileNotFoundError:
        pass
    return coords


@st.cache_data(show_spinner=False)
def load_geojson() -> dict:
    """World country shapes (feature.id = ISO alpha-3). Used to shade countries."""
    path = os.path.join(os.path.dirname(__file__), "world_countries.geojson")
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return {"type": "FeatureCollection", "features": []}


@st.cache_data(show_spinner=False)
def load_pipelines() -> dict | None:
    """Real European gas pipeline geometry (SciGRID_gas), as a backdrop."""
    path = os.path.join(os.path.dirname(__file__), "pipelines.geojson")
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return None


# Colour per role (RGB); alpha added per layer.
ROLE_RGB = {
    "SUPPLIER": [70, 130, 220], "ORIGIN": [70, 130, 220],
    "ANNOUNCED_IN": [150, 100, 210],
    "DESTINATION": [200, 55, 50], "RECIPIENT": [200, 55, 50],
    "AFFECTED": [230, 160, 60], "MENTIONED": [230, 160, 60],
}
ROLE_PRIORITY = ["SUPPLIER", "ANNOUNCED_IN", "ORIGIN", "DESTINATION",
                 "RECIPIENT", "AFFECTED", "MENTIONED"]


def flow_color(flow: float, max_flow: float) -> list[int]:
    """Orange (low) to red (high); grey when there is no flow."""
    if flow <= 0:
        return [120, 140, 170, 170]
    t = min(flow / max_flow, 1.0) if max_flow > 0 else 0.0
    return [int(255 + t * -55), int(170 + t * -130), int(60 + t * -15), 220]


def _dist(a: tuple[float, float] | None, b: tuple[float, float]) -> float:
    if not a:
        return b[1]
    return math.hypot(a[0] - b[0], a[1] - b[1])


def build_map(mode: str, item_id: str):
    coords = load_coords()

    # 1) affected points (red, sized by flow at risk)
    affected: dict[str, dict] = {}
    max_gwh = 0.0
    for s in run(Q.sites_geo(mode), {"id": item_id}):
        c = coords.get(s["pointKey"])
        if not c:
            continue
        g = gwh(s.get("flowKwhD"))
        max_gwh = max(max_gwh, g)
        affected[s["pointKey"]] = {"label": s["label"], "lat": c[0], "lon": c[1], "flow": g}

    # 2) corridor routes (origin -> points along it -> destination) + their points
    paths, corridor_points = [], {}
    for cr in run(Q.map_corridors(mode), {"id": item_id}):
        o = geo.centroid(cr.get("originA2"))
        dcen = geo.centroid(cr.get("destA2"))
        keys = []
        for pair in cr.get("points") or []:
            if isinstance(pair, list) and pair and pair[0] in coords:
                key = pair[0]
                corridor_points[key] = {
                    "label": (pair[1] if len(pair) > 1 else None) or key,
                    "lat": coords[key][0], "lon": coords[key][1],
                }
                keys.append(key)
        keys.sort(key=lambda k: _dist(o, coords[k]))
        seq: list[tuple[float, float]] = []
        if o:
            seq.append(o)
        seq += [coords[k] for k in keys]
        if dcen:
            seq.append(dcen)
        if len(seq) >= 2:
            fg = gwh(cr.get("flowKwhD"))
            paths.append({
                "path": [[lon, lat] for (lat, lon) in seq],
                "name": cr["name"],
                "tooltip": f"Corridor: {cr['name']}"
                           + (f" — {fg:.1f} GWh/d" if fg else ""),
                "color": [120, 170, 255, 200],
            })

    # 3) involved countries (shaded by role)
    roles_by_a3: dict[str, set] = {}
    name_by_a3: dict[str, str] = {}
    for r in run(Q.map_countries(mode), {"id": item_id}):
        a3 = r.get("a3")
        if not a3:
            continue
        name_by_a3[a3] = r.get("name") or a3
        roles_by_a3.setdefault(a3, set()).add(r.get("role") or "AFFECTED")

    def pick_role(roles: set) -> str:
        for role in ROLE_PRIORITY:
            if role in roles:
                return role
        return "AFFECTED"

    feats = []
    for f in load_geojson().get("features", []):
        a3 = f.get("id")
        if a3 in roles_by_a3:
            role = pick_role(roles_by_a3[a3])
            rgb = ROLE_RGB.get(role, [230, 160, 60])
            tip = f"{name_by_a3.get(a3, a3)} — {role.replace('_', ' ').title()}"
            feats.append({
                "type": "Feature", "id": a3, "geometry": f["geometry"],
                "tooltip": tip,
                "properties": {"tooltip": tip, "fill": rgb + [65], "line": rgb + [200]},
            })

    if not affected and not paths and not feats:
        return None, 0

    # --- layers (drawn bottom to top) ---
    layers = []
    pipelines = load_pipelines()
    if pipelines:
        layers.append(pdk.Layer(
            "GeoJsonLayer", id="pipelines", data=pipelines, pickable=False,
            stroked=True, filled=False, get_line_color=[90, 115, 155, 110],
            line_width_min_pixels=1, get_line_width=1,
        ))
    if feats:
        layers.append(pdk.Layer(
            "GeoJsonLayer", id="countries",
            data={"type": "FeatureCollection", "features": feats},
            pickable=True, stroked=True, filled=True,
            get_fill_color="properties.fill", get_line_color="properties.line",
            line_width_min_pixels=1,
        ))
    if paths:
        layers.append(pdk.Layer(
            "PathLayer", id="corridors", data=paths, pickable=True, get_path="path",
            get_color="color", get_width=4, width_min_pixels=3, width_units="pixels",
        ))
    grey = [{"pointKey": k, "label": v["label"], "lon": v["lon"], "lat": v["lat"],
             "tooltip": v["label"]}
            for k, v in corridor_points.items() if k not in affected]
    if grey:
        layers.append(pdk.Layer(
            "ScatterplotLayer", id="corridor-points", data=grey,
            get_position=["lon", "lat"], get_radius=6000,
            get_fill_color=[150, 160, 185, 190], pickable=True, radius_min_pixels=3,
        ))
    apts = [{
        "pointKey": k, "label": v["label"], "lon": v["lon"], "lat": v["lat"],
        "radius": 9000 + (v["flow"] ** 0.5) * 5000,
        "color": flow_color(v["flow"], max_gwh),
        "tooltip": f"{v['label']} — " + (f"{v['flow']:.1f} GWh/d at risk"
                                         if v["flow"] else "no active border flow"),
    } for k, v in affected.items()]
    if apts:
        layers.append(pdk.Layer(
            "ScatterplotLayer", id="affected-points", data=apts,
            get_position=["lon", "lat"], get_radius="radius", get_fill_color="color",
            pickable=True, stroked=True, get_line_color=[255, 255, 255, 180],
            line_width_min_pixels=1, radius_min_pixels=4,
        ))
    if paths:
        labels = [{"lon": p["path"][len(p["path"]) // 2][0],
                   "lat": p["path"][len(p["path"]) // 2][1], "text": p["name"]}
                  for p in paths]
        layers.append(pdk.Layer(
            "TextLayer", data=labels, get_position=["lon", "lat"], get_text="text",
            get_size=12, get_color=[205, 222, 255, 230], size_min_pixels=10,
        ))

    # view centred on everything plotted
    all_lat = ([v["lat"] for v in affected.values()]
               + [v["lat"] for v in corridor_points.values()]
               + [pt[1] for p in paths for pt in p["path"]])
    all_lon = ([v["lon"] for v in affected.values()]
               + [v["lon"] for v in corridor_points.values()]
               + [pt[0] for p in paths for pt in p["path"]])
    lat_c = sum(all_lat) / len(all_lat) if all_lat else 50.0
    lon_c = sum(all_lon) / len(all_lon) if all_lon else 10.0
    view = pdk.ViewState(latitude=lat_c, longitude=lon_c, zoom=3.7, pitch=25)
    deck = pdk.Deck(
        layers=layers, initial_view_state=view, map_style="dark",
        tooltip={"html": "{tooltip}",
                 "style": {"backgroundColor": "#172036", "color": "#e6e9f0"}},
    )
    index = {k: {"label": v["label"], "affected": True} for k, v in affected.items()}
    for k, v in corridor_points.items():
        index.setdefault(k, {"label": v["label"], "affected": False})
    return deck, index


def render_point_detail(point_key: str) -> None:
    """Drill-down panel for one infrastructure point."""
    meta = run(Q.POINT_META, {"k": point_key})
    if not meta:
        st.info("No details found for this point.")
        return
    m = meta[0]
    st.subheader(f"📍 {m.get('label') or point_key}")
    tags = [m.get("type"), m.get("commercial"),
            "interconnection" if m.get("interconnection") else None,
            "cross-border" if m.get("crossBorder") else None,
            (m.get("country") or (", ".join(m.get("tsoCountries") or []) or None))]
    st.markdown(" ".join(badge(t) for t in tags if t), unsafe_allow_html=True)

    operators = [r["operator"] for r in run(Q.POINT_OPERATORS, {"k": point_key}) if r.get("operator")]
    zones = [r["zone"] for r in run(Q.POINT_ZONES, {"k": point_key}) if r.get("zone")]
    corridors = run(Q.POINT_CORRIDORS, {"k": point_key})
    flows = run(Q.POINT_FLOWS, {"k": point_key})
    disruptions = run(Q.POINT_DISRUPTIONS, {"k": point_key})

    c1, c2 = st.columns(2)
    with c1:
        st.markdown("**Operators**")
        st.write(", ".join(operators) if operators else "—")
        st.markdown("**Balancing zone(s)**")
        st.write(", ".join(zones) if zones else "—")
        st.markdown("**On corridors**")
        st.write(", ".join(f"{r['corridor']}" for r in corridors) if corridors else "—")
    with c2:
        st.markdown("**Border flows through this point**")
        if flows:
            fdf = df(flows)
            fdf["crossing"] = fdf["From"].astype(str) + " → " + fdf["To"].astype(str)
            st.dataframe(fdf[["crossing", "GWh/d", "active"]],
                         use_container_width=True, hide_index=True)
        else:
            st.write("—")

    series = run(Q.POINT_FLOW_SERIES, {"k": point_key})
    if series:
        st.markdown("**Physical flow (GWh/d, recent window)**")
        sdf = df(series).set_index("day")
        st.line_chart(sdf["GWh/d"], height=200)

    st.markdown(f"**Disruption history** ({len(disruptions)} most recent)")
    if disruptions:
        st.dataframe(df(disruptions), use_container_width=True, hide_index=True)
    else:
        st.write("—")


# --- what-if (exporter) map -------------------------------------------------

def build_supply_map(origin_code: str, rows: list[dict]):
    """Map for the exporter what-if: origin → destinations, with corridor points."""
    coords = load_coords()
    o = geo.centroid(origin_code)
    arcs, dests, ptmarks = [], [], []
    for r in rows:
        dc = geo.centroid(r.get("destCode"))
        flow = r.get("gwhd") or 0
        if o and dc:
            arcs.append({"from": [o[1], o[0]], "to": [dc[1], dc[0]],
                         "tooltip": f"{r['corridor']} — {flow} GWh/d"})
            dests.append({"lon": dc[1], "lat": dc[0],
                          "radius": 22000 + (flow ** 0.5) * 7000,
                          "tooltip": f"{r.get('dest') or r.get('destCode')} — {flow} GWh/d"})
        for pair in r.get("points") or []:
            if isinstance(pair, list) and pair and pair[0] in coords:
                c = coords[pair[0]]
                ptmarks.append({"lon": c[1], "lat": c[0], "tooltip": pair[1] or pair[0]})
    layers = []
    pipelines = load_pipelines()
    if pipelines:
        layers.append(pdk.Layer("GeoJsonLayer", id="pipelines2", data=pipelines,
                                pickable=False, stroked=True, filled=False,
                                get_line_color=[90, 115, 155, 100], line_width_min_pixels=1))
    if arcs:
        layers.append(pdk.Layer("ArcLayer", data=arcs, get_source_position="from",
                                get_target_position="to", get_width=3,
                                get_source_color=[90, 160, 230, 180],
                                get_target_color=[220, 50, 47, 200], pickable=True))
    if ptmarks:
        layers.append(pdk.Layer("ScatterplotLayer", data=ptmarks,
                                get_position=["lon", "lat"], get_radius=6000,
                                get_fill_color=[150, 160, 185, 190], pickable=True,
                                radius_min_pixels=2))
    if dests:
        layers.append(pdk.Layer("ScatterplotLayer", data=dests, get_position=["lon", "lat"],
                                get_radius="radius", get_fill_color=[220, 50, 47, 200],
                                pickable=True, stroked=True, get_line_color=[255, 255, 255, 170],
                                line_width_min_pixels=1, radius_min_pixels=5))
    if o:
        layers.append(pdk.Layer("ScatterplotLayer",
                                data=[{"lon": o[1], "lat": o[0], "tooltip": "origin"}],
                                get_position=["lon", "lat"], get_radius=40000,
                                get_fill_color=[90, 160, 230, 220], pickable=False))
    lats = ([o[0]] if o else []) + [d["lat"] for d in dests]
    lons = ([o[1]] if o else []) + [d["lon"] for d in dests]
    view = pdk.ViewState(latitude=sum(lats) / len(lats) if lats else 50.0,
                         longitude=sum(lons) / len(lons) if lons else 10.0, zoom=3.3, pitch=25)
    return pdk.Deck(layers=layers, initial_view_state=view, map_style="dark",
                    tooltip={"html": "{tooltip}",
                             "style": {"backgroundColor": "#172036", "color": "#e6e9f0"}})


def build_risk_map(anomalies: list[dict], risk_points: list[dict]):
    """Risk map: flow-drop anomalies (red) and ongoing-disruption points (amber)
    over the real pipeline network."""
    coords = load_coords()
    layers = []
    pipelines = load_pipelines()
    if pipelines:
        layers.append(pdk.Layer(
            "GeoJsonLayer", id="pipes_risk", data=pipelines, pickable=False,
            stroked=True, filled=False, get_line_color=[90, 115, 155, 90],
            line_width_min_pixels=1))

    dmarks = []
    for r in risk_points:
        c = coords.get(r.get("pointKey"))
        if not c:
            continue
        n = r.get("ongoing") or 0
        dmarks.append({"lon": c[1], "lat": c[0], "radius": 9000 + (n ** 0.5) * 6000,
                       "tooltip": f"{r.get('label')} — {n} ongoing disruption(s)"})
    if dmarks:
        layers.append(pdk.Layer(
            "ScatterplotLayer", data=dmarks, get_position=["lon", "lat"],
            get_radius="radius", get_fill_color=[230, 160, 60, 140], pickable=True,
            stroked=True, get_line_color=[230, 160, 60, 220], line_width_min_pixels=1,
            radius_min_pixels=3))

    amarks = []
    for r in anomalies:
        c = coords.get(r.get("pointKey"))
        if not c:
            continue
        pct = r.get("Change %") or 0
        sev = min(abs(pct) / 100.0, 1.0)
        amarks.append({
            "lon": c[1], "lat": c[0], "radius": 12000 + sev * 22000,
            "color": [225, int(95 - sev * 70), int(70 - sev * 35), 230],
            "tooltip": f"{r.get('Point')} — flow {r.get('Baseline GWh/d')}→"
                       f"{r.get('Recent GWh/d')} GWh/d ({int(pct)}%)"})
    if amarks:
        layers.append(pdk.Layer(
            "ScatterplotLayer", id="anomalies", data=amarks, get_position=["lon", "lat"],
            get_radius="radius", get_fill_color="color", pickable=True, stroked=True,
            get_line_color=[255, 255, 255, 200], line_width_min_pixels=1, radius_min_pixels=5))

    allc = [coords[r["pointKey"]] for r in (anomalies + risk_points)
            if r.get("pointKey") in coords]
    lat_c = sum(x[0] for x in allc) / len(allc) if allc else 50.0
    lon_c = sum(x[1] for x in allc) / len(allc) if allc else 10.0
    view = pdk.ViewState(latitude=lat_c, longitude=lon_c, zoom=3.6, pitch=25)
    deck = pdk.Deck(layers=layers, initial_view_state=view, map_style="dark",
                    tooltip={"html": "{tooltip}",
                             "style": {"backgroundColor": "#172036", "color": "#e6e9f0"}})
    return deck, len(amarks), len(dmarks)


# --- views ------------------------------------------------------------------

def render_overview() -> None:
    st.title("GeoResilience — Overview")
    st.caption("State of the European gas-supply knowledge graph")
    counts = (run(Q.OVERVIEW_COUNTS) or [{}])[0]
    cols = st.columns(6)
    cols[0].metric("Countries", counts.get("countries", 0))
    cols[1].metric("Infra points", counts.get("points", 0))
    cols[2].metric("Corridors", counts.get("corridors", 0))
    cols[3].metric("Disruptions", f"{counts.get('disruptions', 0):,}")
    cols[4].metric("Ongoing", counts.get("ongoing", 0))
    cols[5].metric("Geopolitical events", counts.get("events", 0))
    st.divider()

    tl = run(Q.DISRUPTION_TIMELINE)
    if tl:
        tdf = df(tl)
        pivot = (tdf.pivot_table(index="month", columns="category", values="n",
                                 aggfunc="sum").fillna(0))
        st.markdown("**Disruptions over time** (by month, stacked by category)")
        st.bar_chart(pivot, height=260)

    col1, col2 = st.columns(2)
    with col1:
        st.markdown("**Top corridors by observed flow (GWh/d)**")
        cc = run(Q.TOP_CORRIDORS)
        if cc:
            st.bar_chart(df(cc).set_index("corridor")["gwhd"], horizontal=True, height=330)
    with col2:
        st.markdown("**Top importing countries (GWh/d)**")
        im = run(Q.TOP_IMPORTERS)
        if im:
            st.bar_chart(df(im).set_index("country")["gwhd"], horizontal=True, height=330)

    col3, col4 = st.columns(2)
    with col3:
        st.markdown("**Supply by origin / exporter (GWh/d)**")
        ex = run(Q.TOP_EXPORTERS)
        if ex:
            st.bar_chart(df(ex).set_index("origin")["gwhd"], horizontal=True, height=300)
    with col4:
        st.markdown(f"**Ongoing disruptions** ({counts.get('ongoing', 0)})")
        og = run(Q.ONGOING_DISRUPTIONS)
        if og:
            st.dataframe(df(og), use_container_width=True, hide_index=True, height=300)


def render_impact_explorer() -> None:
    mode_label = st.sidebar.radio(
        "Start from", ["Geopolitical event", "Disruption"],
        help="An event fans out through the disruptions it triggers; a disruption goes straight to its impact.",
    )
    mode = "event" if mode_label == "Geopolitical event" else "disruption"

    if mode == "event":
        options = run(Q.EVENTS_LIST)
        def fmt(o: dict) -> str:
            return f"{o['startDate'] or '—'} · {o['title']}  ({o.get('disruptions', 0)} disr.)"
    else:
        options = run(Q.DISRUPTIONS_LIST)
        def fmt(o: dict) -> str:
            flag = " · ongoing" if o.get("ongoing") else ""
            return f"{o['startDate'] or '—'} · {o['title']}{flag}"

    if not options:
        st.info(f"No {mode}s found in the graph yet.")
        return

    choice = st.sidebar.selectbox(f"Choose a {mode}", options, format_func=fmt, index=0)
    item_id = choice["id"]
    st.sidebar.caption(f"`{item_id}`")

    header = run(Q.EVENT_HEADER if mode == "event" else Q.DISRUPTION_HEADER, {"id": item_id})
    h = header[0] if header else {}
    st.title(h.get("title") or choice["title"])

    meta = []
    if mode == "event":
        meta += [h.get("eventType"), h.get("measureType"), h.get("dataNature")]
    else:
        meta += [h.get("eventCategory"), h.get("cause"), h.get("disruptionType"), h.get("assetType")]
    meta += [
        f"{h.get('startDate') or '?'} → {h.get('endDate') or ('ongoing' if h.get('ongoing') else '?')}",
        f"confidence: {h.get('confidence') or '?'}",
    ]
    st.markdown(" ".join(badge(m) for m in meta if m), unsafe_allow_html=True)

    if h.get("description"):
        with st.expander("Description"):
            st.write(h["description"])
    if mode == "disruption":
        umm = run(Q.DISRUPTION_UMM, {"id": item_id})
        if umm and umm[0].get("reason"):
            with st.expander("Operator's stated reason (from the market message)"):
                u = umm[0]
                st.write(u["reason"])
                st.caption(f"{u.get('operator') or ''} · asset: {u.get('asset') or '—'} · "
                           f"{u.get('type') or ''}")

    k = (run(Q.kpis(mode), {"id": item_id}) or [{}])[0]
    ft = (run(Q.flow_total(mode), {"id": item_id}) or [{}])[0]
    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("Disruptions" if mode == "event" else "Disruption",
              k.get("disruptions", 0) if mode == "event" else 1)
    c2.metric("Sites affected", k.get("sites", 0))
    c3.metric("Corridors affected", k.get("corridors", 0))
    c4.metric("Border crossings at risk", ft.get("crossings", 0))
    c5.metric("Flow at risk (GWh/d)", gwh(ft.get("totalFlowKwhD")))
    st.divider()

    tab_map, tab_graph, tab_sites, tab_corr, tab_flow, tab_countries = st.tabs(
        ["🗺️ Map", "Impact graph", "Sites", "Corridors", "Flow at risk", "Countries"]
    )

    with tab_map:
        deck, index = build_map(mode, item_id)
        if deck is not None:
            st.markdown(
                "**Shaded countries:** "
                "<span style='color:#4682dc'>■ supplier/origin</span> · "
                "<span style='color:#c83732'>■ recipient/destination</span> · "
                "<span style='color:#e6a03c'>■ affected/transit</span> &nbsp;|&nbsp; "
                "**Thin lines** = real EU gas pipeline network (SciGRID_gas) &nbsp;|&nbsp; "
                "**Blue lines** = supply corridors &nbsp;|&nbsp; "
                "**Red dots** = impacted points (sized by flow at risk) &nbsp;|&nbsp; "
                "**Grey dots** = other corridor points.",
                unsafe_allow_html=True,
            )
            n_aff = sum(1 for v in index.values() if v["affected"])
            st.caption(f"{n_aff} impacted site(s) located. **Click a point** to see its "
                       "operators and details, or pick one below.")
            ev = st.pydeck_chart(deck, use_container_width=True,
                                 selection_mode="single-object", on_select="rerun")
            clicked = None
            try:
                objs = (ev.selection or {}).get("objects", {})
                for lid in ("affected-points", "corridor-points"):
                    if objs.get(lid):
                        clicked = objs[lid][0].get("pointKey")
                        break
            except Exception:
                clicked = None
            keys = list(index.keys())
            if keys:
                chosen = st.selectbox(
                    "Inspect a point", keys,
                    format_func=lambda key: index[key]["label"] + (" ⚠️" if index[key]["affected"] else ""),
                    key=f"pointsel_{mode}_{item_id}",
                )
                st.divider()
                render_point_detail(clicked or chosen)
        else:
            st.info("Nothing could be placed on the map for this selection.")

    with tab_graph:
        sg = run(Q.subgraph(mode), {"id": item_id})
        if sg and any((r.get("sites") or r.get("corridors")) for r in sg):
            st.graphviz_chart(impact_graph_dot(mode, h.get("title") or choice["title"], sg),
                              use_container_width=True)
        else:
            st.info("No affected sites or corridors are recorded for this selection.")

    with tab_sites:
        rows = run(Q.sites(mode), {"id": item_id})
        if rows:
            st.dataframe(df(rows), use_container_width=True, hide_index=True)
        else:
            st.info("No affected infrastructure points.")

    with tab_corr:
        rows = run(Q.corridors(mode), {"id": item_id})
        if rows:
            data = df(rows)
            if "FlowKwhD" in data:
                data["Flow (GWh/d)"] = data["FlowKwhD"].map(gwh)
                data = data.drop(columns=["FlowKwhD"])
            st.dataframe(data, use_container_width=True, hide_index=True)
        else:
            st.info("No affected supply corridors.")

    with tab_flow:
        rows = run(Q.flow_at_risk(mode), {"id": item_id})
        if rows:
            data = df(rows)
            data["Flow (GWh/d)"] = data["FlowKwhD"].map(gwh)
            data["Crossing"] = (data["From"].astype(str) + " → " + data["To"].astype(str)
                                + " @ " + data["Point"].astype(str))
            st.bar_chart(data.set_index("Crossing")["Flow (GWh/d)"].sort_values(ascending=False),
                         horizontal=True)
            st.dataframe(data[["Point", "From", "To", "Flow (GWh/d)"]],
                         use_container_width=True, hide_index=True)
        else:
            st.info("No active border flows cross the affected points.")

    with tab_countries:
        rows = run(Q.countries(mode), {"id": item_id})
        if rows:
            st.dataframe(df(rows), use_container_width=True, hide_index=True)
        else:
            st.info("No countries recorded for this selection.")

    st.caption("Flow at risk sums average daily border flow at affected points, deduped on "
               "borderFlowId. Corridor figures are DERIVED — check quality flags before use.")


def render_supply() -> None:
    st.title("Supply & Resilience")
    tab_exp, tab_imp, tab_conc, tab_choke = st.tabs(
        ["What-if: lose an exporter", "Country import mix",
         "Concentration & vulnerability", "Critical choke-points"]
    )

    with tab_exp:
        exporters = run(Q.EXPORTERS_LIST)
        if not exporters:
            st.info("No exporting origins found.")
        else:
            opt = st.selectbox("Simulate losing this exporting country", exporters,
                               format_func=lambda o: o["name"], key="exp_sel")
            rows = run(Q.EXPORTER_IMPACT, {"code": opt["code"]})
            total = round(sum((r.get("gwhd") or 0) for r in rows), 1)
            dests = sorted({r.get("destCode") for r in rows if r.get("destCode")})
            m = st.columns(3)
            m[0].metric("Dependent corridors", len(rows))
            m[1].metric("Destination countries", len(dests))
            m[2].metric("Flow at stake (GWh/d)", total)
            st.caption(f"If **{opt['name']}** stopped supplying, these corridors and destinations "
                       "would be at stake (observed flow — a proxy, not a demand model).")
            deck = build_supply_map(opt["code"], rows)
            if deck:
                st.pydeck_chart(deck, use_container_width=True)
            if rows:
                data = df([{"Corridor": r["corridor"],
                            "Destination": r.get("dest") or r.get("destCode"),
                            "Type": r.get("type"), "GWh/d": r.get("gwhd")} for r in rows])
                st.dataframe(data, use_container_width=True, hide_index=True)

    with tab_imp:
        importers = run(Q.IMPORTERS_LIST)
        if not importers:
            st.info("No importing countries found.")
        else:
            opt = st.selectbox("Destination country", importers,
                               format_func=lambda o: o["name"], key="imp_sel")
            mix = run(Q.COUNTRY_IMPORT_MIX, {"code": opt["code"]})
            if mix:
                mdf = df(mix)
                st.metric("Total imports (GWh/d)", round(float(mdf["GWh/d"].sum()), 1))
                st.caption(f"Where **{opt['name']}**'s gas enters from, by source country "
                           "(active border crossings, deduped).")
                st.bar_chart(mdf.set_index("Source")["GWh/d"], horizontal=True, height=320)
                st.dataframe(mdf, use_container_width=True, hide_index=True)
            else:
                st.info("No active inbound border flows recorded for this country.")

    with tab_conc:
        st.caption("How concentrated each importing country's supply is. High top-supplier "
                   "share or HHI = more vulnerable to losing one source.")
        rows = run(Q.CONCENTRATION_ROWS)
        if rows:
            cdf = df(rows)
            recs = []
            for country, g in cdf.groupby("country"):
                g = g[g["gwhd"] > 0]
                total = float(g["gwhd"].sum())
                if total <= 0:
                    continue
                shares = g["gwhd"] / total
                top = g.sort_values("gwhd", ascending=False).iloc[0]
                top_share = float(shares.max())
                recs.append({
                    "Country": country, "Imports GWh/d": round(total, 1),
                    "# Sources": int(len(g)), "Top supplier": top["source"],
                    "Top share %": int(round(top_share * 100)),
                    "HHI": int(round(float((shares ** 2).sum()) * 10000)),
                    "Risk": ("⚠️ High" if top_share >= 0.6
                             else "Moderate" if top_share >= 0.4 else "Diversified"),
                })
            cc = pd.DataFrame(recs).sort_values("Top share %", ascending=False)
            st.dataframe(cc, use_container_width=True, hide_index=True)
            st.markdown("**Single-supplier dependence (top-supplier share %)**")
            st.bar_chart(cc.set_index("Country")["Top share %"], horizontal=True, height=400)
            st.caption("HHI: 10000 = a single supplier; <1500 = well diversified. "
                       "Flows only — demand, storage and domestic production are not counted.")
        else:
            st.info("No active border flows to analyse.")

    with tab_choke:
        st.caption("Points carrying the most gas and serving the most country-pairs — the "
                   "assets whose loss would hurt most. 'Disruptions logged' shows past fragility.")
        rows = run(Q.CHOKE_POINTS)
        if rows:
            data = df(rows)
            st.bar_chart(data.set_index("Point")["Flow GWh/d"], horizontal=True, height=450)
            st.dataframe(data, use_container_width=True, hide_index=True)
        else:
            st.info("No border-flow points to rank.")


def render_watchlist() -> None:
    st.title("⚠️ Watchlist — early warning & live risk")
    st.caption("Screening signals from observed flows and ongoing disruptions, to flag what an "
               "analyst should check first. Not a security-of-supply forecast — demand, storage "
               "and domestic production are not in the data.")

    anom = run(Q.FLOW_ANOMALY)
    riskpts = run(Q.RISK_POINTS)

    st.subheader("🗺️ Risk map")
    st.markdown(
        "<span style='color:#e14b43'>● flow drop</span> (size = severity of the drop) &nbsp;|&nbsp; "
        "<span style='color:#e6a03c'>● ongoing disruption</span> (size = how many) &nbsp;|&nbsp; "
        "thin lines = real EU gas pipeline network.",
        unsafe_allow_html=True,
    )
    deck, n_a, n_d = build_risk_map(anom, riskpts)
    st.pydeck_chart(deck, use_container_width=True)
    st.caption(f"{n_a} flow-drop point(s) and {n_d} ongoing-disruption point(s) mapped "
               "(points still being geocoded may not appear yet). Hover any marker for detail.")

    st.divider()
    st.subheader("Abnormal flow drops")
    st.caption("Interconnection / cross-border points whose last-7-day average physical flow fell "
               "most versus the earlier window — a possible emerging disruption.")
    if anom:
        adf = df(anom).drop(columns=["pointKey"], errors="ignore")
        st.dataframe(adf, use_container_width=True, hide_index=True)
        st.caption("Most-negative **Change %** = biggest drop. A point that lost most of its flow "
                   "is worth checking against the ongoing disruptions below.")
    else:
        st.info("No significant flow drops detected in the current window.")

    st.divider()
    st.subheader("Ongoing disruptions — live risk board")
    rb = run(Q.RISK_BOARD)
    if rb:
        st.caption(f"{len(rb)} ongoing disruption(s), most recent first. 'Reason' is the operator's "
                   "own text from the market message.")
        st.dataframe(df(rb), use_container_width=True, hide_index=True)
    else:
        st.info("No ongoing disruptions.")


# --- sidebar + dispatch -----------------------------------------------------

st.sidebar.title("🛰️ GeoResilience")
st.sidebar.caption("Knowledge-graph dashboard")

try:
    get_client()
    st.sidebar.success("Connected to Neo4j Aura")
except Neo4jError as exc:
    st.sidebar.error("Not connected")
    st.title("GeoResilience Dashboard")
    st.warning("Cannot reach Neo4j. Set the connection variables, then reload.\n\n"
               f"**Details:** {exc}")
    st.code("NEO4J_URI=neo4j+s://<your-db>.databases.neo4j.io\nNEO4J_USER=neo4j\n"
            "NEO4J_PASSWORD=<password>\nNEO4J_DATABASE=neo4j", language="bash")
    st.stop()

view = st.sidebar.radio(
    "View",
    ["Overview", "Impact Explorer", "Supply & Resilience", "⚠️ Watchlist"],
)
st.sidebar.divider()

if view == "Overview":
    render_overview()
elif view == "Impact Explorer":
    render_impact_explorer()
elif view == "Supply & Resilience":
    render_supply()
else:
    render_watchlist()
