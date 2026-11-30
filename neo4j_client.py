"""Minimal Neo4j client over the HTTPS Query API (not Bolt).

The rest of the repo (etl/load/neo4j_loader.py) talks to Aura through the
Query API because the corporate network only reaches the internet over HTTPS on
443, which Bolt cannot use. The Streamlit app follows the same approach so it
works on the same network, with no extra driver dependency.
"""
from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from dotenv import load_dotenv

# Trust the OS certificate store so a corporate TLS-intercepting proxy (which
# presents its own root CA) does not fail verification. Same fix as etl/main.py.
# Must run before any HTTPS client is created.
try:
    import truststore

    truststore.inject_into_ssl()
except ImportError:
    pass

load_dotenv()

REQUEST_TIMEOUT_SECONDS = 60


class Neo4jError(RuntimeError):
    """A Query API request failed; the message carries the Neo4j error code(s)."""


def _query_api_url(uri: str, database: str) -> str:
    """Query API endpoint for NEO4J_URI. TLS schemes (neo4j+s, e.g. Aura) map to
    HTTPS on 443; plain bolt/neo4j to HTTP on 7474; http(s) URLs are kept."""
    parts = urlsplit(uri)
    if parts.scheme in ("http", "https"):
        base = f"{parts.scheme}://{parts.netloc}"
    elif parts.scheme.endswith(("+s", "+ssc")):
        base = f"https://{parts.hostname}"
    else:
        base = f"http://{parts.hostname}:7474"
    return f"{base}/db/{database}/query/v2"


class Neo4jClient:
    def __init__(
        self,
        uri: str | None = None,
        user: str | None = None,
        password: str | None = None,
        database: str | None = None,
    ) -> None:
        # Accept both NEO4J_USER and Aura's own NEO4J_USERNAME spelling.
        self.uri = uri or os.getenv("NEO4J_URI")
        self.user = user or os.getenv("NEO4J_USER") or os.getenv("NEO4J_USERNAME") or "neo4j"
        self.password = password or os.getenv("NEO4J_PASSWORD")
        self.database = database or os.getenv("NEO4J_DATABASE", "neo4j")
        if not self.uri or not self.password:
            raise Neo4jError(
                "Set NEO4J_URI and NEO4J_PASSWORD (and NEO4J_USER / NEO4J_DATABASE "
                "if not the defaults) in your environment or a .env file."
            )
        self.url = _query_api_url(self.uri, self.database)
        token = base64.b64encode(f"{self.user}:{self.password}".encode()).decode()
        self.headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": f"Basic {token}",
        }

    def run(self, statement: str, parameters: dict | None = None) -> list[dict[str, Any]]:
        """Run one Cypher statement and return its rows as a list of dicts."""
        body: dict[str, Any] = {"statement": statement}
        if parameters:
            body["parameters"] = parameters
        data = json.dumps(body, allow_nan=False).encode()
        request = urllib.request.Request(
            self.url, data=data, headers=self.headers, method="POST"
        )
        try:
            with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                payload = json.load(response)
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            exc.close()
            try:
                payload = json.loads(raw)
            except ValueError:
                raise Neo4jError(f"HTTP {exc.code}") from exc
        except OSError as exc:
            raise Neo4jError(repr(exc)) from exc

        errors = payload.get("errors") or []
        if errors:
            detail = "; ".join(
                f"{e.get('code')}: {e.get('message')}" for e in errors
            )
            raise Neo4jError(detail)

        block = payload.get("data") or {}
        fields = block.get("fields") or []
        values = block.get("values") or []
        return [dict(zip(fields, row)) for row in values]

    def verify(self) -> None:
        self.run("RETURN 1")
