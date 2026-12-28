"""Simplified local workflow powered directly by ordinary ``synirmos`` APIs.

Unlike the governed Studio tab, this workflow uses :class:`synirmos.KnowledgeBase`,
:class:`synirmos.Ontology`, :class:`synirmos.Pipeline`, and
:class:`synirmos.RetrievalContext` directly — with zero ontology release
ceremony, staging journals, write policies, review approvals, or job queues.
All locally ingested facts stay ``proposed`` in an isolated ``simple_kb/`` store.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from collections.abc import Mapping
from dataclasses import asdict, replace
from datetime import UTC, datetime
from functools import lru_cache
from importlib.util import find_spec
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Any
from uuid import uuid4

from synirmos import HybridOntologySelector, KnowledgeBase, Ontology, Pipeline
from synirmos.core.contracts import SourceKey
from synirmos.core.documents import TextDocument
from synirmos.core.graph import ApprovalStatus, Visibility, WriteLimits
from synirmos.core.models import LLMSettings
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.embeddings.hash import HashEmbeddings
from synirmos.embeddings.hybrid import SearchMode, VectorSearchPolicy
from synirmos.enrichment import Enricher
from synirmos.extraction.profiles import allowlist_for_schema
from synirmos.integrations.docling import (
    DEFAULT_DOCLING_URL,
    DoclingConversionCache,
    DoclingConvertOptions,
    DoclingServeClient,
    DoclingServeConfig,
)
from synirmos.processing.agentic import JereExtractor, ProposerVocabulary
from synirmos.processing.agentic.common import AgentCache
from synirmos.processing.agentic.limits import JereLimits
from synirmos.processing.ontology.rdf import RDFReadLimits, import_ontology_document
from synirmos.resumable import (
    IngestCancelledError,
    IngestCheckpointStore,
    IngestHandle,
    IngestProgress,
)
from synirmos.sources.text_document import capture_binary, capture_text
from synirmos.storage.local_replacement import lexical_projection

from . import demo, models
from . import simple_large_ontology as large_onto
from .workspace import Missing, Workbench

SIMPLE_DIR = "simple_kb"
SIMPLE_SOURCES_DIR = "sources"
SIMPLE_META = "simple_kb_meta.json"
MAX_TEXT_CHARS = 48_000
MAX_PDF_BYTES = 50 * 1024 * 1024

_INTERNAL_LABELS = frozenset({"Evidence", "EnrichmentObservation", "LocalOntologyDefinition"})
_STRUCTURAL_LABELS = frozenset({"Document", "Section", "Chunk", "Note", "Table", "Figure"})
_STRUCTURAL_REL_TYPES = frozenset(
    {"PART_OF", "NEXT_CHUNK", "MENTIONS", "HAS_SECTION", "HAS_TABLE", "HAS_FIGURE"}
)
_ASSETS_DIR = Path(__file__).resolve().parent / "assets"


@lru_cache(maxsize=1)
def _drammar_ontology_dict() -> dict[str, Any]:
    """Load the bundled Drammar narrative ontology directly from ``assets/drammar.ttl``."""
    ttl = (_ASSETS_DIR / "drammar.ttl").read_bytes()
    manifest = json.loads((_ASSETS_DIR / "drammar.policy.json").read_text(encoding="utf-8"))
    imported = import_ontology_document(
        ttl,
        base_iri=manifest["base_iri"],
        manifest=manifest,
        limits=RDFReadLimits(max_bytes=256_000, max_triples=4096),
    )
    registry = imported.registry
    class_id_to_name = {cls.class_id: cls.name for cls in registry.classes}
    prop_id_to_name = {
        prop.property_id: prop.property_id.removeprefix("onto:").upper()
        for prop in registry.properties
        if prop.datatype is None
    }

    entities: dict[str, dict[str, Any]] = {}
    for cls in registry.classes:
        spec: dict[str, Any] = {}
        parents = [class_id_to_name[pid] for pid in cls.parent_ids if pid in class_id_to_name]
        if parents:
            spec["parents"] = parents
        if cls.definition:
            spec["definition"] = cls.definition
        entities[cls.name] = spec

    relations: dict[str, dict[str, Any]] = {}
    for prop in registry.properties:
        if prop.datatype is not None:
            continue
        key = prop_id_to_name[prop.property_id]
        spec = {}
        domains = [class_id_to_name[d] for d in prop.domains if d in class_id_to_name]
        ranges = [class_id_to_name[r] for r in prop.ranges if r in class_id_to_name]
        if len(domains) == 1:
            spec["domain"] = domains[0]
        elif len(domains) > 1:
            spec["domain"] = domains
        if len(ranges) == 1:
            spec["range"] = ranges[0]
        elif len(ranges) > 1:
            spec["range"] = ranges
        if prop.entailment:
            inv = prop.entailment.inverse_of
            if inv and inv in prop_id_to_name:
                spec["inverse_of"] = prop_id_to_name[inv]
            if prop.entailment.symmetric:
                spec["symmetric"] = True
            if prop.entailment.transitive:
                spec["transitive"] = True
        if prop.definition:
            spec["definition"] = prop.definition
        relations[key] = spec

    return {"entities": entities, "relations": relations}


_BIOMEDICAL_ONTOLOGY: dict[str, Any] = {
    "entities": {
        "BiologicalEntity": {
            "definition": "Top-level biological concept in translational drug discovery.",
        },
        "MolecularTarget": {
            "parents": ["BiologicalEntity"],
            "definition": "Gene or protein target modulated by a therapeutic compound.",
        },
        "Gene": {
            "parents": ["MolecularTarget"],
            "definition": "Human or model-organism gene symbol (e.g. EGFR, KRAS, TP53).",
        },
        "Protein": {
            "parents": ["MolecularTarget"],
            "definition": "Protein, kinase, receptor, or enzyme encoded by a gene.",
        },
        "Pathway": {
            "parents": ["BiologicalEntity"],
            "definition": "Signaling or metabolic pathway (e.g. MAPK/ERK, PI3K/AKT).",
        },
        "CellType": {
            "parents": ["BiologicalEntity"],
            "definition": "Cell lineage, tissue cell type, or cancer cell line.",
        },
        "Disease": {
            "parents": ["BiologicalEntity"],
            "definition": "Clinical disease, indication, or oncology subtype.",
        },
        "Phenotype": {
            "parents": ["BiologicalEntity"],
            "definition": "Observable physiological, cellular, or clinical phenotype.",
        },
        "ChemicalEntity": {
            "definition": "Chemical compound, drug candidate, or therapeutic modality.",
        },
        "SmallMolecule": {
            "parents": ["ChemicalEntity"],
            "definition": "Low-molecular-weight chemical compound or kinase inhibitor.",
        },
        "Biologic": {
            "parents": ["ChemicalEntity"],
            "definition": "Antibody, peptide, ADC, or nucleic-acid therapeutic.",
        },
        "Drug": {
            "parents": ["ChemicalEntity"],
            "definition": "Approved or investigational drug product.",
        },
        "EvidenceEntity": {
            "definition": "Experimental or clinical evidence artifact supporting biomedical claims.",
        },
        "Assay": {
            "parents": ["EvidenceEntity"],
            "definition": "Biochemical, cellular, or in-vivo experimental assay (IC50, Kd, EC50).",
        },
        "ClinicalTrial": {
            "parents": ["EvidenceEntity"],
            "definition": "Interventional or observational clinical study (Phase I–III).",
        },
        "Biomarker": {
            "parents": ["EvidenceEntity"],
            "definition": "Diagnostic, prognostic, or predictive response biomarker.",
        },
        "AdverseEvent": {
            "parents": ["EvidenceEntity"],
            "definition": "Safety signal, toxicity, or treatment-emergent adverse event.",
        },
        "Publication": {
            "parents": ["EvidenceEntity"],
            "definition": "Peer-reviewed article, preprint, or regulatory filing.",
        },
    },
    "relations": {
        "TARGETS": {
            "domain": "ChemicalEntity",
            "range": "MolecularTarget",
            "inverse_of": "TARGETED_BY",
            "definition": "Compound engages or modulates a molecular target.",
        },
        "TARGETED_BY": {
            "domain": "MolecularTarget",
            "range": "ChemicalEntity",
            "definition": "Inverse of TARGETS.",
        },
        "INHIBITS": {
            "domain": "ChemicalEntity",
            "range": ["MolecularTarget", "Pathway"],
            "definition": "Compound inhibits enzymatic activity or pathway signaling.",
        },
        "ACTIVATES": {
            "domain": "ChemicalEntity",
            "range": ["MolecularTarget", "Pathway"],
            "definition": "Compound acts as an agonist or activator of a target or pathway.",
        },
        "BINDS": {
            "domain": "ChemicalEntity",
            "range": "Protein",
            "definition": "Direct physical binding interaction with a protein.",
        },
        "TREATS": {
            "domain": "ChemicalEntity",
            "range": "Disease",
            "inverse_of": "TREATED_BY",
            "definition": "Therapeutic indication or clinical efficacy against a disease.",
        },
        "TREATED_BY": {
            "domain": "Disease",
            "range": "ChemicalEntity",
            "definition": "Inverse of TREATS.",
        },
        "CAUSES": {
            "domain": "ChemicalEntity",
            "range": "AdverseEvent",
            "definition": "Treatment-associated adverse event or dose-limiting toxicity.",
        },
        "CONTRAINDICATED_FOR": {
            "domain": "Drug",
            "range": "Disease",
            "definition": "Clinical contraindication in a disease or patient subpopulation.",
        },
        "ENCODES": {
            "domain": "Gene",
            "range": "Protein",
            "definition": "Gene encodes a protein product.",
        },
        "PARTICIPATES_IN": {
            "domain": "MolecularTarget",
            "range": "Pathway",
            "definition": "Gene or protein participates in a biological pathway.",
        },
        "PART_OF_PATHWAY": {
            "domain": "Pathway",
            "range": "Pathway",
            "transitive": True,
            "definition": "Sub-pathway containment (transitive).",
        },
        "UPREGULATES": {
            "domain": ["MolecularTarget", "ChemicalEntity"],
            "range": ["MolecularTarget", "Pathway"],
            "definition": "Increases expression or signaling flux.",
        },
        "DOWNREGULATES": {
            "domain": ["MolecularTarget", "ChemicalEntity"],
            "range": ["MolecularTarget", "Pathway"],
            "definition": "Decreases expression or signaling flux.",
        },
        "INTERACTS_WITH": {
            "domain": "Protein",
            "range": "Protein",
            "symmetric": True,
            "definition": "Protein-protein interaction (symmetric).",
        },
        "ASSOCIATED_WITH": {
            "domain": ["MolecularTarget", "Pathway", "Biomarker"],
            "range": ["Disease", "Phenotype"],
            "symmetric": True,
            "definition": "Genetic, mechanistic, or clinical association.",
        },
        "METABOLIZES": {
            "domain": "Protein",
            "range": "ChemicalEntity",
            "definition": "Enzyme (e.g. CYP3A4) metabolizes a compound.",
        },
        "MEASURED_IN": {
            "domain": ["ChemicalEntity", "MolecularTarget"],
            "range": "Assay",
            "definition": "Activity or affinity measured in an assay.",
        },
        "EVALUATED_IN": {
            "domain": ["ChemicalEntity", "Disease"],
            "range": "ClinicalTrial",
            "definition": "Drug or indication evaluated in a clinical trial.",
        },
        "BIOMARKER_FOR": {
            "domain": "Biomarker",
            "range": ["Disease", "ChemicalEntity"],
            "definition": "Biomarker predicts disease state or drug response.",
        },
    },
}

ONTOLOGY_PRESETS: dict[str, dict[str, Any]] = {
    "architecture": {
        "label": "Service architecture (subclass + inverse)",
        "description": "Component / Service hierarchy with REQUIRES ↔ SUPPORTS inverse reasoning.",
        "ontology": {
            "entities": {
                "Component": {},
                "Service": {"parents": ["Component"]},
            },
            "relations": {
                "REQUIRES": {
                    "domain": "Component",
                    "range": "Component",
                    "inverse_of": "SUPPORTS",
                },
                "SUPPORTS": {"domain": "Component", "range": "Component"},
            },
        },
        "suggested_queries": [
            {
                "label": "Gateway · Apollo · Component + inverse",
                "query": "Gateway",
                "filters": "project=Apollo",
                "entity_types": "Component",
                "reasoning": True,
            },
            {
                "label": "BillingService · Apollo dependencies",
                "query": "BillingService",
                "filters": "project=Apollo",
                "entity_types": "Component",
                "reasoning": True,
            },
            {
                "label": "TelemetryCollector · Hermes isolated",
                "query": "TelemetryCollector",
                "filters": "project=Hermes",
                "entity_types": "Component",
                "reasoning": True,
            },
        ],
    },
    "research": {
        "label": "Observatory & research",
        "description": (
            "People, organizations, methods, and datasets with WORKS_FOR ↔ EMPLOYS, "
            "development, validation, dataset use, and collaboration."
        ),
        "ontology": {
            "entities": {
                "Person": {},
                "Organization": {},
                "Method": {},
                "Dataset": {},
            },
            "relations": {
                "WORKS_FOR": {
                    "domain": "Person",
                    "range": "Organization",
                    "inverse_of": "EMPLOYS",
                },
                "EMPLOYS": {"domain": "Organization", "range": "Person"},
                "DEVELOPED": {"domain": "Person", "range": "Method"},
                "VALIDATED": {"domain": "Person", "range": "Method"},
                "PUBLISHED": {"domain": "Organization", "range": "Dataset"},
                "EVALUATED_ON": {"domain": "Method", "range": "Dataset"},
                "COLLABORATES_WITH": {"domain": "Person", "range": "Person"},
            },
        },
        "suggested_queries": [
            {
                "label": "Ada Vale · WORKS_FOR ↔ EMPLOYS",
                "query": "Ada Vale",
                "filters": "",
                "entity_types": "",
                "reasoning": True,
            },
            {
                "label": "Aurora method · cross-chapter links",
                "query": "Aurora method",
                "filters": "topic=aurora",
                "entity_types": "",
                "reasoning": True,
            },
            {
                "label": "Harbor Signal Archive · datasets",
                "query": "Harbor Signal Archive",
                "filters": "",
                "entity_types": "Dataset",
                "reasoning": False,
            },
        ],
    },
    "drammar": {
        "label": "Drammar narrative (22 classes · 30 relations)",
        "description": (
            "Full 4-level Drammar narrative ontology from assets/drammar.ttl: "
            "Agents, Investigators, Suspects, Plans, Goals, Actions, Conflicts, "
            "Timelines, and Places with inverse, symmetric, and transitive relations."
        ),
        "ontology": _drammar_ontology_dict(),
        "suggested_queries": [
            {
                "label": "Investigator · plans & goals",
                "query": "Holmes",
                "filters": "",
                "entity_types": "Agent",
                "reasoning": True,
            },
            {
                "label": "Timeline · PRECEDES transitive",
                "query": "TimelineUnit",
                "filters": "",
                "entity_types": "DramaPerdurant",
                "reasoning": True,
            },
        ],
    },
    "biomedical": {
        "label": "Drug discovery & biomedical (18 classes · 20 relations)",
        "description": (
            "Multi-level translational drug-discovery schema: Genes, Proteins, "
            "Pathways, Diseases, SmallMolecules, Biologics, Assays, ClinicalTrials, "
            "and Biomarkers with inverse, symmetric, and transitive axioms."
        ),
        "ontology": _BIOMEDICAL_ONTOLOGY,
        "suggested_queries": [
            {
                "label": "Targets & inhibitors · MolecularTarget",
                "query": "EGFR",
                "filters": "",
                "entity_types": "MolecularTarget",
                "reasoning": True,
            },
            {
                "label": "Drug efficacy & safety",
                "query": "Osimertinib",
                "filters": "",
                "entity_types": "ChemicalEntity",
                "reasoning": True,
            },
        ],
    },
    "empty": {
        "label": "Schema-less (structure only)",
        "description": "Ingest documents, sections, and passages without constraining domain types.",
        "ontology": {"entities": {}, "relations": {}},
        "suggested_queries": [
            {
                "label": "Search passages",
                "query": "Gateway",
                "filters": "",
                "entity_types": "",
                "reasoning": False,
            },
        ],
    },
}

_po_preset = large_onto.plant_ontology_preset_descriptor()
if _po_preset is not None:
    ONTOLOGY_PRESETS["plant_ontology"] = _po_preset

SAMPLE_NOTES: tuple[dict[str, Any], ...] = (
    *large_onto.PLANT_ONTOLOGY_SAMPLES,
    {
        "id": "gateway-auth",
        "title": "Gateway auth note",
        "preset": "architecture",
        "key": "guide",
        "media_type": "text/plain",
        "metadata": {"project": "Apollo"},
        "text": "Gateway depends on Keycloak for OIDC authentication.",
    },
    {
        "id": "billing-service",
        "title": "Billing service note",
        "preset": "architecture",
        "key": "billing",
        "media_type": "text/plain",
        "metadata": {"project": "Apollo"},
        "text": (
            "BillingService depends on Gateway for authenticated requests.\n"
            "BillingService depends on PostgresLedger for invoice storage."
        ),
    },
    {
        "id": "hermes-telemetry",
        "title": "Hermes telemetry note",
        "preset": "architecture",
        "key": "telemetry",
        "media_type": "text/plain",
        "metadata": {"project": "Hermes"},
        "text": (
            "TelemetryCollector depends on ClickHouse for event aggregation.\n"
            "AlertRouter depends on TelemetryCollector for metric streams."
        ),
    },
    {
        "id": "gateway-vault",
        "title": "Gateway replacement note",
        "preset": "architecture",
        "key": "guide",
        "replaces_key": "guide",
        "media_type": "text/plain",
        "metadata": {"project": "Apollo"},
        "text": "Gateway depends on Vault for token signing and secrets.",
    },
    {
        "id": "observatory-note",
        "title": "Observatory team note",
        "preset": "research",
        "key": "observatory",
        "media_type": "text/markdown",
        "metadata": {"topic": "observatory"},
        "text": (
            "# North Observatory\n\n"
            "Ada Vale works for North Observatory.\n"
            "Ada Vale developed Aurora.\n"
            "Aurora is evaluated on BioBench."
        ),
    },
    {
        "id": "aurora-report",
        "title": "Aurora field report (4 chapters)",
        "preset": "research",
        "key": "aurora-report",
        "media_type": "text/markdown",
        "metadata": {"topic": "aurora"},
        "text": demo.REPORT_TEXT,
    },
)

CYPHER_PRESETS: tuple[dict[str, str], ...] = (
    {
        "label": "Domain entities",
        "query": "MATCH (n) WHERE n.name IS NOT NULL RETURN labels(n) AS labels, n.name AS name LIMIT 50",
    },
    {
        "label": "Domain relations",
        "query": (
            "MATCH (a)-[r]->(b) WHERE a.name IS NOT NULL AND b.name IS NOT NULL "
            "RETURN a.name AS source, type(r) AS rel, b.name AS target LIMIT 50"
        ),
    },
    {
        "label": "Documents",
        "query": (
            "MATCH (d:Document) "
            "RETURN d.title AS document, d.byte_length AS bytes, d.revision_id AS revision LIMIT 25"
        ),
    },
    {
        "label": "All graph nodes",
        "query": (
            "MATCH (n) "
            "RETURN labels(n) AS labels, coalesce(n.name, n.title, n.heading, n.key, id(n)) AS label LIMIT 50"
        ),
    },
)

_PERSON_PAT = r"[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?"
_MULTIWORD_CAP = r"[A-Z][A-Za-z0-9_-]+(?:\s+[A-Z][A-Za-z0-9_-]+){0,3}"
_METHOD_PAT = r"[A-Z][A-Za-z0-9_-]+(?:\s+(?:method|[A-Z][A-Za-z0-9_-]+))?"

_RE_DEPENDS = re.compile(
    r"\b([A-Z][A-Za-z0-9_-]+)\s+(?:depends on|requires)\s+([A-Z][A-Za-z0-9_-]+)\b"
)
_RE_WORKS = re.compile(rf"\b({_PERSON_PAT})\s+works for\s+({_MULTIWORD_CAP})\b")
_RE_DEVELOPED = re.compile(rf"\b({_PERSON_PAT})\s+develop(?:ed|s)(?:\s+the)?\s+({_METHOD_PAT})\b")
_RE_VALIDATED = re.compile(rf"\b({_PERSON_PAT})\s+validate(?:d|s)(?:\s+the)?\s+({_METHOD_PAT})\b")
_RE_PUBLISHED = re.compile(
    rf"\b({_MULTIWORD_CAP})\s+publish(?:ed|es)(?:\s+the)?\s+({_MULTIWORD_CAP})\b"
)
_RE_EVALUATED = re.compile(
    rf"\b({_METHOD_PAT})\s+(?:(?:is\s+)?evaluated on|uses(?:\s+the)?)\s+({_MULTIWORD_CAP})\b"
)
_RE_COLLABORATES = re.compile(rf"\b({_PERSON_PAT})\s+collaborates with\s+({_PERSON_PAT})\b")


def _kb_dir(root: Path) -> Path:
    return root / SIMPLE_DIR


def _sources_dir(root: Path) -> Path:
    return _kb_dir(root) / SIMPLE_SOURCES_DIR


def _source_file(root: Path, revision_id: str) -> Path:
    digest = hashlib.sha256(revision_id.encode("utf-8")).hexdigest()
    return _sources_dir(root) / f"{digest}.txt"


def _save_source_text(root: Path, revision_id: str, text: str) -> None:
    target = _source_file(root, revision_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def _load_source_text(root: Path, revision_id: str) -> str | None:
    target = _source_file(root, revision_id)
    if target.is_file():
        return target.read_text(encoding="utf-8")
    return None


def _meta_path(root: Path) -> Path:
    return root / SIMPLE_META


def _rag_available() -> bool:
    return find_spec("lancedb") is not None


def _default_meta() -> dict[str, Any]:
    return {
        "preset": "architecture",
        "ontology": ONTOLOGY_PRESETS["architecture"]["ontology"],
        "documents": [],
    }


def _load_meta(root: Path) -> dict[str, Any]:
    path = _meta_path(root)
    if not path.is_file():
        return _default_meta()
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return _default_meta()
    data.setdefault("preset", "custom")
    data.setdefault("ontology", _default_meta()["ontology"])
    data.setdefault("documents", [])
    return data


def _save_meta(root: Path, meta: Mapping[str, Any]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    _meta_path(root).write_text(json.dumps(meta, indent=2, sort_keys=True), encoding="utf-8")


def _build_ontology(raw: Mapping[str, Any] | None) -> Ontology | None:
    if not raw:
        return None
    entities = raw.get("entities") or {}
    relations = raw.get("relations") or {}
    if not entities and not relations:
        return None
    return Ontology.from_dict({"entities": entities, "relations": relations})


def _load_active_ontology(root: Path, meta: Mapping[str, Any]) -> Ontology | None:
    return large_onto.load_active_ontology(root, meta)


def _open_kb(
    root: Path,
    ontology: Ontology | None,
    *,
    w: Workbench | None = None,
    meta: Mapping[str, Any] | None = None,
    consent: bool = False,
):
    embeddings = None
    if _rag_available():
        emb_cfg = (meta or {}).get("embedding_config")
        if isinstance(emb_cfg, Mapping) and emb_cfg.get("mode") == "provider" and w is not None:
            embeddings, _ = large_onto.resolve_embeddings(
                w,
                meta or {},
                rag_available=True,
                provider_id=emb_cfg.get("provider_id"),
                dimension=emb_cfg.get("dimension"),
                consent=consent or bool(emb_cfg.get("consented")),
            )
        else:
            dim = (
                int(emb_cfg["dimension"])
                if isinstance(emb_cfg, Mapping)
                and isinstance(emb_cfg.get("dimension"), int)
                and emb_cfg["dimension"] >= 8
                else 32
            )
            embeddings = HashEmbeddings(dimension=dim)
    return KnowledgeBase.open(_kb_dir(root), ontology=ontology, embeddings=embeddings)


def _pattern_extractor(ontology: Ontology | None):
    """Deterministic zero-dependency offline extractor for the simplified demo."""
    allowed_entities = set(ontology.native_labels().values()) if ontology is not None else set()
    allowed_relations = (
        set(ontology.native_predicates().values()) if ontology is not None else set()
    )

    def _extract(passage, _schema, _context):
        text = passage.text
        if ontology is not None and large_onto.is_large_ontology(ontology):
            po_ents, po_rels = large_onto.extract_plant_ontology_offline(text, ontology)
            if po_ents or po_rels:
                return {"entities": po_ents, "relations": po_rels}
        entities: dict[str, dict[str, str]] = {}
        relations: list[dict[str, str]] = []

        def _add_entity(name: str, label: str) -> None:
            if label not in allowed_entities:
                return
            existing = entities.get(name)
            if existing is None or (existing["label"] == "Component" and label == "Service"):
                entities[name] = {"name": name, "label": label, "quote": name}

        def _pick_label(*candidates: str) -> str | None:
            for candidate in candidates:
                if candidate in allowed_entities:
                    return candidate
            return None

        if "REQUIRES" in allowed_relations:
            subj_label = _pick_label("Service", "Component")
            obj_label = _pick_label("Component", "Service")
            if subj_label and obj_label:
                for match in _RE_DEPENDS.finditer(text):
                    left, right = match.group(1), match.group(2)
                    right_label = (
                        "Service"
                        if "Service" in allowed_entities
                        and right.endswith(("Service", "Gateway", "Router", "Collector"))
                        else obj_label
                    )
                    _add_entity(left, subj_label)
                    _add_entity(right, right_label)
                    relations.append(
                        {
                            "subject": left,
                            "predicate": "REQUIRES",
                            "object": right,
                            "quote": match.group(0),
                        }
                    )

        if "WORKS_FOR" in allowed_relations and {"Person", "Organization"} <= allowed_entities:
            for match in _RE_WORKS.finditer(text):
                left, right = match.group(1), match.group(2)
                _add_entity(left, "Person")
                _add_entity(right, "Organization")
                relations.append(
                    {
                        "subject": left,
                        "predicate": "WORKS_FOR",
                        "object": right,
                        "quote": match.group(0),
                    }
                )

        if "DEVELOPED" in allowed_relations and {"Person", "Method"} <= allowed_entities:
            for match in _RE_DEVELOPED.finditer(text):
                left, right = match.group(1), match.group(2)
                _add_entity(left, "Person")
                _add_entity(right, "Method")
                relations.append(
                    {
                        "subject": left,
                        "predicate": "DEVELOPED",
                        "object": right,
                        "quote": match.group(0),
                    }
                )

        if "VALIDATED" in allowed_relations and {"Person", "Method"} <= allowed_entities:
            for match in _RE_VALIDATED.finditer(text):
                left, right = match.group(1), match.group(2)
                _add_entity(left, "Person")
                _add_entity(right, "Method")
                relations.append(
                    {
                        "subject": left,
                        "predicate": "VALIDATED",
                        "object": right,
                        "quote": match.group(0),
                    }
                )

        if "PUBLISHED" in allowed_relations and {"Organization", "Dataset"} <= allowed_entities:
            for match in _RE_PUBLISHED.finditer(text):
                left, right = match.group(1), match.group(2)
                _add_entity(left, "Organization")
                _add_entity(right, "Dataset")
                relations.append(
                    {
                        "subject": left,
                        "predicate": "PUBLISHED",
                        "object": right,
                        "quote": match.group(0),
                    }
                )

        if "EVALUATED_ON" in allowed_relations and {"Method", "Dataset"} <= allowed_entities:
            for match in _RE_EVALUATED.finditer(text):
                left, right = match.group(1), match.group(2)
                _add_entity(left, "Method")
                _add_entity(right, "Dataset")
                relations.append(
                    {
                        "subject": left,
                        "predicate": "EVALUATED_ON",
                        "object": right,
                        "quote": match.group(0),
                    }
                )

        if "COLLABORATES_WITH" in allowed_relations and "Person" in allowed_entities:
            for match in _RE_COLLABORATES.finditer(text):
                left, right = match.group(1), match.group(2)
                _add_entity(left, "Person")
                _add_entity(right, "Person")
                relations.append(
                    {
                        "subject": left,
                        "predicate": "COLLABORATES_WITH",
                        "object": right,
                        "quote": match.group(0),
                    }
                )

        return {"entities": list(entities.values()), "relations": relations}

    return _extract


def _build_extractor(
    w: Workbench,
    *,
    engine: str,
    ontology: Ontology | None,
    provider_id: str | None,
    consent: bool,
):
    if engine == "none":
        return None
    if ontology is None:
        raise ValueError(
            "Define at least one entity class in the ontology before running an extractor"
        )
    if engine == "demo":
        return _pattern_extractor(ontology)
    if engine == "gliner":
        from synirmos.extraction.gliner import GlinerExtractor

        settings = models.get(w)
        return GlinerExtractor(
            model_id=settings.gliner_checkpoint,
            threshold=settings.gliner_threshold,
            relation_threshold=settings.gliner.relation_threshold,
            max_sentence_distance=settings.gliner.max_sentence_distance,
        )
    if engine == "gliner-relex":
        from synirmos.extraction.gliner_relex import GlinerRelexExtractor

        settings = models.get(w)
        return GlinerRelexExtractor(
            model_id=settings.relex.model_id,
            threshold=settings.relex.threshold,
            relation_threshold=settings.relex.relation_threshold,
            max_sentence_distance=settings.relex.max_sentence_distance,
        )
    if engine == "llm":
        if not consent:
            raise ValueError("Confirm consent before sending passages to an external LLM provider")
        if not provider_id:
            raise ValueError("Choose a configured LLM provider from Model settings")
        settings = models.get(w)
        prepared = models.prepare_chat_provider(w, settings, provider_id=provider_id)
        _profile, provider, chat_config, descriptor = models.resolve_prepared_chat(prepared)
        schema = ontology.schema
        classes, predicates = allowlist_for_schema(schema)
        vocabulary = ProposerVocabulary(allowed_classes=classes, allowed_predicates=predicates)
        llm_settings = LLMSettings(
            provider=provider.name,
            model=descriptor.name,
            temperature=chat_config.temperature or 0.0,
            max_attempts=settings.jere.max_attempts,
        )
        limits = JereLimits(**settings.jere.model_dump(exclude={"max_attempts"}))
        cache = AgentCache(w.root / "simple-agent-cache.json")
        return JereExtractor.from_provider(
            provider,
            chat_config,
            settings=llm_settings,
            cache=cache,
            vocabulary=vocabulary,
            limits=limits,
            schema_fingerprint=schema.fingerprint,
            model_revision=descriptor.revision,
        )
    raise ValueError(f"Unsupported simplified extractor engine: {engine!r}")


def _is_domain_node(labels: list[str] | tuple[str, ...]) -> bool:
    return bool(labels) and not any(
        label in _INTERNAL_LABELS or label in _STRUCTURAL_LABELS for label in labels
    )


def _graph_summary(kb: KnowledgeBase) -> dict[str, Any]:
    raw_nodes = list(
        kb.cypher("MATCH (n) RETURN id(n) AS id, labels(n) AS labels, n.name AS name LIMIT 500")
    )
    raw_rels = list(
        kb.cypher(
            "MATCH (a)-[r]->(b) "
            "RETURN labels(a) AS src_labels, a.name AS source, type(r) AS predicate, "
            "labels(b) AS tgt_labels, b.name AS target LIMIT 500"
        )
    )
    domain_entities = [
        {"id": row["id"], "labels": row["labels"], "name": row["name"]}
        for row in raw_nodes
        if _is_domain_node(row.get("labels") or [])
    ]
    structural_count = sum(
        1
        for row in raw_nodes
        if any(label in _STRUCTURAL_LABELS for label in (row.get("labels") or []))
    )
    domain_relations = [
        {"source": row["source"], "predicate": row["predicate"], "target": row["target"]}
        for row in raw_rels
        if row.get("predicate") not in _STRUCTURAL_REL_TYPES
        and _is_domain_node(row.get("src_labels") or [])
        and _is_domain_node(row.get("tgt_labels") or [])
    ]
    return {
        "entity_count": len(domain_entities),
        "relation_count": len(domain_relations),
        "structural_count": structural_count,
        "entities": domain_entities[:50],
        "relations": domain_relations[:50],
    }


def _format_endpoint(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return " | ".join(str(item) for item in value if item) or "*"
    return str(value) if value else "*"


def _describe_relation(spec: Mapping[str, Any]) -> str:
    parts: list[str] = []
    domain = spec.get("domain")
    range_ = spec.get("range")
    if domain or range_:
        parts.append(f"{_format_endpoint(domain)} → {_format_endpoint(range_)}")
    if spec.get("inverse_of"):
        parts.append(f"inverse of {spec['inverse_of']}")
    if spec.get("symmetric"):
        parts.append("symmetric")
    if spec.get("transitive"):
        parts.append("transitive")
    return " · ".join(parts)


def _graph_viz_payload(
    kb: KnowledgeBase,
    meta: Mapping[str, Any],
    *,
    document_id: str | None = None,
    revision_id: str | None = None,
    seed_entity_id: str | None = None,
    query: str | None = None,
    query_mode: str = "graph",
    project: str | None = None,
    entity_type: str | None = None,
    hops: int = 1,
    fanout: int = 25,
    limit: int = 150,
    max_edges: int = 400,
    cursor: str | None = None,
) -> dict[str, Any]:
    """Project a scoped, paginated ``kb.subgraph()`` page for ``mountGraphSourcesViz``."""
    ontology_dict = meta.get("ontology") or {}
    active_ont = kb._ontology
    is_large = large_onto.is_large_ontology(active_ont, meta)
    classes = (
        []
        if is_large
        else [
            {
                "id": name,
                "name": name,
                "definition": (
                    f"Subtype of {', '.join(spec['parents'])}"
                    if isinstance(spec, Mapping) and spec.get("parents")
                    else ""
                ),
            }
            for name, spec in (ontology_dict.get("entities") or {}).items()
        ]
    )
    predicates = (
        []
        if is_large
        else [
            {
                "id": name,
                "name": name,
                "definition": _describe_relation(spec) if isinstance(spec, Mapping) else "",
            }
            for name, spec in (ontology_dict.get("relations") or {}).items()
        ]
    )

    page = kb.subgraph(
        document_id=document_id,
        revision_id=revision_id,
        filters={"project": project} if project else None,
        entity_types=[entity_type] if entity_type else None,
        seed_entity_ids=[seed_entity_id] if seed_entity_id else None,
        query=query,
        query_mode=query_mode,  # type: ignore[arg-type]
        hops=hops,
        fanout=fanout,
        include_structure=True,
        include_evidence=True,
        limit=limit,
        max_edges=max_edges,
        cursor=cursor,
    )
    entities = [
        {
            "entity_id": node.id,
            "labels": list(node.labels),
            "properties": {
                "name": node.name,
                "class_id": node.class_id,
                "approval": node.status,
            },
            "evidence_ids": list(node.evidence_ids),
            "degree": node.degree,
            "is_seed": node.is_seed,
        }
        for node in page.nodes
    ]
    if is_large and active_ont is not None:
        tbox = active_ont.tbox
        seen_cls: set[str] = set()
        for node in page.nodes:
            cid = node.class_id or (
                tbox.native_label_to_id.get(node.labels[0]) if node.labels else None
            )
            if cid and cid in tbox.active_classes and cid not in seen_cls:
                seen_cls.add(cid)
                cls_obj = tbox.active_classes[cid]
                lbl = tbox.id_to_native_label.get(cid, cls_obj.name)
                classes.append(
                    {
                        "id": lbl,
                        "name": f"{cls_obj.name} ({cls_obj.external_id})"
                        if cls_obj.external_id
                        else cls_obj.name,
                        "definition": cls_obj.definition[:160],
                    }
                )
        seen_pred: set[str] = set()
        for edge in page.edges:
            if edge.predicate and edge.predicate not in seen_pred:
                seen_pred.add(edge.predicate)
                pid = tbox.native_predicate_to_id.get(edge.predicate)
                pobj = tbox.active_properties.get(pid) if pid else None
                predicates.append(
                    {
                        "id": edge.predicate,
                        "name": pobj.name if pobj is not None else edge.predicate,
                        "definition": pobj.definition[:160] if pobj is not None else "",
                    }
                )
    supports = [
        {
            "relationship_id": edge.id,
            "source_id": edge.source_id,
            "target_id": edge.target_id,
            "predicate_id": edge.predicate,
            "properties": {
                "predicate": edge.predicate,
                "polarity": "positive",
                "approval": edge.status,
            },
            "evidence_ids": list(edge.evidence_ids),
        }
        for edge in page.edges
    ]
    referenced_evidence = [
        {
            "evidence_id": ev.evidence_id,
            "span": ev.span,
            "locator": ev.locator,
            "quote": ev.quote,
            "source_instance": ev.source_instance,
            "properties": ev.properties,
        }
        for ev in page.evidence
    ]
    sources = [
        {
            "id": doc["revision_id"],
            "title": doc["key"],
            "key": doc["key"],
            "source_kind": doc.get("source_kind", "text"),
            "replaced_by": doc.get("replaced_by"),
        }
        for doc in meta.get("documents") or []
    ]

    return {
        "status": "proposed",
        "classes": classes,
        "predicates": predicates,
        "entities": entities,
        "supports": supports,
        "evidence": referenced_evidence,
        "structure": {
            "nodes": list(page.structure_nodes),
            "edges": [list(edge) for edge in page.structure_edges],
            "mentions": [list(pair) for pair in page.structure_mentions],
            "mention_evidence": {k: list(v) for k, v in page.structure_mention_evidence.items()},
        },
        "identity_decisions": [],
        "sources": sources,
        "page": page.to_dict()["page"],
    }


def _index_summary(kb: KnowledgeBase) -> dict[str, Any]:
    rag = _rag_available()
    status = kb.index_status()
    return {
        "rag_available": rag,
        "ready": status.ready,
        "stale": not status.ready and status.generation_id is not None,
        "needs_rebuild": status.needs_rebuild,
        "reason": status.reason,
        "generation_id": status.generation_id,
        "indexed_commit": status.indexed_commit,
        "graph_commit": status.graph_commit,
    }


def _engine_choices(w: Workbench) -> list[dict[str, Any]]:
    caps = models.capabilities()
    choices: list[dict[str, Any]] = [
        {"id": "demo", "label": "Built-in pattern extractor (offline)", "needs_consent": False},
        {"id": "none", "label": "None (structure & passages only)", "needs_consent": False},
    ]
    if caps.get("gliner"):
        choices.append({"id": "gliner", "label": "GLiNER2.5 (local CPU)", "needs_consent": False})
    if caps.get("gliner-relex"):
        choices.append(
            {"id": "gliner-relex", "label": "GLiNER-Relex (local CPU)", "needs_consent": False}
        )
    for item in models.list_providers(w):
        if item.get("supports_chat") and item.get("chat_model") and caps.get(item.get("kind", "")):
            choices.append(
                {
                    "id": f"agentic:{item['id']}",
                    "label": (
                        f"Agentic Loop (L6) · {item['name']} "
                        f"({item['kind']} · {item['chat_model']})"
                    ),
                    "needs_consent": True,
                    "provider_id": item["id"],
                    "supports_large_ontology": True,
                }
            )
            choices.append(
                {
                    "id": f"llm:{item['id']}",
                    "label": f"JERE · {item['name']} ({item['kind']} · {item['chat_model']})",
                    "needs_consent": True,
                    "provider_id": item["id"],
                }
            )
    return choices


def get_state(w: Workbench) -> dict[str, Any]:
    meta = _load_meta(w.root)
    ontology = _load_active_ontology(w.root, meta)
    ont_summary = large_onto.ontology_summary(ontology, meta)
    ont_idx = large_onto.ontology_index_status(
        _kb_dir(w.root), ontology, meta, rag_available=_rag_available()
    )
    if _kb_dir(w.root).exists():
        with _open_kb(w.root, ontology, w=w, meta=meta) as kb:
            summary = _graph_summary(kb)
            idx = _index_summary(kb)
    else:
        summary = {
            "entity_count": 0,
            "relation_count": 0,
            "structural_count": 0,
            "entities": [],
            "relations": [],
        }
        idx = {
            "rag_available": _rag_available(),
            "ready": False,
            "stale": False,
            "needs_rebuild": False,
            "reason": "no-workspace",
            "generation_id": None,
            "indexed_commit": None,
            "graph_commit": None,
        }
    return {
        "preset": meta["preset"],
        "ontology": meta["ontology"],
        "ontology_summary": ont_summary,
        "ontology_index": ont_idx,
        "embedding_config": meta.get(
            "embedding_config",
            {
                "mode": "hash",
                "provider_id": "hash",
                "dimension": 32,
                "label": "Offline Hash (32D)",
            },
        ),
        "embedding_providers": large_onto.list_embedding_providers(w),
        "presets": ONTOLOGY_PRESETS,
        "samples": list(SAMPLE_NOTES),
        "cypher_presets": list(CYPHER_PRESETS),
        "documents": meta["documents"],
        "graph": summary,
        "index": idx,
        "engines": _engine_choices(w),
        "default_docling_url": DEFAULT_DOCLING_URL,
    }


def get_graph_viz(
    w: Workbench | Path,
    *,
    document_id: str | None = None,
    revision_id: str | None = None,
    seed_entity_id: str | None = None,
    query: str | None = None,
    query_mode: str = "graph",
    project: str | None = None,
    entity_type: str | None = None,
    hops: int = 1,
    fanout: int = 25,
    limit: int = 150,
    max_edges: int = 400,
    cursor: str | None = None,
) -> dict[str, Any]:
    root = w.root if isinstance(w, Workbench) else Path(w)
    wb = w if isinstance(w, Workbench) else None
    meta = _load_meta(root)
    ontology = _load_active_ontology(root, meta)
    if not _kb_dir(root).exists():
        return {
            "status": "proposed",
            "classes": [
                {"id": name, "name": name, "definition": ""}
                for name in (meta.get("ontology") or {}).get("entities") or {}
            ],
            "predicates": [
                {"id": name, "name": name, "definition": ""}
                for name in (meta.get("ontology") or {}).get("relations") or {}
            ],
            "entities": [],
            "supports": [],
            "evidence": [],
            "structure": {"nodes": [], "edges": [], "mentions": [], "mention_evidence": {}},
            "identity_decisions": [],
            "sources": [],
            "page": {
                "total_matched_nodes": 0,
                "total_matched_edges": 0,
                "returned_nodes": 0,
                "returned_edges": 0,
                "truncated": False,
                "truncation_reasons": [],
                "next_cursor": None,
                "commit_horizon": 0,
                "elapsed_ms": 0.0,
                "scope": {},
            },
        }
    with _open_kb(root, ontology, w=wb, meta=meta) as kb:
        return _graph_viz_payload(
            kb,
            meta,
            document_id=document_id,
            revision_id=revision_id,
            seed_entity_id=seed_entity_id,
            query=query,
            query_mode=query_mode,
            project=project,
            entity_type=entity_type,
            hops=hops,
            fanout=fanout,
            limit=limit,
            max_edges=max_edges,
            cursor=cursor,
        )


def get_source(w: Workbench, revision_id: str) -> dict[str, Any]:
    meta = _load_meta(w.root)
    doc = next(
        (row for row in meta.get("documents") or [] if row.get("revision_id") == revision_id),
        None,
    )
    if doc is None:
        raise Missing(f"Unknown simplified source revision: {revision_id}")
    text = _load_source_text(w.root, revision_id)
    if text is None:
        text = doc.get("preview") or ""
    return {
        "id": revision_id,
        "title": doc["key"],
        "key": doc["key"],
        "text": text,
        "source_kind": doc.get("source_kind", "text"),
        "metadata": doc.get("metadata") or {},
    }


def _resolve_doc_title(graph: Any, container_id: str, cprops: Mapping[str, Any]) -> str | None:
    for field in ("filename", "title"):
        val = cprops.get(field)
        if isinstance(val, str) and val.strip():
            return val.strip()
    for rel in ("HAS_SECTION", "HAS_TABLE", "HAS_FIGURE"):
        parents = graph.neighbors(container_id, rel, "in")
        if parents:
            found = graph.get_nodes_batch(parents[:1])
            if parents[0] in found:
                _, dprops = found[parents[0]]
                for field in ("title", "filename", "key"):
                    val = dprops.get(field)
                    if isinstance(val, str) and val.strip():
                        return val.strip()
    for parent_id in graph.neighbors(container_id, "PART_OF", "out"):
        found = graph.get_nodes_batch([parent_id])
        if parent_id in found:
            plabels, pprops = found[parent_id]
            if "Document" in plabels:
                for field in ("title", "filename", "key"):
                    val = pprops.get(field)
                    if isinstance(val, str) and val.strip():
                        return val.strip()
            nested = _resolve_doc_title(graph, parent_id, pprops)
            if nested:
                return nested
    return None


def _evidence_record_view(eid: str, raw_props: Mapping[str, Any]) -> dict[str, Any]:
    ev_props_raw = raw_props.get("evidence_properties")
    ev_props = dict(ev_props_raw) if isinstance(ev_props_raw, Mapping) else {}
    span_raw = raw_props.get("source_span")
    span: dict[str, Any] | None = None
    if isinstance(span_raw, Mapping) and span_raw.get("revision_id"):
        span = {
            "revision_id": str(span_raw["revision_id"]),
            "start": int(span_raw.get("start", 0)),
            "end": int(span_raw.get("end", 0)),
        }
    locator = ev_props.get("locator")
    quote = ev_props.get("quote")
    source_inst = ev_props.get("source_instance")
    if not isinstance(source_inst, str):
        vis = raw_props.get("prov_visibility")
        if isinstance(vis, Mapping) and isinstance(vis.get("source_instance"), str):
            source_inst = vis["source_instance"]
    return {
        "evidence_id": eid,
        "span": span,
        "locator": locator if isinstance(locator, str) else None,
        "quote": quote if isinstance(quote, str) else None,
        "source_instance": source_inst if isinstance(source_inst, str) else None,
        "properties": ev_props,
    }


def _container_passage_text(
    ws_root: Path, graph: Any, cid: str, cprops: Mapping[str, Any], rev_id: str | None
) -> str:
    direct = cprops.get("text")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()[:12_000]
    child_ids = graph.neighbors(cid, "PART_OF", "in")
    if child_ids:
        child_batch = graph.get_nodes_batch(child_ids)
        for ch_id in child_ids:
            entry = child_batch.get(ch_id)
            if entry is None:
                continue
            ch_labels, ch_props = entry
            if "Chunk" in ch_labels:
                txt = ch_props.get("text")
                if isinstance(txt, str) and txt.strip():
                    return txt.strip()[:12_000]
    if rev_id:
        src_text = _load_source_text(ws_root, rev_id)
        if src_text:
            return src_text[:12_000]
    for field in ("caption", "heading", "title"):
        val = cprops.get(field)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _sibling_entities_for_container(
    graph: Any, container_id: str, focus_entity_id: str
) -> list[dict[str, Any]]:
    mentioned_ids = [mid for mid in graph.neighbors(container_id, "MENTIONS", "out") if mid]
    if not mentioned_ids:
        return []
    m_batch = graph.get_nodes_batch(mentioned_ids)
    out: list[dict[str, Any]] = []
    for mid in mentioned_ids:
        m_entry = m_batch.get(mid)
        if m_entry is None:
            continue
        ml, mp = m_entry
        if any(lbl in _INTERNAL_LABELS or lbl in _STRUCTURAL_LABELS for lbl in ml):
            continue
        vis = mp.get("prov_visibility")
        approval = vis.get("approval", "proposed") if isinstance(vis, Mapping) else "proposed"
        out.append(
            {
                "entity_id": mid,
                "labels": list(ml),
                "properties": {
                    "name": mp.get("name") or mp.get("title") or mid,
                    "class_id": mp.get("ontology_class") or mp.get("class_id"),
                    "approval": approval,
                },
                "evidence_ids": list(mp.get("prov_evidence_ids") or []),
                "degree": 1,
                "is_seed": mid == focus_entity_id,
            }
        )
    return out


def _passage_from_container(
    ws_root: Path,
    graph: Any,
    cid: str,
    clabels: tuple[str, ...],
    cprops: Mapping[str, Any],
    *,
    entity_id: str,
    citations: list[dict[str, Any]],
) -> dict[str, Any] | None:
    kind = next(
        (k for k in ("Section", "Table", "Figure", "Chunk", "Note", "Document") if k in clabels),
        clabels[0] if clabels else "Passage",
    )
    rev_id = cprops.get("revision_id") if isinstance(cprops.get("revision_id"), str) else None
    if not rev_id:
        for cite in citations:
            span = cite.get("span")
            if isinstance(span, Mapping) and span.get("revision_id"):
                rev_id = str(span["revision_id"])
                break
    text = _container_passage_text(ws_root, graph, cid, cprops, rev_id)
    if not text:
        return None
    pages_raw = cprops.get("pages")
    pages = (
        [int(p) for p in pages_raw if isinstance(p, int)]
        if isinstance(pages_raw, (list, tuple))
        else ([int(cprops["page"])] if isinstance(cprops.get("page"), int) else [])
    )
    return {
        "id": cid,
        "kind": kind,
        "title": str(
            cprops.get("heading")
            or cprops.get("caption")
            or cprops.get("title")
            or cprops.get("key")
            or kind
        ),
        "document_title": _resolve_doc_title(graph, cid, cprops),
        "pages": pages,
        "source_key": cprops.get("source_key"),
        "revision_id": rev_id,
        "span_start": cprops.get("span_start"),
        "span_end": cprops.get("span_end"),
        "text": text,
        "entities": _sibling_entities_for_container(graph, cid, entity_id),
    }


def get_entity_citations(w: Workbench | Path, entity_id: str) -> dict[str, Any]:
    """Load all citations and grounding passages for one entity directly from GestaltDB."""
    ws_root = w.root if isinstance(w, Workbench) else Path(w)
    if not _kb_dir(ws_root).exists():
        raise Missing(f"Unknown entity: {entity_id}")
    meta = _load_meta(ws_root)
    ontology = _load_active_ontology(ws_root, meta)
    with _open_kb(ws_root, ontology, meta=meta) as kb:
        graph = kb._graph
        found = graph.get_nodes_batch([entity_id])
        if entity_id not in found:
            raise Missing(f"Unknown entity: {entity_id}")
        ent_labels, ent_props = found[entity_id]
        raw_ev_ids = list(ent_props.get("prov_evidence_ids") or [])
        ev_batch = graph.get_nodes_batch(raw_ev_ids) if raw_ev_ids else {}
        citations = [
            _evidence_record_view(eid, ev_batch[eid][1]) for eid in raw_ev_ids if eid in ev_batch
        ]

        # 1) Direct reverse MENTIONS lookup in GestaltDB (O(degree), sub-millisecond).
        mentioner_ids = graph.neighbors(entity_id, "MENTIONS", "in")
        mentioner_batch = graph.get_nodes_batch(mentioner_ids) if mentioner_ids else {}
        passages: list[dict[str, Any]] = []
        seen_keys: set[tuple[str, str]] = set()
        for cid in mentioner_ids:
            entry = mentioner_batch.get(cid)
            if entry is None:
                continue
            item = _passage_from_container(
                ws_root,
                graph,
                cid,
                entry[0],
                entry[1],
                entity_id=entity_id,
                citations=citations,
            )
            if item is None:
                continue
            dedup = (cid, item["text"][:200])
            if dedup not in seen_keys:
                seen_keys.add(dedup)
                passages.append(item)

        # 2) Fallback: materialize passage directly from byte-span captured UTF-8 source.
        if not passages:
            seen_revs: set[str] = set()
            for cite in citations:
                span = cite.get("span")
                rev = (
                    str(span["revision_id"])
                    if isinstance(span, Mapping) and span.get("revision_id")
                    else None
                )
                if not rev or rev in seen_revs:
                    continue
                seen_revs.add(rev)
                src_text = _load_source_text(ws_root, rev)
                if not src_text:
                    continue
                doc_rec = next(
                    (d for d in meta.get("documents") or [] if d.get("revision_id") == rev),
                    None,
                )
                passages.append(
                    {
                        "id": f"source:{rev}",
                        "kind": "Document",
                        "title": str(doc_rec["key"]) if doc_rec else rev,
                        "document_title": str(doc_rec["key"]) if doc_rec else None,
                        "pages": [],
                        "source_key": None,
                        "revision_id": rev,
                        "span_start": 0,
                        "span_end": len(src_text.encode("utf-8")),
                        "text": src_text[:12_000],
                        "entities": [
                            {
                                "entity_id": entity_id,
                                "labels": list(ent_labels),
                                "properties": {
                                    "name": ent_props.get("name") or entity_id,
                                    "class_id": ent_props.get("ontology_class")
                                    or ent_props.get("class_id"),
                                    "approval": "proposed",
                                },
                                "evidence_ids": raw_ev_ids,
                                "degree": 1,
                                "is_seed": True,
                            }
                        ],
                    }
                )

    return {
        "entity_id": entity_id,
        "name": str(ent_props.get("name") or ent_props.get("title") or entity_id),
        "labels": list(ent_labels),
        "citations": citations,
        "passages": passages,
    }


def set_ontology(
    w: Workbench,
    *,
    ontology_dict: Mapping[str, Any],
    preset: str | None = None,
) -> dict[str, Any]:
    if preset in ("plant_ontology", "plant_ontology_full", "plant_ontology_slice"):
        return import_ontology(w, preset_key=preset)
    normalized = {
        "entities": dict(ontology_dict.get("entities") or {}),
        "relations": dict(ontology_dict.get("relations") or {}),
    }
    # Validate immediately via Synirmos's direct Ontology API.
    built = _build_ontology(normalized)
    meta = _load_meta(w.root)
    meta["ontology"] = normalized
    meta["preset"] = preset or "custom"
    meta["ontology_source"] = {"kind": "dict"}
    _save_meta(w.root, meta)
    return {
        "preset": meta["preset"],
        "ontology": normalized,
        "ontology_summary": large_onto.ontology_summary(built, meta),
        "ontology_index": large_onto.ontology_index_status(
            _kb_dir(w.root), built, meta, rag_available=_rag_available()
        ),
        "entity_types": sorted(built.native_labels().values()) if built is not None else [],
        "relation_types": sorted(built.native_predicates().values()) if built is not None else [],
    }


def import_ontology(
    w: Workbench,
    *,
    preset_key: str | None = None,
    filename: str | None = None,
    content: bytes | None = None,
) -> dict[str, Any]:
    meta = _load_meta(w.root)
    ontology, updated_meta = large_onto.import_ontology_source(
        w.root,
        meta,
        preset_key=preset_key,
        filename=filename,
        content=content,
    )
    _save_meta(w.root, updated_meta)
    summary = large_onto.ontology_summary(ontology, updated_meta)
    ont_idx = large_onto.ontology_index_status(
        _kb_dir(w.root), ontology, updated_meta, rag_available=_rag_available()
    )
    return {
        "preset": updated_meta["preset"],
        "ontology": updated_meta["ontology"],
        "ontology_summary": summary,
        "ontology_index": ont_idx,
        "entity_types": [],
        "relation_types": [],
    }


def sync_ontology_index(
    w: Workbench,
    *,
    vector_search: VectorSearchPolicy = "auto",
    embedding_provider_id: str | None = None,
    embedding_dimension: int | None = None,
    consent: bool = False,
    force_rebuild: bool = False,
) -> dict[str, Any]:
    meta = _load_meta(w.root)
    result, updated_meta = large_onto.sync_ontology_index(
        w,
        _kb_dir(w.root),
        meta,
        rag_available=_rag_available(),
        vector_search=vector_search,
        embedding_provider_id=embedding_provider_id,
        embedding_dimension=embedding_dimension,
        consent=consent,
        force_rebuild=force_rebuild,
    )
    _save_meta(w.root, updated_meta)
    return result


def search_ontology(
    w: Workbench,
    *,
    query: str,
    mode: SearchMode = "hybrid",
    top_k: int = 12,
    kind: str | None = None,
    branch: str | None = None,
    preview_slice: bool = False,
    max_classes: int = 18,
    max_predicates: int = 6,
    consent: bool = False,
) -> dict[str, Any]:
    meta = _load_meta(w.root)
    return large_onto.search_ontology_terms(
        w,
        _kb_dir(w.root),
        meta,
        rag_available=_rag_available(),
        query=query,
        mode=mode,
        top_k=top_k,
        kind=kind,
        branch=branch,
        preview_slice=preview_slice,
        max_classes=max_classes,
        max_predicates=max_predicates,
        consent=consent,
    )


def get_ontology_term(w: Workbench | Path, term_id: str) -> dict[str, Any]:
    root = w.root if isinstance(w, Workbench) else Path(w)
    meta = _load_meta(root)
    return large_onto.get_ontology_term_card(root, meta, term_id)


def _parse_engine_spec(engine: str, provider_id: str | None) -> tuple[str, str | None]:
    if engine.startswith("agentic:"):
        return "agentic", engine.split(":", 1)[1]
    if engine.startswith("llm:"):
        return "llm", engine.split(":", 1)[1]
    return engine, provider_id


def _build_selector_for_kb(
    kb: KnowledgeBase,
    ontology: Ontology | None,
    meta: Mapping[str, Any],
    *,
    max_classes: int = 18,
    max_predicates: int = 6,
    search_mode: SearchMode = "hybrid",
) -> HybridOntologySelector | None:
    if ontology is None or not large_onto.is_large_ontology(ontology, meta):
        return None
    if not _rag_available():
        return None
    tbox_idx = kb.ontology_index()
    if tbox_idx is None and kb._embeddings is not None:
        kb.sync_ontology_index()
        tbox_idx = kb.ontology_index()
    if tbox_idx is None:
        return None
    return HybridOntologySelector(
        kb.search_service(),
        top_k=min(12, max_classes),
        max_classes=max_classes,
        max_predicates=max_predicates,
        hops=1,
        mode=search_mode,
    )


def ingest_text(
    w: Workbench,
    *,
    key: str,
    text: str,
    media_type: str = "text/plain",
    metadata: Mapping[str, Any] | None = None,
    engine: str = "demo",
    provider_id: str | None = None,
    context_mode: str = "none",
    consent: bool = False,
    ontology_slice_max_classes: int = 18,
    ontology_slice_max_predicates: int = 6,
    ontology_search_mode: SearchMode = "hybrid",
    max_tool_steps: int = 8,
    max_repairs: int = 2,
) -> dict[str, Any]:
    meta = _load_meta(w.root)
    ontology = _load_active_ontology(w.root, meta)
    engine_kind, resolved_provider = _parse_engine_spec(engine, provider_id)
    clean_meta = dict(metadata) if metadata else None
    agent_report_view: dict[str, Any] | None = None

    with _open_kb(w.root, ontology, w=w, meta=meta, consent=consent) as kb:
        if engine_kind == "agentic":
            if ontology is None:
                raise ValueError(
                    "Load or define an ontology before running the LangChain Agentic Loop"
                )
            if not resolved_provider:
                raise ValueError("Choose a configured LLM provider from Model settings")
            extractor, selector = large_onto.build_agentic_loop_extractor(
                w,
                kb,
                ontology,
                provider_id=resolved_provider,
                consent=consent,
                ontology_mode=ontology_search_mode,
                graph_mode="hybrid" if kb.index_status().ready else "lexical",
                slice_max_classes=ontology_slice_max_classes,
                slice_max_predicates=ontology_slice_max_predicates,
                max_tool_steps=max_tool_steps,
                max_repairs=max_repairs,
            )
        else:
            extractor = _build_extractor(
                w,
                engine=engine_kind,
                ontology=ontology,
                provider_id=resolved_provider,
                consent=consent,
            )
            selector = (
                _build_selector_for_kb(
                    kb,
                    ontology,
                    meta,
                    max_classes=ontology_slice_max_classes,
                    max_predicates=ontology_slice_max_predicates,
                    search_mode=ontology_search_mode,
                )
                if engine_kind in ("gliner", "gliner-relex")
                else None
            )

        pipeline = (
            Pipeline(
                extractor=extractor,
                context=context_mode,  # type: ignore[arg-type]
                ontology_selector=selector,
                on_missing_index="degrade",
            )
            if extractor is not None
            else None
        )
        report = kb.ingest_text(
            text,
            key=key,
            metadata=clean_meta,
            pipeline=pipeline,
        )
        agent_report_view = large_onto.serialize_agent_report(extractor)
        summary = _graph_summary(kb)
        idx = _index_summary(kb)

    _save_source_text(w.root, report.document.revision_id, text)
    record = {
        "key": key,
        "revision_id": report.document.revision_id,
        "document_id": report.document.document_id,
        "source_kind": "markdown" if media_type == "text/markdown" else "text",
        "chunks": report.chunks,
        "sections": report.sections,
        "metadata": clean_meta or {},
        "engine": engine,
        "context": report.effective_context,
        "preview": text[:160],
        "ingested_at": report.document.observed_at.isoformat(),
        "replaced_by": None,
    }
    meta["documents"].append(record)
    _save_meta(w.root, meta)
    return {
        "document": record,
        "diagnostics": list(report.diagnostics),
        "link_candidates": [asdict(c) for c in report.link_candidates],
        "agent_report": agent_report_view,
        "graph": summary,
        "index": idx,
    }


def replace_text(
    w: Workbench,
    *,
    key: str,
    replacing: str,
    text: str,
    media_type: str = "text/plain",
    metadata: Mapping[str, Any] | None = None,
    engine: str = "demo",
    provider_id: str | None = None,
    context_mode: str = "none",
    consent: bool = False,
    ontology_slice_max_classes: int = 18,
    ontology_slice_max_predicates: int = 6,
    ontology_search_mode: SearchMode = "hybrid",
    max_tool_steps: int = 8,
    max_repairs: int = 2,
) -> dict[str, Any]:
    meta = _load_meta(w.root)
    ontology = _load_active_ontology(w.root, meta)
    engine_kind, resolved_provider = _parse_engine_spec(engine, provider_id)
    clean_meta = dict(metadata) if metadata else None
    with _open_kb(w.root, ontology, w=w, meta=meta, consent=consent) as kb:
        if engine_kind == "agentic":
            if ontology is None:
                raise ValueError(
                    "Load or define an ontology before running the LangChain Agentic Loop"
                )
            if not resolved_provider:
                raise ValueError("Choose a configured LLM provider from Model settings")
            extractor, selector = large_onto.build_agentic_loop_extractor(
                w,
                kb,
                ontology,
                provider_id=resolved_provider,
                consent=consent,
                ontology_mode=ontology_search_mode,
                graph_mode="hybrid" if kb.index_status().ready else "lexical",
                slice_max_classes=ontology_slice_max_classes,
                slice_max_predicates=ontology_slice_max_predicates,
                max_tool_steps=max_tool_steps,
                max_repairs=max_repairs,
            )
        else:
            extractor = _build_extractor(
                w,
                engine=engine_kind,
                ontology=ontology,
                provider_id=resolved_provider,
                consent=consent,
            )
            selector = (
                _build_selector_for_kb(
                    kb,
                    ontology,
                    meta,
                    max_classes=ontology_slice_max_classes,
                    max_predicates=ontology_slice_max_predicates,
                    search_mode=ontology_search_mode,
                )
                if engine_kind in ("gliner", "gliner-relex")
                else None
            )
        pipeline = (
            Pipeline(
                extractor=extractor,
                context=context_mode,  # type: ignore[arg-type]
                ontology_selector=selector,
                on_missing_index="degrade",
            )
            if extractor is not None
            else None
        )
        report = kb.replace_text(text, key=key, replacing=replacing)
        if pipeline is not None:
            at = report.document.observed_at
            timing = RevisionTiming(valid=ValidInterval(start=at), observed_at=at, info_horizon=at)
            source_key = SourceKey(source_instance=kb._source, native_key=key)
            captured = capture_text(
                text,
                document=TextDocument(key=source_key, title=key),
                timing=timing,
                media_type="text/plain",
            )
            revision = captured.revision.model_copy(update={"supersedes_revision_id": replacing})
            captured = replace(captured, revision=revision)
            visibility = Visibility(
                source_instance=kb._source,
                collection_ids=kb._storage_scope.collection_ids,
                timing=timing,
                approval=ApprovalStatus.PROPOSED,
            )
            _, pre_chunks, _ = lexical_projection(captured, visibility, limits=WriteLimits())
            if pre_chunks:
                out = Enricher.for_document(captured.revision, captured.data)
                owner = out.entity("Note", key=key, evidence=f"note:{key}", metadata={"key": key})
                for chunk in pre_chunks:
                    out.passage(chunk.span, owner=owner, metadata={"key": key, "kind": "note"})
                kb.ingest(out.finish(), capture=captured, pipeline=pipeline, metadata=clean_meta)
        summary = _graph_summary(kb)
        idx = _index_summary(kb)

    _save_source_text(w.root, report.document.revision_id, text)
    for existing in meta["documents"]:
        if existing["revision_id"] == replacing:
            existing["replaced_by"] = report.document.revision_id
    record = {
        "key": key,
        "revision_id": report.document.revision_id,
        "document_id": report.document.document_id,
        "source_kind": "markdown" if media_type == "text/markdown" else "text",
        "chunks": report.chunks,
        "sections": report.sections,
        "metadata": clean_meta or {},
        "engine": engine,
        "context": report.effective_context,
        "preview": text[:160],
        "ingested_at": report.document.observed_at.isoformat(),
        "supersedes": replacing,
        "replaced_by": None,
    }
    meta["documents"].append(record)
    _save_meta(w.root, meta)
    return {
        "document": record,
        "diagnostics": list(report.diagnostics),
        "graph": summary,
        "index": idx,
    }


def prepare_extractor(
    w: Workbench,
    *,
    engine: str = "demo",
    provider_id: str | None = None,
    consent: bool = False,
) -> tuple[Ontology | None, Any]:
    """Resolve the active simple-KB ontology and extractor before releasing workspace locks."""
    meta = _load_meta(w.root)
    ontology = _load_active_ontology(w.root, meta)
    engine_kind, resolved_provider = _parse_engine_spec(engine, provider_id)
    if engine_kind == "agentic":
        if ontology is None:
            raise ValueError("Load or define an ontology before running the LangChain Agentic Loop")
        if not resolved_provider:
            raise ValueError("Choose a configured LLM provider from Model settings")
        with _open_kb(w.root, ontology, w=w, meta=meta, consent=consent) as kb:
            extractor, _ = large_onto.build_agentic_loop_extractor(
                w,
                kb,
                ontology,
                provider_id=resolved_provider,
                consent=consent,
            )
        return ontology, extractor
    extractor = _build_extractor(
        w,
        engine=engine_kind,
        ontology=ontology,
        provider_id=resolved_provider,
        consent=consent,
    )
    return ontology, extractor


def ingest_pdf(
    root: Path | Workbench,
    *,
    filename: str,
    content: bytes,
    key: str | None = None,
    metadata: Mapping[str, Any] | None = None,
    docling_url: str = DEFAULT_DOCLING_URL,
    engine: str = "demo",
    provider_id: str | None = None,
    context_mode: str = "none",
    consent: bool = False,
    run_id: str | None = None,
    max_pages_per_batch: int = 10,
    bypass_docling_cache: bool = False,
    ontology: Ontology | None = None,
    extractor: Any = None,
    extractor_prepared: bool = False,
    transport: Any = None,
) -> dict[str, Any]:
    """Ingest raw streamed PDF bytes via Docling with page batching and durable resume."""
    if not content:
        raise ValueError("Uploaded PDF is empty")
    if len(content) > MAX_PDF_BYTES:
        raise ValueError(f"Uploaded PDF exceeds {MAX_PDF_BYTES} bytes")

    ws_root = root.root if isinstance(root, Workbench) else Path(root)
    meta = _load_meta(ws_root)
    active_ontology = ontology if ontology is not None else _load_active_ontology(ws_root, meta)
    if not extractor_prepared:
        if not isinstance(root, Workbench):
            engine_kind, _ = _parse_engine_spec(engine, provider_id)
            if engine_kind == "none":
                extractor = None
            elif engine_kind == "demo":
                extractor = _pattern_extractor(active_ontology)
            else:
                raise ValueError("Prepared extractor or Workbench is required for non-demo engines")
        else:
            engine_kind, resolved_provider = _parse_engine_spec(engine, provider_id)
            extractor = _build_extractor(
                root,
                engine=engine_kind,
                ontology=active_ontology,
                provider_id=resolved_provider,
                consent=consent,
            )

    pipeline = (
        Pipeline(
            extractor=extractor,
            context=context_mode,  # type: ignore[arg-type]
            on_missing_index="degrade",
        )
        if extractor is not None
        else None
    )
    clean_meta = dict(metadata) if metadata else None
    native_key = (key or filename).strip() or filename
    at = datetime.now(UTC)
    captured = capture_binary(
        content,
        document=TextDocument(key=SourceKey(source_instance="simple:pdf", native_key=native_key)),
        media_type="application/pdf",
        timing=RevisionTiming(valid=ValidInterval(start=at), observed_at=at, info_horizon=at),
    )

    config = DoclingServeConfig(base_url=docling_url, max_file_bytes=MAX_PDF_BYTES)
    docling_cache = (
        None
        if bypass_docling_cache
        else DoclingConversionCache(_kb_dir(ws_root) / ".docling-cache")
    )
    with (
        DoclingServeClient(config, transport=transport, cache=docling_cache) as docling,
        _open_kb(ws_root, active_ontology) as kb,
    ):
        report = kb.ingest_docling_resumable(
            captured,
            docling,
            options=DoclingConvertOptions(to_formats=("md", "json")),
            max_pages_per_batch=max_pages_per_batch,
            run_id=run_id,
            pipeline=pipeline,
            metadata=clean_meta,
            limits=WriteLimits.for_large_document(),
        )
        summary = _graph_summary(kb)
        idx = _index_summary(kb)

    revision_id = report.base_revision_id or captured.revision.revision_id
    preview = (
        f"PDF converted via Docling ({filename}, {len(content)} bytes, "
        f"{report.batches} page batch(es))"
    )
    _save_source_text(ws_root, revision_id, preview)
    record = {
        "key": native_key,
        "revision_id": revision_id,
        "document_id": captured.revision.document.document_id,
        "source_kind": "pdf",
        "chunks": report.passages,
        "sections": report.entities,
        "metadata": clean_meta or {},
        "engine": engine,
        "context": context_mode if pipeline is not None else "none",
        "preview": preview,
        "ingested_at": at.isoformat(),
        "replaced_by": None,
        "run_id": report.run_id,
        "batches": report.batches,
    }
    meta = _load_meta(ws_root)
    meta["documents"].append(record)
    _save_meta(ws_root, meta)
    return {
        "document": record,
        "run_id": report.run_id,
        "batches": report.batches,
        "batches_reused": report.batches_reused,
        "conversion_reused": report.conversion_reused,
        "passages_cached": report.passages_cached,
        "passages_extracted": report.passages_extracted,
        "entities": report.entities,
        "relationships": report.relationships,
        "passages": report.passages,
        "diagnostics": list(report.diagnostics),
        "rejected": list(report.rejected),
        "graph": summary,
        "index": idx,
    }


def _record_pdf_document(
    ws_root: Path,
    *,
    filename: str,
    byte_length: int,
    native_key: str,
    document_id: str,
    revision_id: str,
    metadata: Mapping[str, Any] | None,
    engine: str,
    context_mode: str,
    has_pipeline: bool,
    at: datetime,
    report: Any,
) -> dict[str, Any]:
    preview = (
        f"PDF converted via Docling ({filename}, {byte_length} bytes, "
        f"{report.batches} page batch(es))"
    )
    _save_source_text(ws_root, revision_id, preview)
    record = {
        "key": native_key,
        "revision_id": revision_id,
        "document_id": document_id,
        "source_kind": "pdf",
        "chunks": report.passages,
        "sections": report.entities,
        "metadata": dict(metadata) if metadata else {},
        "engine": engine,
        "context": context_mode if has_pipeline else "none",
        "preview": preview,
        "ingested_at": at.isoformat(),
        "replaced_by": None,
        "run_id": report.run_id,
        "batches": report.batches,
    }
    meta = _load_meta(ws_root)
    meta["documents"].append(record)
    _save_meta(ws_root, meta)
    return record


def _extract_conversion_warnings(
    raw: Mapping[str, Any], *, conversion_path: Path | None = None
) -> tuple[bool, int, list[str]]:
    meta = raw.get("meta") if isinstance(raw.get("meta"), Mapping) else {}
    conv_status = str(meta.get("conversion_status") or "")
    error_count = int(meta.get("conversion_error_count") or 0)
    errors = [str(e) for e in (meta.get("conversion_errors") or []) if e]
    if (
        error_count == 0
        and not errors
        and conversion_path is not None
        and conversion_path.is_file()
    ):
        try:
            conv_raw = json.loads(conversion_path.read_text(encoding="utf-8"))
            res = conv_raw.get("result") if isinstance(conv_raw, Mapping) else None
            if isinstance(res, Mapping):
                conv_status = str(res.get("status") or conv_status)
                raw_errors = [str(e) for e in (res.get("errors") or []) if e]
                error_count = len(raw_errors)
                errors = list(dict.fromkeys(raw_errors))[:5]
        except (OSError, ValueError):
            pass
    partial = conv_status == "partial_success" or error_count > 0
    return partial, error_count, errors


def _checkpoint_to_run_view(
    raw: Mapping[str, Any], *, conversion_path: Path | None = None
) -> dict[str, Any]:
    completed_batches = raw.get("completed_batches")
    completed_count = (
        len(completed_batches)
        if isinstance(completed_batches, list)
        else int(completed_batches or 0)
    )
    total_batches = int(raw.get("total_batches") or 0)
    status = str(raw.get("status") or "unknown")
    meta = raw.get("meta") if isinstance(raw.get("meta"), Mapping) else {}
    ext_cfg = (
        dict(raw.get("extraction_config"))
        if isinstance(raw.get("extraction_config"), Mapping)
        else {}
    )
    partial, conv_error_count, conv_errors = _extract_conversion_warnings(
        raw, conversion_path=conversion_path
    )
    return {
        "run_id": str(raw.get("run_id") or ""),
        "filename": str(
            meta.get("filename") or raw.get("filename") or raw.get("document_key") or ""
        ),
        "key": str(meta.get("filename") or raw.get("document_key") or raw.get("filename") or ""),
        "engine": ext_cfg.get("label") or ext_cfg.get("extractor"),
        "extraction_config": ext_cfg,
        "status": status,
        "stage": status,
        "active": False,
        "can_cancel": False,
        "can_resume": status in {"failed", "cancelled", "converting", "extracting", "committing"},
        "started_at": raw.get("created_at") or raw.get("observed_at") or raw.get("updated_at"),
        "updated_at": raw.get("updated_at"),
        "error": raw.get("error"),
        "partial_conversion": partial,
        "conversion_error_count": conv_error_count,
        "conversion_errors": conv_errors,
        "diagnostics": ["docling-partial-conversion"] if partial else [],
        "progress": {
            "run_id": str(raw.get("run_id") or ""),
            "status": status,
            "stage": status,
            "total_batches": total_batches,
            "completed_batches": completed_count,
            "total_passages": int(raw.get("total_passages") or 0),
            "completed_passages": int(raw.get("completed_passages") or 0),
            "cached_passages": int(raw.get("cached_passages") or 0),
            "conversion_reused": bool(raw.get("conversion_reused", False)),
            "entities": int(raw.get("entities") or 0),
            "relationships": int(raw.get("relationships") or 0),
            "passages": int(raw.get("passages") or 0),
            "elapsed_ms": float(raw.get("elapsed_ms") or 0.0),
            "message": "",
            "error": raw.get("error"),
        },
        "document": None,
    }


class SimplePdfRunManager:
    """Lightweight in-process tracker for async resumable PDF runs (no job queue)."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._runs: dict[str, dict[str, Any]] = {}
        self._handles: dict[str, IngestHandle] = {}
        self._cancel_flags: dict[str, Event] = {}
        self._threads: dict[str, Thread] = {}

    def _snapshot(self, run_id: str) -> dict[str, Any]:
        entry = self._runs[run_id]
        status = entry["status"]
        active = status in {"pending", "converting", "extracting", "committing"}
        return {
            **entry,
            "active": active,
            "can_cancel": active,
            "can_resume": status in {"failed", "cancelled"},
        }

    def start(
        self,
        ws_root: Path,
        *,
        filename: str,
        content: bytes,
        key: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        docling_url: str = DEFAULT_DOCLING_URL,
        engine: str = "demo",
        provider_id: str | None = None,
        context_mode: str = "none",
        consent: bool = False,
        run_id: str | None = None,
        max_pages_per_batch: int = 10,
        bypass_docling_cache: bool = False,
        ontology: Ontology | None = None,
        extractor: Any = None,
        extractor_prepared: bool = False,
        transport: Any = None,
    ) -> dict[str, Any]:
        del provider_id, consent
        if not content:
            raise ValueError("Uploaded PDF is empty")
        if len(content) > MAX_PDF_BYTES:
            raise ValueError(f"Uploaded PDF exceeds {MAX_PDF_BYTES} bytes")

        meta = _load_meta(ws_root)
        active_ontology = ontology if ontology is not None else _load_active_ontology(ws_root, meta)
        if not extractor_prepared:
            engine_kind, _ = _parse_engine_spec(engine, None)
            if engine_kind == "none":
                extractor = None
            elif engine_kind == "demo":
                extractor = _pattern_extractor(active_ontology)
            else:
                raise ValueError("Prepared extractor is required for non-demo engines")

        resolved_run_id = (run_id or f"pdf-{uuid4().hex[:10]}").strip()
        native_key = (key or filename).strip() or filename
        clean_meta = dict(metadata) if metadata else None
        started = datetime.now(UTC)

        with self._lock:
            existing = self._runs.get(resolved_run_id)
            if existing and existing["status"] in {
                "pending",
                "converting",
                "extracting",
                "committing",
            }:
                raise ValueError(f"PDF ingest run {resolved_run_id!r} is already running")

            cancel_event = Event()
            self._cancel_flags[resolved_run_id] = cancel_event
            self._runs[resolved_run_id] = {
                "run_id": resolved_run_id,
                "filename": filename,
                "key": native_key,
                "engine": engine,
                "ontology_preset": meta.get("preset", "custom"),
                "extraction_config": {
                    "extractor": engine,
                    "context_mode": context_mode,
                    "max_pages_per_batch": max_pages_per_batch,
                },
                "status": "pending",
                "stage": "queued",
                "started_at": started.isoformat(),
                "updated_at": started.isoformat(),
                "error": None,
                "partial_conversion": False,
                "conversion_error_count": 0,
                "conversion_errors": [],
                "diagnostics": [],
                "domain_entities_added": None,
                "domain_relations_added": None,
                "progress": IngestProgress(
                    run_id=resolved_run_id,
                    status="pending",
                    stage="queued",
                    message=f"Queued {filename} ({len(content)} bytes)",
                ).to_dict(),
                "document": None,
                "report": None,
            }
            initial_view = self._snapshot(resolved_run_id)

        def _on_progress(progress: IngestProgress) -> None:
            # Core completion precedes app finalization. Publish it with the result below.
            if progress.status == "completed":
                return
            now_iso = datetime.now(UTC).isoformat()
            with self._lock:
                rec = self._runs.get(resolved_run_id)
                if rec is not None:
                    rec["status"] = progress.status
                    rec["stage"] = progress.stage
                    rec["updated_at"] = now_iso
                    rec["progress"] = progress.to_dict()
                    if progress.extraction_config:
                        rec["extraction_config"] = dict(progress.extraction_config)
                    if progress.error:
                        rec["error"] = progress.error

        def _worker() -> None:
            pipeline = (
                Pipeline(
                    extractor=extractor,
                    context=context_mode,  # type: ignore[arg-type]
                    on_missing_index="degrade",
                )
                if extractor is not None
                else None
            )
            at = datetime.now(UTC)
            captured = capture_binary(
                content,
                document=TextDocument(
                    key=SourceKey(source_instance="simple:pdf", native_key=native_key)
                ),
                media_type="application/pdf",
                timing=RevisionTiming(
                    valid=ValidInterval(start=at), observed_at=at, info_horizon=at
                ),
            )
            config = DoclingServeConfig(
                base_url=docling_url,
                max_file_bytes=MAX_PDF_BYTES,
                timeout_seconds=300.0,
            )
            docling_cache = (
                None
                if bypass_docling_cache
                else DoclingConversionCache(_kb_dir(ws_root) / ".docling-cache")
            )
            try:
                with (
                    DoclingServeClient(config, transport=transport, cache=docling_cache) as docling,
                    _open_kb(ws_root, active_ontology) as kb,
                ):
                    before_summary = _graph_summary(kb)
                    handle = kb.ingest_docling_async(
                        captured,
                        docling,
                        options=DoclingConvertOptions(to_formats=("md", "json")),
                        max_pages_per_batch=max_pages_per_batch,
                        run_id=resolved_run_id,
                        pipeline=pipeline,
                        metadata=clean_meta,
                        limits=WriteLimits.for_large_document(),
                        on_progress=_on_progress,
                    )
                    with self._lock:
                        self._handles[resolved_run_id] = handle
                    if cancel_event.is_set():
                        handle.cancel()
                    report = handle.wait()
                    final_progress = handle.progress.to_dict()
                    after_summary = _graph_summary(kb)
                domain_entities_added = max(
                    0, after_summary["entity_count"] - before_summary["entity_count"]
                )
                domain_relations_added = max(
                    0, after_summary["relation_count"] - before_summary["relation_count"]
                )

                revision_id = report.base_revision_id or captured.revision.revision_id
                doc_record = _record_pdf_document(
                    ws_root,
                    filename=filename,
                    byte_length=len(content),
                    native_key=native_key,
                    document_id=captured.revision.document.document_id,
                    revision_id=revision_id,
                    metadata=clean_meta,
                    engine=engine,
                    context_mode=context_mode,
                    has_pipeline=pipeline is not None,
                    at=at,
                    report=report,
                )
                cp_store = IngestCheckpointStore(_kb_dir(ws_root) / ".ingest-checkpoints")
                cp_state = cp_store.load_state(resolved_run_id) or {}
                conv_path = (
                    _kb_dir(ws_root) / ".ingest-checkpoints" / resolved_run_id / "conversion.json"
                )
                partial_conv, conv_err_count, conv_errs = _extract_conversion_warnings(
                    cp_state, conversion_path=conv_path
                )
                diags = list(report.diagnostics)
                if "docling-partial-conversion" in diags:
                    partial_conv = True
                with self._lock:
                    rec = self._runs.get(resolved_run_id)
                    if rec is not None:
                        rec["status"] = "completed"
                        rec["stage"] = "completed"
                        rec["updated_at"] = datetime.now(UTC).isoformat()
                        rec["progress"] = final_progress
                        rec["partial_conversion"] = partial_conv
                        rec["conversion_error_count"] = conv_err_count
                        rec["conversion_errors"] = conv_errs
                        rec["diagnostics"] = diags
                        rec["domain_entities_added"] = domain_entities_added
                        rec["domain_relations_added"] = domain_relations_added
                        if report.extraction_config:
                            rec["extraction_config"] = dict(report.extraction_config)
                        rec["document"] = doc_record
                        rec["report"] = {
                            "run_id": report.run_id,
                            "batches": report.batches,
                            "batches_reused": report.batches_reused,
                            "conversion_reused": report.conversion_reused,
                            "passages_cached": report.passages_cached,
                            "passages_extracted": report.passages_extracted,
                            "entities": report.entities,
                            "relationships": report.relationships,
                            "passages": report.passages,
                            "diagnostics": diags,
                            "rejected": list(report.rejected),
                        }
            except IngestCancelledError:
                with self._lock:
                    rec = self._runs.get(resolved_run_id)
                    if rec is not None:
                        rec["status"] = "cancelled"
                        rec["stage"] = "cancelled"
                        rec["updated_at"] = datetime.now(UTC).isoformat()
                        rec["error"] = "Cancelled by user"
            except Exception as exc:
                with self._lock:
                    rec = self._runs.get(resolved_run_id)
                    if rec is not None:
                        rec["status"] = "failed"
                        rec["stage"] = "failed"
                        rec["updated_at"] = datetime.now(UTC).isoformat()
                        rec["error"] = str(exc)
            finally:
                with self._lock:
                    self._handles.pop(resolved_run_id, None)
                    self._cancel_flags.pop(resolved_run_id, None)

        thread = Thread(target=_worker, name=f"simple-pdf-{resolved_run_id}", daemon=True)
        with self._lock:
            self._threads[resolved_run_id] = thread
        thread.start()
        return initial_view

    def list_runs(self, ws_root: Path) -> list[dict[str, Any]]:
        cp_root = _kb_dir(ws_root) / ".ingest-checkpoints"
        store = IngestCheckpointStore(cp_root)
        merged: dict[str, dict[str, Any]] = {}
        for raw in store.list_runs():
            rid = str(raw.get("run_id") or "")
            conv_path = (cp_root / rid / "conversion.json") if rid else None
            view = _checkpoint_to_run_view(raw, conversion_path=conv_path)
            if view["run_id"]:
                merged[view["run_id"]] = view
        with self._lock:
            for run_id in list(self._runs):
                merged[run_id] = self._snapshot(run_id)
        return sorted(
            merged.values(),
            key=lambda item: str(item.get("updated_at") or item.get("started_at") or ""),
            reverse=True,
        )

    def get_run(self, ws_root: Path, run_id: str) -> dict[str, Any]:
        with self._lock:
            if run_id in self._runs:
                return self._snapshot(run_id)
        cp_root = _kb_dir(ws_root) / ".ingest-checkpoints"
        store = IngestCheckpointStore(cp_root)
        raw = store.load_state(run_id)
        if raw is None:
            raise Missing(f"Unknown PDF ingest run: {run_id}")
        return _checkpoint_to_run_view(raw, conversion_path=cp_root / run_id / "conversion.json")

    def cancel(self, run_id: str) -> dict[str, Any]:
        with self._lock:
            if run_id not in self._runs:
                raise Missing(f"No active PDF ingest run with id: {run_id}")
            flag = self._cancel_flags.get(run_id)
            if flag is not None:
                flag.set()
            handle = self._handles.get(run_id)
            if handle is not None:
                handle.cancel()
            return self._snapshot(run_id)

    def clear(self) -> None:
        self.shutdown()
        with self._lock:
            self._runs.clear()
            self._threads.clear()

    def shutdown(self) -> None:
        with self._lock:
            for flag in self._cancel_flags.values():
                flag.set()
            for handle in self._handles.values():
                handle.cancel()
            threads = list(self._threads.values())
        for thread in threads:
            if thread.is_alive():
                thread.join(timeout=2.0)


