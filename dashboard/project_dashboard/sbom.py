"""The dependency inventory as a CycloneDX 1.6 document.

It describes the repository: what is declared, and what the locks fix. The SBOM of a
released image is another document, made from the image by the release workflow
(docs/security/image-publishing.md), and is the one to use for an installed app.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any
from urllib.parse import quote

from . import __name__ as tool
from .model import Dependency, Snapshot

TYPES = {"Container": "container", "Service": "", "Home Assistant": "platform"}


def _purl(item: Dependency) -> str:
    version = f"@{quote(item.resolved.split('@')[0], safe='')}" if item.resolved else ""
    if item.ecosystem == "PyPI":
        return f"pkg:pypi/{item.name}{version}"
    if item.ecosystem == "GitHub Actions":
        parts = item.name.split("/")
        path = f"#{'/'.join(parts[2:])}" if len(parts) > 2 else ""
        return f"pkg:github/{'/'.join(parts[:2]).lower()}{version}{path}"
    if item.ecosystem == "Container":
        host, _, name = item.name.rpartition("/")
        where = f"&repository_url={quote(host, safe='')}" if host else ""
        return f"pkg:docker/{name}?tag={quote(item.declared, safe='')}{where}"
    return ""


def _component(item: Dependency) -> dict[str, Any]:
    properties = {
        "cookie-jar:ecosystem": item.ecosystem,
        "cookie-jar:category": item.category,
        "cookie-jar:declared": item.declared,
        "cookie-jar:pinned": item.pinned,
        "cookie-jar:shipped": "yes" if item.shipped else "no",
        "cookie-jar:scan": item.scan,
        "cookie-jar:source": item.origin.url,
    }
    component: dict[str, Any] = {
        "type": TYPES.get(item.ecosystem, "library"),
        "bom-ref": item.id,
        "name": item.name,
        "scope": "required" if item.shipped else "excluded",
        "properties": [{"name": k, "value": v} for k, v in properties.items()],
    }
    if item.resolved:
        component["version"] = item.resolved
    if item.licence and item.licence != "unknown":
        component["licenses"] = [{"license": {"name": item.licence}}]
    if purl := _purl(item):
        component["purl"] = purl
    return component


def build(snapshot: Snapshot) -> dict[str, Any]:
    items = [d for d in snapshot.dependencies if d.ecosystem != "Service"]
    root = f"repository:{snapshot.project['repository']}"
    children: dict[str, list[str]] = {root: []}
    for item in items:
        children.setdefault(item.id, [])
        path = item.id.split("@", 1)[1]
        found = [f"pypi:{p}@{path}" for p in item.parents]
        parents = [p for p in found if any(d.id == p for d in items)]
        for parent in parents or [root]:
            children.setdefault(parent, []).append(item.id)
    components = [_component(d) for d in items]
    seed = hashlib.sha256(json.dumps(components, sort_keys=True).encode()).hexdigest()
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        # The same inventory gives the same number, so two exports can be compared.
        "serialNumber": f"urn:uuid:{uuid.UUID(seed[:32])}",
        "version": 1,
        "metadata": {
            "timestamp": snapshot.generated_at,
            "tools": {"components": [{"type": "application", "name": tool}]},
            "component": {
                "type": "application",
                "bom-ref": root,
                "name": snapshot.project["name"],
                "version": snapshot.project.get("version") or snapshot.collector_commit[:12],
            },
        },
        "components": components,
        "services": [
            {"bom-ref": d.id, "name": d.name, "description": d.usage}
            for d in snapshot.dependencies
            if d.ecosystem == "Service"
        ],
        "dependencies": [
            {"ref": ref, "dependsOn": sorted(set(below))} for ref, below in children.items()
        ],
        "vulnerabilities": [
            {
                "id": v.id,
                "source": {"name": "OSV", "url": v.url},
                "description": v.summary,
                "affects": [{"ref": d.id}],
            }
            for d in items
            for v in d.vulnerabilities
        ],
    }
