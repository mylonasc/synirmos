"""Explicit acquisition script for the Plant Ontology benchmark corpus (Epic #218, L0 #219).

Downloads pinned Plant Ontology artifacts (Planteome/plant-ontology), CC BY-SA
Wikipedia plant anatomy articles, and open-access PubMed Central (PMC) papers
into a git-ignored local cache with SHA-256 integrity verification.

Never performs hidden crawling: every URL is declared explicitly below and
fetches run only when invoked by the caller.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import httpx

DEFAULT_CACHE_DIR = Path(__file__).resolve().parent / ".cache"
MANIFEST_FILENAME = "manifest.json"
USER_AGENT = "synirmos-plant-ontology-benchmark/0.1 (+https://github.com/mylonasc/synirmos)"

FetchGroup = Literal["ontology", "wikipedia", "pmc", "all"]


@dataclass(frozen=True)
class RemoteArtifact:
    artifact_id: str
    group: Literal["ontology", "wikipedia", "pmc"]
    url: str
    relative_path: str
    license: str
    description: str


ONTOLOGY_ARTIFACTS: tuple[RemoteArtifact, ...] = (
    RemoteArtifact(
        artifact_id="po.obo",
        group="ontology",
        url="http://purl.obolibrary.org/obo/po.obo",
        relative_path="ontology/po.obo",
        license="CC BY 4.0",
        description="Planteome Plant Ontology official OBO 1.4 release (~2,027 classes)",
    ),
    RemoteArtifact(
        artifact_id="po.owl",
        group="ontology",
        url="http://purl.obolibrary.org/obo/po.owl",
        relative_path="ontology/po.owl",
        license="CC BY 4.0",
        description="Planteome Plant Ontology official OWL/RDF-XML release",
    ),
)

WIKIPEDIA_TITLES: tuple[str, ...] = (
    "Plant_anatomy",
    "Plant_morphology",
    "Meristem",
    "Vascular_tissue",
    "Flower",
    "Leaf",
    "Root",
    "Arabidopsis_thaliana",
)

WIKIPEDIA_ARTIFACTS: tuple[RemoteArtifact, ...] = tuple(
    RemoteArtifact(
        artifact_id=f"wiki:{title}",
        group="wikipedia",
        url=(
            "https://en.wikipedia.org/w/api.php"
            f"?action=query&prop=extracts|links&explaintext=1&pllimit=max&format=json&titles={title}"
        ),
        relative_path=f"wikipedia/{title}.md",
        license="CC BY-SA 4.0",
        description=f"English Wikipedia article: {title.replace('_', ' ')}",
    )
    for title in WIKIPEDIA_TITLES
)

PMC_IDS: tuple[tuple[str, str], ...] = (
    (
        "PMC3583023",
        "Cooper et al. (2013) The Plant Ontology as a Tool for Comparative Plant Anatomy",
    ),
    (
        "PMC11062442",
        "Reflections on the ABC model of flower development (2024)",
    ),
    (
        "PMC7216077",
        "Regulation of Shoot Apical Meristem and Axillary Meristem Development in Plants",
    ),
    (
        "PMC11878784",
        "Modeling Arabidopsis root growth and development",
    ),
)

PMC_ARTIFACTS: tuple[RemoteArtifact, ...] = tuple(
    RemoteArtifact(
        artifact_id=pmcid,
        group="pmc",
        url=f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pmcid}/fullTextXML",
        relative_path=f"pmc/{pmcid}.md",
        license="PMC Open Access",
        description=desc,
    )
    for pmcid, desc in PMC_IDS
)

ALL_ARTIFACTS: tuple[RemoteArtifact, ...] = (
    *ONTOLOGY_ARTIFACTS,
    *WIKIPEDIA_ARTIFACTS,
    *PMC_ARTIFACTS,
)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def parse_wikipedia_api_json(raw: bytes, *, title: str) -> tuple[str, list[str]]:
    """Extract clean plain-text Markdown and outgoing internal wikilinks from MediaWiki JSON."""
    payload = json.loads(raw.decode("utf-8"))
    pages = payload.get("query", {}).get("pages", {})
    if not pages:
        raise ValueError(f"Wikipedia API response for {title!r} contained no pages")
    page = next(iter(pages.values()))
    if "missing" in page:
        raise ValueError(f"Wikipedia article {title!r} not found")
    display_title = str(page.get("title") or title.replace("_", " "))
    extract = str(page.get("extract") or "").strip()
    links = sorted(
        {
            str(link["title"]).strip()
            for link in page.get("links", ())
            if isinstance(link, Mapping)
            and isinstance(link.get("title"), str)
            and link["title"].strip()
        }
    )
    lines = [f"# {display_title}", ""]
    if extract:
        lines.append(extract)
    if links:
        lines.extend(["", "## Linked Topics", *(f"- [[{link}]]" for link in links[:100])])
    return "\n".join(lines).strip() + "\n", links


def _flatten_xml_text(element: ET.Element) -> str:
    return " ".join(" ".join(element.itertext()).split())


def parse_pmc_jats_xml(raw: bytes, *, pmcid: str) -> str:
    """Convert EuropePMC/NCBI JATS full-text XML into deterministic section-headed Markdown."""
    root = ET.fromstring(raw)
    title_el = root.find(".//article-meta/title-group/article-title")
    title = _flatten_xml_text(title_el) if title_el is not None else pmcid
    parts = [f"# {title}", f"PMCID: {pmcid}", ""]

    abstract_el = root.find(".//article-meta/abstract")
    if abstract_el is not None:
        abstract_text = _flatten_xml_text(abstract_el)
        if abstract_text:
            parts.extend(["## Abstract", "", abstract_text, ""])

    body = root.find(".//body")
    if body is not None:
        for sec in body.findall(".//sec"):
            sec_title_el = sec.find("title")
            sec_title = _flatten_xml_text(sec_title_el) if sec_title_el is not None else ""
            paragraphs = [text for p in sec.findall("p") if (text := _flatten_xml_text(p))]
            if not paragraphs:
                continue
            if sec_title:
                parts.extend([f"## {sec_title}", ""])
            parts.extend(paragraphs)
            parts.append("")
        if len(parts) <= 4:
            for p in body.findall(".//p"):
                text = _flatten_xml_text(p)
                if text:
                    parts.extend([text, ""])

    return "\n".join(parts).strip() + "\n"


def select_artifacts(group: FetchGroup = "all") -> tuple[RemoteArtifact, ...]:
    if group == "all":
        return ALL_ARTIFACTS
    if group == "ontology":
        return ONTOLOGY_ARTIFACTS
    if group == "wikipedia":
        return WIKIPEDIA_ARTIFACTS
    if group == "pmc":
        return PMC_ARTIFACTS
    raise ValueError(f"Unsupported fetch group: {group!r}")


def _write_manifest(cache_dir: Path, entries: Mapping[str, dict[str, Any]]) -> Path:
    manifest_path = cache_dir / MANIFEST_FILENAME
    payload = {
        "schema_version": 1,
        "updated_at": datetime.now(UTC).isoformat(),
        "artifacts": dict(sorted(entries.items())),
    }
    manifest_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return manifest_path


def load_manifest(cache_dir: Path) -> dict[str, dict[str, Any]]:
    manifest_path = cache_dir / MANIFEST_FILENAME
    if not manifest_path.is_file():
        return {}
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    artifacts = payload.get("artifacts", {})
    return dict(artifacts) if isinstance(artifacts, Mapping) else {}


def fetch_corpus(
    *,
    cache_dir: Path = DEFAULT_CACHE_DIR,
    group: FetchGroup = "all",
    force: bool = False,
    timeout: float = 60.0,
    client: httpx.Client | None = None,
) -> dict[str, dict[str, Any]]:
    """Download the requested artifact group into ``cache_dir`` and update ``manifest.json``."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    manifest = load_manifest(cache_dir)
    selected = select_artifacts(group)
    owns_client = client is None
    http = (
        httpx.Client(
            follow_redirects=True,
            timeout=timeout,
            headers={"User-Agent": USER_AGENT},
        )
        if owns_client
        else client
    )
    assert http is not None
    try:
        for artifact in selected:
            target = cache_dir / artifact.relative_path
            existing = manifest.get(artifact.artifact_id)
            if (
                not force
                and target.is_file()
                and existing is not None
                and sha256_bytes(target.read_bytes()) == existing.get("sha256")
            ):
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            response = http.get(artifact.url)
            response.raise_for_status()
            raw = response.content
            extra: dict[str, Any] = {}
            if artifact.group == "ontology":
                out_bytes = raw
            elif artifact.group == "wikipedia":
                title = artifact.artifact_id.removeprefix("wiki:")
                md_text, links = parse_wikipedia_api_json(raw, title=title)
                out_bytes = md_text.encode("utf-8")
                extra["wikilink_count"] = len(links)
            else:
                md_text = parse_pmc_jats_xml(raw, pmcid=artifact.artifact_id)
                out_bytes = md_text.encode("utf-8")
                raw_xml_path = target.with_suffix(".xml")
                raw_xml_path.write_bytes(raw)
                extra["raw_xml_sha256"] = sha256_bytes(raw)
            target.write_bytes(out_bytes)
            manifest[artifact.artifact_id] = {
                "artifact_id": artifact.artifact_id,
                "group": artifact.group,
                "url": artifact.url,
                "relative_path": artifact.relative_path,
                "license": artifact.license,
                "description": artifact.description,
                "bytes": len(out_bytes),
                "sha256": sha256_bytes(out_bytes),
                "fetched_at": datetime.now(UTC).isoformat(),
                **extra,
            }
            _write_manifest(cache_dir, manifest)
    finally:
        if owns_client:
            http.close()
    _write_manifest(cache_dir, manifest)
    return manifest