def check_docling(
    *, docling_url: str = DEFAULT_DOCLING_URL, transport: Any = None
) -> dict[str, Any]:
    config = DoclingServeConfig(base_url=docling_url, timeout_seconds=5.0)
    with DoclingServeClient(config, transport=transport) as docling:
        available = docling.is_available()
    return {"url": config.base_url, "available": available}


def sync_index(
    w: Workbench,
    *,
    force_rebuild: bool = False,
    retire_previous: bool = True,
    embedding_provider_id: str | None = None,
    embedding_dimension: int | None = None,
    consent: bool = False,
) -> dict[str, Any]:
    if not _rag_available():
        raise ValueError(
            "LanceDB hybrid indexing requires the optional extra: uv sync --extra indexed"
        )
    meta = _load_meta(w.root)
    ontology = _load_active_ontology(w.root, meta)
    if embedding_provider_id is not None or embedding_dimension is not None:
        _, emb_cfg = large_onto.resolve_embeddings(
            w,
            meta,
            rag_available=True,
            provider_id=embedding_provider_id,
            dimension=embedding_dimension,
            consent=consent,
        )
        meta["embedding_config"] = emb_cfg
        _save_meta(w.root, meta)
    with _open_kb(w.root, ontology, w=w, meta=meta, consent=consent) as kb:
        generation_id = kb.sync_index(force_rebuild=force_rebuild, retire_previous=retire_previous)
        sync_report = kb.last_sync
        idx = _index_summary(kb)
    return {
        "generation_id": generation_id,
        "mode": sync_report.mode if sync_report is not None else "unknown",
        "embedded": sync_report.embedded_items if sync_report is not None else 0,
        "reused": sync_report.reused_vectors if sync_report is not None else 0,
        "removed": len(sync_report.deleted_ids) if sync_report is not None else 0,
        "total": sync_report.written_rows if sync_report is not None else 0,
        "reason": sync_report.reason if sync_report is not None else "",
        "index": idx,
    }


