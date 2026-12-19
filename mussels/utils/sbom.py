"""Write a package-level SPDX 2.3 inventory of a successful Mussels build."""

from datetime import datetime, timezone
from importlib.metadata import version
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit
from uuid import uuid4


def _source_location(source: dict) -> str:
    location = source.get("uri") or source.get("git") or ""
    try:
        url = urlsplit(location)
    except ValueError:
        return "NOASSERTION"
    if (
        url.scheme in ("https", "http", "ftp")
        and url.hostname
        and url.username is None
        and not url.query
        and not url.fragment
        and not any(char.isspace() for char in location)
    ):
        return location
    return "NOASSERTION"


def write_sbom(destination: Path, root, graph: dict, sources: dict, target: str) -> None:
    """Atomically save the resolved recipes and their direct dependencies."""
    packages = []
    ids = {item: f"SPDXRef-Recipe-{i}" for i, item in enumerate(sorted(graph), 1)}
    for item, spdx_id in ids.items():
        source = sources[item]
        location = _source_location(source)
        package = {
            "SPDXID": spdx_id,
            "name": item.name,
            "versionInfo": item.version,
            "downloadLocation": location,
            "filesAnalyzed": False,
            "licenseConcluded": "NOASSERTION",
            "licenseDeclared": "NOASSERTION",
            "copyrightText": "NOASSERTION",
            "comment": f"Mussels cookbook: {item.cookbook}",
        }
        ref = source.get("tag") or source.get("branch")
        if location != "NOASSERTION" and source.get("git") and ref:
            package["sourceInfo"] = f"Configured Git ref: {ref}"
        packages.append(package)

    document = {
        "spdxVersion": "SPDX-2.3",
        "dataLicense": "CC0-1.0",
        "SPDXID": "SPDXRef-DOCUMENT",
        "name": f"{root.name}-{root.version} ({target})",
        "documentNamespace": f"https://github.com/Cisco-Talos/Mussels/spdx/{uuid4()}",
        "creationInfo": {
            "created": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "creators": [f"Tool: Mussels-{version('mussels')}"],
        },
        "documentDescribes": [ids[root]],
        "packages": packages,
        "relationships": [
            {
                "spdxElementId": ids[item],
                "relationshipType": "DEPENDS_ON",
                "relatedSpdxElement": ids[dependency],
            }
            for item in ids
            for dependency in sorted(graph[item])
        ],
    }

    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n",
            dir=destination.parent, prefix=".mussels-sbom-", delete=False
        ) as output:
            temporary_path = Path(output.name)
            json.dump(document, output, indent=2)
            output.write("\n")
        os.replace(temporary_path, destination)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()