def verify_cache(cache_dir: Path = DEFAULT_CACHE_DIR) -> tuple[bool, list[str]]:
    """Verify every recorded file in ``manifest.json`` against its SHA-256 digest."""
    manifest = load_manifest(cache_dir)
    if not manifest:
        return False, ["manifest.json is missing or empty"]
    errors: list[str] = []
    for artifact_id, entry in sorted(manifest.items()):
        rel = entry.get("relative_path")
        expected = entry.get("sha256")
        if not isinstance(rel, str) or not isinstance(expected, str):
            errors.append(f"{artifact_id}: malformed manifest entry")
            continue
        target = cache_dir / rel
        if not target.is_file():
            errors.append(f"{artifact_id}: missing file {rel}")
            continue
        actual = sha256_bytes(target.read_bytes())
        if actual != expected:
            errors.append(
                f"{artifact_id}: sha256 mismatch (expected {expected[:12]}, got {actual[:12]})"
            )
    return not errors, errors


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Explicitly fetch Plant Ontology and plant biology corpus into local cache."
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=DEFAULT_CACHE_DIR,
        help="Target cache directory (default: examples/plant_ontology/.cache)",
    )
    parser.add_argument(
        "--only",
        choices=("all", "ontology", "wikipedia", "pmc"),
        default="all",
        help="Subset of artifacts to download",
    )
    parser.add_argument(
        "--force", action="store_true", help="Re-download even if cached SHA matches"
    )
    parser.add_argument(
        "--verify", action="store_true", help="Verify cached manifest without network"
    )
    args = parser.parse_args(argv)

    if args.verify:
        ok, errors = verify_cache(args.cache_dir)
        if ok:
            manifest = load_manifest(args.cache_dir)
            print(f"Verified {len(manifest)} cached artifact(s) in {args.cache_dir}")
            return 0
        for err in errors:
            print(f"ERROR: {err}")
        return 1

    manifest = fetch_corpus(cache_dir=args.cache_dir, group=args.only, force=args.force)
    print(f"Cached {len(manifest)} artifact(s) in {args.cache_dir}:")
    for aid, entry in sorted(manifest.items()):
        print(f"  - {aid}: {entry['bytes']:,} bytes (sha256:{entry['sha256'][:12]})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