def prune_indexes(w: Workbench) -> dict[str, Any]:
    if not _rag_available():
        raise ValueError(
            "LanceDB hybrid indexing requires the optional extra: uv sync --extra indexed"
        )
    meta = _load_meta(w.root)
    ontology = _load_active_ontology(w.root, meta)
    with _open_kb(w.root, ontology, w=w, meta=meta) as kb:
        report = kb.prune_retired_indexes()
        idx = _index_summary(kb)
    return {
        "pruned_generations": list(report.pruned_generations),
        "reclaimed_bytes": report.reclaimed_bytes,
        "orphaned_temp_dirs": report.orphaned_temp_dirs,
        "skipped_active": list(report.skipped_active),
        "index": idx,
    }


def retrieve(
    w: Workbench | Path,
    *,
    query: str,
    mode: str = "graph",
    filters: Mapping[str, Any] | None = None,
    entity_types: list[str] | None = None,
    reasoning: bool = False,
    max_tokens: int = 1200,
    top_k: int = 8,
    include_ontology: bool = False,
    ontology_top_k: int = 6,
) -> dict[str, Any]:
    root = w.root if isinstance(w, Workbench) else Path(w)
    wb = w if isinstance(w, Workbench) else None
    meta = _load_meta(root)
    ontology = _load_active_ontology(root, meta)
    ontology_hits_out: list[dict[str, Any]] = []
    tbox_receipt_fp: str | None = None
    query_embedding_calls: int | None = None

    with _open_kb(root, ontology, w=wb, meta=meta) as kb:
        tbox_ready = include_ontology and kb.ontology_index() is not None
        if tbox_ready and mode in ("hybrid", "lexical", "vector"):
            unified = kb.search_service().search_context(
                query,
                mode=mode,  # type: ignore[arg-type]
                top_k_ontology=ontology_top_k,
                top_k_graph=top_k,
                entity_types=entity_types or None,
                filters=dict(filters) if filters else None,
                reasoning=reasoning,
                max_tokens=max_tokens,
            )
            answer = unified.graph_context
            assert answer is not None
            ontology_hits_out = [h.to_dict() for h in unified.ontology_hits]
            tbox_receipt_fp = (
                unified.tbox_receipt.fingerprint if unified.tbox_receipt is not None else None
            )
            query_embedding_calls = unified.query_embedding_calls
        else:
            answer = kb.retrieve(
                query,
                mode=mode,  # type: ignore[arg-type]
                filters=dict(filters) if filters else None,
                entity_types=entity_types or None,
                reasoning=reasoning,
                max_tokens=max_tokens,
                top_k=top_k,
            )
            if include_ontology and ontology is not None:
                if kb.ontology_index() is not None:
                    ont_hits, _, receipt = kb.search_service().search_ontology(
                        query,
                        top_k=ontology_top_k,
                        mode="lexical" if mode == "graph" else mode,  # type: ignore[arg-type]
                    )
                    ontology_hits_out = [h.to_dict() for h in ont_hits]
                    tbox_receipt_fp = receipt.fingerprint
                else:
                    ontology_hits_out = large_onto._fallback_tbox_search(
                        ontology, query, top_k=ontology_top_k, kind=None, branch=None
                    )
    return {
        "markdown": answer.to_markdown(),
        "context": answer.to_dict(),
        "ontology_hits": ontology_hits_out,
        "tbox_receipt_fingerprint": tbox_receipt_fp,
        "query_embedding_calls": query_embedding_calls,
    }


def run_cypher(w: Workbench | Path, *, query: str) -> dict[str, Any]:
    root = w.root if isinstance(w, Workbench) else Path(w)
    meta = _load_meta(root)
    ontology = _load_active_ontology(root, meta)
    with _open_kb(root, ontology, meta=meta) as kb:
        result = kb.cypher(query)
        rows = list(result)
    return {
        "columns": list(result.columns),
        "rows": rows,
        "count": len(rows),
    }


def reset_simple_kb(root: Path) -> dict[str, Any]:
    target = _kb_dir(root)
    if target.exists():
        shutil.rmtree(target)
    onto_target = large_onto.ontologies_dir(root)
    if onto_target.exists():
        shutil.rmtree(onto_target)
    _meta_path(root).unlink(missing_ok=True)
    (root / "simple-agent-cache.json").unlink(missing_ok=True)
    return {"reset": True}
