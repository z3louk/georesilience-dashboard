# GeoResilience — Impact Explorer (Streamlit)

Pick a **geopolitical event** or a **disruption** and see its impact across the
gas supply graph: the disruptions it drives, the infrastructure points and
supply corridors affected, the countries concerned, and the border-flow volume
at risk. No coordinates or map data needed — it reads the graph you already have.

## How it connects

Like `etl/`, the app talks to Aura over the **HTTPS Query API** (port 443), not
Bolt, so it works behind the corporate proxy and needs no `neo4j` driver.

## Setup

```bash
# from the repo root, in your Python environment
pip install -r dashboard/requirements.txt
```

Set the connection variables (copy `dashboard/.env.example` to a `.env`, or
export them in your shell):

```
NEO4J_URI=neo4j+s://<your-db>.databases.neo4j.io
NEO4J_USER=neo4j
NEO4J_PASSWORD=<password>
NEO4J_DATABASE=neo4j
```

## Run

```bash
streamlit run dashboard/app.py
```

It opens at http://localhost:8501. Use the sidebar to switch between
*Geopolitical event* and *Disruption* and to choose one; the KPIs, impact graph
and tables update for the selection.

## What each panel shows

- **KPIs** — disruptions, sites affected, corridors affected, border crossings
  at risk, and total flow at risk (GWh/d).
- **Impact graph** — event → disruptions → affected sites / corridors.
- **Sites / Corridors / Countries** — the affected entities as tables.
- **Flow at risk** — average daily border flow at the affected points, deduped
  on `borderFlowId` so gas is counted once per crossing.

## Files

- `app.py` — the Streamlit UI.
- `queries.py` — the Cypher (event and disruption share the impact queries).
- `neo4j_client.py` — minimal Query API client.
