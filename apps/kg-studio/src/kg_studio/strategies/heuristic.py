"""Deterministic offline baseline: lexical mentions plus cue-based relations.

This is a studio demonstration strategy, not a semantic model. It favours
transparent, reproducible output over recall so the UI and the library's
validation boundary can be exercised without model credentials or downloads.
"""

from __future__ import annotations

import re
from typing import Any

from synirmos.core.extraction import (
    EntityCandidate,
    ExtractionCandidates,
    ExtractionOperation,
    RelationCandidate,
)
from synirmos.extraction.schema import ExtractionSchema

from ..models import ClassSpec, PredicateSpec, local_name
from ..neutral import artifact, evidence_span
from .base import ProposalOutcome, descriptor

_CATEGORY_VOCABULARY: dict[str, set[str]] = {
    "person": {
        "person",
        "people",
        "researcher",
        "author",
        "founder",
        "ceo",
        "cto",
        "engineer",
        "scientist",
        "lawyer",
        "judge",
        "employee",
        "witness",
        "speaker",
        "professor",
        "doctor",
        "manager",
        "director",
        "officer",
        "analyst",
        "editor",
        "reporter",
        "journalist",
        "party",
        "signatory",
        "signer",
        "contact",
        "attendee",
        "participant",
    },
    "organization": {
        "organization",
        "organisation",
        "org",
        "company",
        "institution",
        "agency",
        "university",
        "team",
        "lab",
        "labs",
        "group",
        "department",
        "ministry",
        "council",
        "committee",
        "court",
        "firm",
        "vendor",
        "supplier",
        "partner",
        "bank",
        "school",
        "foundation",
        "consortium",
    },
    "location": {
        "location",
        "place",
        "city",
        "town",
        "country",
        "region",
        "state",
        "province",
        "jurisdiction",
        "address",
        "campus",
        "office",
        "headquarters",
        "site",
        "building",
        "district",
        "county",
        "area",
        "venue",
    },
    "date": {"date", "time", "deadline", "day", "month", "year", "period", "effective", "expiry"},
    "event": {
        "event",
        "meeting",
        "conference",
        "summit",
        "hearing",
        "trial",
        "launch",
        "workshop",
        "ceremony",
        "festival",
        "election",
    },
    "publication": {
        "publication",
        "paper",
        "report",
        "book",
        "article",
        "survey",
        "study",
        "journal",
        "preprint",
        "thesis",
    },
    "dataset": {
        "dataset",
        "data",
        "corpus",
        "table",
        "registry",
        "benchmark",
    },
    "product": {
        "product",
        "platform",
        "system",
        "tool",
        "model",
        "software",
        "project",
        "initiative",
        "program",
        "plan",
    },
    "feature": {
        "feature",
        "search",
        "ingest",
        "router",
        "service",
        "bridge",
        "vector",
        "metadata",
        "reranking",
        "ranking",
        "kafka",
        "index",
    },
    "number": {
        "metric",
        "amount",
        "monetary",
        "price",
        "cost",
        "budget",
        "revenue",
        "salary",
        "fee",
        "rate",
        "percentage",
        "count",
        "number",
        "total",
        "latency",
        "throughput",
        "active",
        "weekly",
        "teams",
        "query",
    },
    "method": {
        "method",
        "approach",
        "technique",
        "algorithm",
        "process",
        "sampling",
        "transect",
        "density",
        "index",
    },
    "work": {
        "work",
        "publication",
        "paper",
        "report",
        "book",
        "article",
        "survey",
        "study",
        "product",
        "feature",
        "platform",
        "system",
        "tool",
        "model",
        "dataset",
        "data",
        "agreement",
        "contract",
        "policy",
        "act",
        "regulation",
        "standard",
        "framework",
        "project",
        "initiative",
        "program",
        "plan",
    },
    "abstract": {
        "concept",
        "method",
        "approach",
        "technique",
        "algorithm",
        "process",
        "obligation",
        "term",
        "topic",
        "theme",
        "requirement",
        "risk",
        "goal",
        "objective",
        "strategy",
        "metric",
        "index",
        "sampling",
    },
}

_CONTEXT_CUES: dict[str, set[str]] = {
    "person": {
        "said",
        "says",
        "told",
        "joined",
        "joins",
        "leads",
        "led",
        "founded",
        "hired",
        "appointed",
        "wrote",
        "authored",
        "works",
        "working",
        "based",
        "dr",
        "mr",
        "ms",
        "professor",
    },
    "organization": {
        "inc",
        "ltd",
        "llc",
        "corp",
        "corporation",
        "gmbh",
        "university",
        "institute",
        "labs",
        "foundation",
        "department",
        "ministry",
        "company",
        "group",
        "partners",
        "team",
    },
    "location": {
        "based",
        "located",
        "headquartered",
        "office",
        "city",
        "near",
        "from",
        "in",
        "at",
        "region",
    },
    "publication": {"published", "authored", "wrote", "report", "paper", "survey", "study"},
    "dataset": {"uses", "used", "using", "dataset", "data", "method"},
    "product": {"owns", "owned", "provides", "platform", "product", "lead"},
    "feature": {"includes", "features", "offers", "provides", "feature", "uses", "using"},
    "method": {"uses", "used", "using", "method", "approach"},
    "number": {"measured", "tracked", "reached", "percent"},
    "work": {
        "report",
        "paper",
        "agreement",
        "contract",
        "act",
        "policy",
        "product",
        "platform",
        "system",
        "model",
        "dataset",
        "project",
        "published",
        "released",
        "signed",
    },
    "event": {
        "conference",
        "summit",
        "meeting",
        "hearing",
        "launch",
        "workshop",
        "held",
        "attended",
    },
    "date": {"on", "by", "until", "before", "after", "effective"},
    "abstract": set(),
}

_MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"
_DATE_RE = re.compile(
    rf"\b(?:\d{{4}}-\d{{2}}-\d{{2}}|\d{{1,2}}\s+(?:{_MONTHS})\s+\d{{4}}"
    rf"|(?:{_MONTHS})\s+\d{{1,2}},\s+\d{{4}}|(?:{_MONTHS})\s+(?:19|20)\d{{2}}|(?:19|20)\d{{2}})\b"
)
_MONEY_RE = re.compile(
    r"(?:[$€£]|(?:USD|EUR|GBP)\s?)\s?\d[\d,]*(?:\.\d+)?(?:\s?(?:thousand|million|billion|k|m|bn))?",
    re.IGNORECASE,
)
_CAPITAL_TOKEN = r"[A-Z][A-Za-z0-9&'\-]*"
_CAPITAL_CONNECTOR = r"(?:of|the|for|de|del|van|von|da|di|la|le)"
# A capitalised token, then any number of (optional connector + capital token)
# pairs. Horizontal whitespace only: a newline ends a phrase, and a trailing
# connector without a following capital token is not consumed ("Berlin and"
# stays "Berlin").
_CAPITAL_RE = re.compile(
    rf"\b{_CAPITAL_TOKEN}(?:(?:[ \t]+{_CAPITAL_CONNECTOR})?[ \t]+{_CAPITAL_TOKEN})*\.?"
)
_QUOTE_RE = re.compile(r"[“\"]([^\"”\n]{3,80})[”\"]")
_LEADING_STOPWORDS = {
    "the",
    "a",
    "an",
    "this",
    "that",
    "these",
    "those",
    "its",
    "their",
    "our",
    "his",
    "her",
    "in",
    "on",
    "at",
    "by",
    "for",
    "from",
    "with",
    "during",
    "after",
    "before",
    "under",
    "over",
    "when",
    "while",
    "if",
    "it",
    "we",
    "they",
    "he",
    "she",
    "both",
    "each",
    "all",
    "some",
    "most",
    "many",
    "according",
    "as",
    "because",
    "however",
}
_SINGLE_STOPWORDS = _LEADING_STOPWORDS | {
    "company",
    "group",
    "team",
    "report",
    "project",
    "meeting",
    "agreement",
    "contract",
    "university",
    "institute",
    "new",
    "either",
    "neither",
    "both",
    "each",
    "every",
    "any",
    "other",
    "same",
    "such",
    "one",
    "two",
    "three",
    "first",
    "second",
    "third",
    "former",
    "latter",
}
_ORG_SUFFIXES = {
    "inc",
    "inc.",
    "ltd",
    "ltd.",
    "llc",
    "corp",
    "corp.",
    "corporation",
    "gmbh",
    "plc",
    "university",
    "institute",
    "labs",
    "foundation",
    "partners",
    "group",
    "holdings",
}
_QUOTED_TYPES = {
    "work",
    "event",
    "abstract",
    "publication",
    "dataset",
    "product",
    "feature",
    "method",
}
# A capitalised phrase containing one of these words is very unlikely to be a
# person's name. The baseline uses this to reject false positives such as
# "Kelp Canopy Survey" instead of assuming every multi-word phrase is a person.
_NON_PERSON_WORDS: set[str] = (
    _ORG_SUFFIXES
    | _CATEGORY_VOCABULARY["organization"]
    | _CATEGORY_VOCABULARY["location"]
    | _CATEGORY_VOCABULARY["date"]
    | _CATEGORY_VOCABULARY["event"]
    | _CATEGORY_VOCABULARY["work"]
    | _CATEGORY_VOCABULARY["publication"]
    | _CATEGORY_VOCABULARY["dataset"]
    | _CATEGORY_VOCABULARY["product"]
    | _CATEGORY_VOCABULARY["feature"]
    | _CATEGORY_VOCABULARY["number"]
    | _CATEGORY_VOCABULARY["method"]
    | _CATEGORY_VOCABULARY["abstract"]
)

_CUE_SYNONYMS: dict[str, list[str]] = {
    "works for": ["works for", "worked for", "works at", "worked at", "employed by", "joins"],
    "located in": ["located in", "based in", "headquartered in", "situated in"],
    "part of": ["part of", "division of", "subsidiary of", "belongs to"],
    "affiliated with": ["affiliated with", "joined", "at the"],
    "authored": ["authored", "wrote", "published", "co-authored"],
    "uses": ["uses", "used", "using", "adopts", "adopted"],
    "owns": ["owns", "owned by", "acquired", "acquired by"],
    "has feature": ["includes", "features", "offers", "provides"],
    "targets": ["targets", "aimed at", "focuses on", "serves"],
    "measured by": ["measured by", "measured in", "tracked by"],
    "party to": ["party to", "entered into", "signed"],
    "governed by": ["governed by", "subject to", "under the laws of"],
    "effective on": ["effective on", "effective as of", "commences on"],
    "owes": ["owes", "shall pay", "payable to"],
}

_DEFAULT_FIELDS = [
    {
        "key": "min_characters",
        "label": "Minimum mention length",
        "type": "slider",
        "default": 3,
        "min": 2,
        "max": 12,
        "step": 1,
        "integer": True,
        "help": "Shorter capitalised tokens are ignored.",
    },
    {
        "key": "max_mentions",
        "label": "Mention budget",
        "type": "number",
        "default": 120,
        "min": 10,
        "max": 400,
        "step": 10,
        "integer": True,
        "help": "Hard cap applied before relations are derived.",
    },
    {
        "key": "relation_mode",
        "label": "Relation mode",
        "type": "select",
        "default": "cue",
        "options": [
            {"value": "cue", "label": "Cue phrases"},
            {"value": "proximity", "label": "Nearest neighbours"},
        ],
        "help": "Cue phrases are conservative; proximity is broader and noisier.",
    },
    {
        "key": "relation_window",
        "label": "Relation window (characters)",
        "type": "slider",
        "default": 180,
        "min": 40,
        "max": 600,
        "step": 10,
        "integer": True,
        "help": "Maximum distance between a cue and its endpoints.",
    },
    {
        "key": "include_quoted",
        "label": "Include quoted titles",
        "type": "boolean",
        "default": True,
        "help": "Treat quoted phrases as work-like mentions.",
        "advanced": True,
    },
    {
        "key": "include_dates",
        "label": "Include dates and amounts",
        "type": "boolean",
        "default": True,
        "help": "Recognise explicit dates and monetary amounts.",
        "advanced": True,
    },
    {
        "key": "max_evidence",
        "label": "Evidence spans per entity",
        "type": "slider",
        "default": 6,
        "min": 1,
        "max": 12,
        "step": 1,
        "integer": True,
        "advanced": True,
    },
]


def descriptor_for() -> dict[str, Any]:
    return descriptor(
        strategy_id="heuristic",
        name="Lexical baseline",
        kind="ner",
        status="ready",
        summary="Offline, deterministic mentions and cue-based relations.",
        details=[
            "Capitalised spans, dates, amounts and quoted titles with class hints.",
            "Relations come from predicate cue phrases or nearest-neighbour pairing.",
            "No model, network or GPU; useful for a reproducible baseline.",
        ],
        fields=_DEFAULT_FIELDS,
        capabilities={"relations": True, "confidence": True, "offline": True},
        tag="offline",
    )


def _category_for(spec: ClassSpec) -> str:
    text = f"{spec.name or ''} {local_name(spec.id)}".casefold()
    tokens = set(re.findall(r"[a-z]+", text.replace("_", " ")))
    best = "abstract"
    best_hits = 0
    for category, vocabulary in _CATEGORY_VOCABULARY.items():
        hits = len(tokens & vocabulary)
        if hits > best_hits:
            best, best_hits = category, hits
    return best


def _strip_leading(text: str) -> tuple[int, str]:
    """Remove leading article/preposition tokens from a capitalised span."""

    offset = 0
    remaining = text
    while True:
        match = re.match(r"([A-Za-z][A-Za-z'’.\-]*)\s+", remaining)
        if not match:
            break
        word = match.group(1)
        if word.casefold() in _LEADING_STOPWORDS and remaining[match.end() :].strip():
            offset += match.end()
            remaining = remaining[match.end() :]
            continue
        break
    return offset, remaining.strip()


def _window(text: str, start: int, end: int, radius: int = 90) -> str:
    return text[max(0, start - radius) : min(len(text), end + radius)].casefold()


def _heading_spans(text: str) -> list[tuple[int, int, int, int, str, int]]:
    """Offsets of Markdown heading lines and their stripped content.

    Headings are structural labels, not prose. Only a level-1 heading is a
    plausible document title; section labels such as "Background" or
    "Current work" must never become entities.
    """

    spans: list[tuple[int, int, int, int, str, int]] = []
    offset = 0
    for raw_line in text.splitlines(keepends=True):
        line = raw_line.rstrip("\r\n")
        stripped = line.lstrip()
        if stripped.startswith("#"):
            hashes = len(stripped) - len(stripped.lstrip("#"))
            content = stripped[hashes:].strip().strip("#").strip()
            if content:
                content_start = offset + (len(line) - len(stripped)) + hashes
                while content_start < offset + len(line) and text[content_start].isspace():
                    content_start += 1
                spans.append(
                    (
                        offset,
                        offset + len(line),
                        content_start,
                        content_start + len(content),
                        content,
                        hashes,
                    )
                )
        offset += len(raw_line)
    return spans


def _predicate_cues(predicate: PredicateSpec) -> list[str]:
    base = (predicate.name or local_name(predicate.id).replace("_", " ")).strip().casefold()
    cues = {base}
    cues.update(_CUE_SYNONYMS.get(base, ()))
    normalized = re.sub(r"[_\-]+", " ", local_name(predicate.id).casefold())
    cues.add(normalized)
    cues.update(_CUE_SYNONYMS.get(normalized, ()))
    return sorted((cue for cue in cues if len(cue) >= 4), key=lambda item: (-len(item), item))


class HeuristicExtractor:
    name = "heuristic"
    version = "1"

    def __init__(
        self,
        schema: ExtractionSchema,
        classes: list[ClassSpec],
        predicates: list[PredicateSpec],
        config: dict[str, Any],
    ) -> None:
        self._schema = schema
        self._classes = classes
        self._predicates = predicates
        self._config = config
        self._categories = {item.id: _category_for(item) for item in classes}
        self.outcome = ProposalOutcome()

    # -- identity -----------------------------------------------------------

    @property
    def task_spec(self):
        return artifact("heuristic/task", config={"config": self._config})

    @property
    def model_spec(self):
        return artifact("heuristic/model", version=self.version)

    @property
    def prompt_spec(self):
        return artifact("heuristic/no-prompt")

    @property
    def tools_spec(self):
        return artifact("heuristic/no-tools")

    # -- extraction ---------------------------------------------------------

    def propose(self, operation: ExtractionOperation, *, run_id: str) -> ExtractionCandidates:
        text = operation.subject.text
        self.outcome = ProposalOutcome()
        mentions = self._detect_mentions(text)
        max_mentions = int(self._config.get("max_mentions", 120))
        if len(mentions) > max_mentions:
            self.outcome.warnings.append(
                f"mention budget reached: kept {max_mentions} of {len(mentions)} candidates"
            )
            mentions = mentions[:max_mentions]
        grouped: dict[tuple[str, str], dict[str, Any]] = {}
        for mention in mentions:
            key = (mention["class_id"], mention["name"])
            entry = grouped.setdefault(
                key,
                {"class_id": mention["class_id"], "name": mention["name"], "spans": []},
            )
            entry["spans"].append((mention["start"], mention["end"]))
            entry["confidence"] = max(entry.get("confidence", 0.0), mention["confidence"])
        ordered = sorted(grouped.items(), key=lambda item: (item[0][0], item[0][1]))
        max_evidence = int(self._config.get("max_evidence", 6))
        entities: list[EntityCandidate] = []
        local_by_group: dict[tuple[str, str], str] = {}
        for index, ((class_id, name), entry) in enumerate(ordered):
            local_key = f"e{index}"
            local_by_group[(class_id, name)] = local_key
            spans = sorted(set(entry["spans"]))[:max_evidence]
            entities.append(
                EntityCandidate(
                    operation_id=operation.operation_id,
                    local_key=local_key,
                    name=name,
                    class_id=class_id,
                    evidence=tuple(evidence_span(operation, start, end) for start, end in spans),
                )
            )
            self.outcome.confidence[f"entity:{local_key}"] = round(
                float(entry.get("confidence", 0.5)), 3
            )
        relations = self._detect_relations(operation, text, mentions, local_by_group)
        self.outcome.diagnostics.update(
            {
                "mentions_detected": len(mentions),
                "entity_groups": len(entities),
                "relations_detected": len(relations),
                "classes_used": sorted({item.class_id for item in entities}),
                "predicates_used": sorted({item.predicate_id for item in relations}),
            }
        )
        return ExtractionCandidates(
            operation=operation,
            run_id=run_id,
            entities=tuple(entities),
            relations=tuple(relations),
        )

    # -- mention detection --------------------------------------------------

    def _detect_mentions(self, text: str) -> list[dict[str, Any]]:
        minimum = int(self._config.get("min_characters", 3))
        include_dates = bool(self._config.get("include_dates", True))
        include_quoted = bool(self._config.get("include_quoted", True))
        # Wrapped prose joins a capitalised phrase across a single newline
        # ("Lumen Cloud Services\nLtd"). Replacing single newlines with a space
        # is length-preserving, so offsets still address the original text while
        # names and patterns see the joined phrase.
        normalized = re.sub(r"(?<!\n)\n(?!\n)", " ", text)
        headings = _heading_spans(text)
        candidates: list[dict[str, Any]] = []
        for match in _CAPITAL_RE.finditer(normalized):
            raw = match.group(0)
            offset, name = _strip_leading(raw)
            name = re.sub(r"\s+", " ", name).strip(" .,;:!?()[]")
            if len(name) < minimum:
                continue
            if name.casefold() in _SINGLE_STOPWORDS and len(name.split()) == 1:
                continue
            if not re.search(r"[A-Z]", name):
                continue
            start = match.start() + offset
            end = start + len(name)
            heading = next(
                (item for item in headings if item[0] <= start < item[1]),
                None,
            )
            if heading is not None:
                _, _, content_start, content_end, content, level = heading
                # Only a level-1 title is a plausible entity; section labels
                # such as "Background" or fragments like "Current" in
                # "## Current work" are structural, not mentions.
                if level != 1:
                    continue
                if not (content_start <= start and end <= content_end) or name != content:
                    continue
            candidates.append(
                {
                    "start": start,
                    "end": end,
                    "name": name,
                    "kind": "caps",
                    "heading": heading is not None,
                }
            )
        if include_dates:
            for regex, kind in ((_DATE_RE, "date"), (_MONEY_RE, "number")):
                for match in regex.finditer(normalized):
                    candidates.append(
                        {
                            "start": match.start(),
                            "end": match.end(),
                            "name": re.sub(r"\s+", " ", match.group(0)).strip(),
                            "kind": kind,
                        }
                    )
        if include_quoted:
            for match in _QUOTE_RE.finditer(normalized):
                candidates.append(
                    {
                        "start": match.start(1),
                        "end": match.end(1),
                        "name": re.sub(r"\s+", " ", match.group(1)).strip(),
                        "kind": "quoted",
                    }
                )
        candidates.sort(key=lambda item: (item["start"], -(item["end"] - item["start"])))
        chosen: list[dict[str, Any]] = []
        last_end = -1
        for candidate in candidates:
            if candidate["start"] < last_end:
                continue
            if candidate["end"] <= candidate["start"]:
                continue
            chosen.append(candidate)
            last_end = candidate["end"]
        for mention in chosen:
            classified = self._classify(normalized, mention)
            if classified is None:
                continue
            mention["class_id"], mention["confidence"] = classified
        return [mention for mention in chosen if "class_id" in mention]

    def _classify(self, text: str, mention: dict[str, Any]) -> tuple[str, float] | None:
        name = mention["name"]
        start, end = mention["start"], mention["end"]
        # A tight window keeps distant verbs from mislabelling a mention, while
        # the immediately preceding/following words carry grammatical signals
        # such as "in Berlin" or "the Atlas project".
        context = _window(text, start, end, radius=60)
        tokens = set(re.findall(r"[a-z]+", context))
        prev_window = text[max(0, start - 48) : start]
        prev_match = None
        for _prev_match in re.finditer(r"[A-Za-z]+", prev_window):
            prev_match = _prev_match
        if prev_match is None:
            previous = ""
        else:
            prev_end = max(0, start - 48) + prev_match.end()
            # A type noun across a sentence boundary ("dataset. Jonas") does
            # not modify the mention; only an adjacent phrase does.
            previous = (
                "" if re.search(r"[.!?]", text[prev_end:start]) else prev_match.group(0).casefold()
            )
        next_window = text[end : end + 32]
        next_match = next(re.finditer(r"[A-Za-z]+", next_window), None)
        if next_match is None:
            next_word = ""
        else:
            next_start = end + next_match.start()
            next_word = (
                "" if re.search(r"[.!?]", text[end:next_start]) else next_match.group(0).casefold()
            )
        preceding = re.findall(r"[A-Za-z]+", prev_window.casefold())
        words = set(re.findall(r"[a-z]+", name.casefold()))
        kind = mention["kind"]
        multi_word = len(name.split()) >= 2
        has_org_suffix = bool(words & _ORG_SUFFIXES)
        best_class = self._classes[0]
        best_score = float("-inf")
        strong = False
        for spec in self._classes:
            category = self._categories[spec.id]
            score = 0.0
            # Strongest: the mention kind only fits one vocabulary category.
            if kind == "date" and category == "date":
                score += 8
                strong = True
            if kind == "number" and category == "number":
                score += 8
                strong = True
            if kind == "quoted" and category in _QUOTED_TYPES:
                score += 4
                strong = True
            # Direct name evidence beats surrounding prose.
            if words & _CATEGORY_VOCABULARY.get(category, set()):
                score += 5
                strong = True
            if category == "organization" and has_org_suffix:
                score += 7
                strong = True
            # Grammatical position: a noun after a locative preposition is a
            # place; a title before a capitalised name marks a person.
            if (
                kind == "caps"
                and category == "location"
                and previous
                in {
                    "in",
                    "at",
                    "near",
                    "from",
                    "to",
                    "across",
                    "outside",
                    "inside",
                    "into",
                }
            ):
                score += 3
                strong = True
            if (
                kind == "caps"
                and category == "person"
                and previous
                in {
                    "dr",
                    "mr",
                    "mrs",
                    "ms",
                    "prof",
                    "professor",
                    "sir",
                    "dame",
                }
            ):
                score += 5
                strong = True
            if (
                kind == "caps"
                and category == "person"
                and multi_word
                and not has_org_suffix
                and not (words & _NON_PERSON_WORDS)
            ):
                score += 2
                strong = True
            # A following noun classifies the mention it modifies ("Atlas
            # project", "Berlin office") without needing a semantic model.
            # A preceding type noun does the same ("feature Streaming Ingest",
            # "method Transect Sampling").
            if next_word and next_word in _CATEGORY_VOCABULARY.get(category, set()):
                score += 4
                strong = True
            if previous and previous in _CATEGORY_VOCABULARY.get(category, set()):
                score += 4
                strong = True
            # Background cues are weak and capped so they break ties only.
            score += min(2, len(tokens & _CONTEXT_CUES.get(category, set())))
            if category == "person" and tokens & {"said", "says", "told", "wrote", "joined"}:
                score += 2
            # Locative participles only count when they immediately precede the
            # mention; a "located" in the previous sentence is not evidence
            # that the following name is a place.
            if category == "location" and set(preceding) & {"based", "located", "headquartered"}:
                score += 2
            if score > best_score:
                best_class, best_score = spec, score
        # A lone capitalised token with no vocabulary, suffix or grammatical
        # signal is more likely noise (a heading word, a list item) than an
        # entity; the baseline prefers precision over recall.
        if kind == "caps" and not strong:
            return None
        if best_score <= 0:
            best_class = self._fallback_class(kind)
        confidence = min(0.95, 0.5 + max(0.0, best_score) * 0.06)
        return best_class.id, round(confidence, 3)

    def _fallback_class(self, kind: str) -> ClassSpec:
        preferred = {"date": "date", "number": "number", "quoted": "work"}.get(kind, "abstract")
        for spec in self._classes:
            if self._categories[spec.id] == preferred:
                return spec
        return self._classes[0]

    # -- relation detection -------------------------------------------------

    def _detect_relations(
        self,
        operation: ExtractionOperation,
        text: str,
        mentions: list[dict[str, Any]],
        local_by_group: dict[tuple[str, str], str],
    ) -> list[RelationCandidate]:
        window = int(self._config.get("relation_window", 180))
        mode = str(self._config.get("relation_mode", "cue"))
        occurrences: list[dict[str, Any]] = []
        for mention in mentions:
            occurrences.append(
                {
                    **mention,
                    "local_key": local_by_group[(mention["class_id"], mention["name"])],
                }
            )
        results: dict[tuple[str, str, str], tuple[RelationCandidate, float]] = {}
        if mode == "proximity":
            for left, right in zip(occurrences, occurrences[1:], strict=False):
                if right["start"] - left["end"] > window:
                    continue
                predicate = self._predicate_for(left["class_id"], right["class_id"])
                if predicate is None:
                    continue
                self._record_relation(
                    operation, text, predicate, left, right, left["start"], right["end"], results
                )
        else:
            for predicate in self._predicates:
                for cue in _predicate_cues(predicate):
                    for match in re.finditer(
                        rf"(?<![A-Za-z]){re.escape(cue)}(?![A-Za-z])", text, re.IGNORECASE
                    ):
                        cue_start, cue_end = match.start(), match.end()
                        left = self._nearest(occurrences, cue_start, before=True, window=window)
                        right = self._nearest(occurrences, cue_end, before=False, window=window)
                        if left is None or right is None or left is right:
                            continue
                        if left["local_key"] == right["local_key"]:
                            continue
                        if not self._allowed(predicate, left["class_id"], right["class_id"]):
                            continue
                        self._record_relation(
                            operation, text, predicate, left, right, cue_start, cue_end, results
                        )
        for relation, confidence in results.values():
            self.outcome.confidence[f"relation:{relation.local_key}"] = confidence
        return [item[0] for item in results.values()]

    @staticmethod
    def _nearest(
        occurrences: list[dict[str, Any]], position: int, *, before: bool, window: int
    ) -> dict[str, Any] | None:
        if before:
            best = None
            for item in occurrences:
                if item["end"] <= position and position - item["end"] <= window:
                    if best is None or item["end"] > best["end"]:
                        best = item
            return best
        best = None
        for item in occurrences:
            if item["start"] >= position and item["start"] - position <= window:
                if best is None or item["start"] < best["start"]:
                    best = item
        return best

    def _predicate_for(self, subject_class: str, object_class: str) -> PredicateSpec | None:
        for predicate in self._predicates:
            if self._allowed(predicate, subject_class, object_class):
                return predicate
        return None

    @staticmethod
    def _allowed(predicate: PredicateSpec, subject_class: str, object_class: str) -> bool:
        if predicate.subject_classes and subject_class not in predicate.subject_classes:
            return False
        if predicate.object_classes and object_class not in predicate.object_classes:
            return False
        return True

    def _record_relation(
        self,
        operation: ExtractionOperation,
        text: str,
        predicate: PredicateSpec,
        left: dict[str, Any],
        right: dict[str, Any],
        cue_start: int,
        cue_end: int,
        results: dict[tuple[str, str, str], tuple[RelationCandidate, float]],
    ) -> None:
        key = (left["local_key"], predicate.id, right["local_key"])
        if key in results:
            return
        quote_start = max(0, min(left["start"], cue_start) - 20)
        quote_end = min(len(text), max(right["end"], cue_end) + 20)
        index = len(results)
        candidate = RelationCandidate(
            operation_id=operation.operation_id,
            local_key=f"r{index}",
            subject_key=left["local_key"],
            predicate_id=predicate.id,
            object_key=right["local_key"],
            evidence=(evidence_span(operation, quote_start, quote_end),),
        )
        results[key] = (candidate, round(min(left["confidence"], right["confidence"]), 3))


def fields_for() -> list[dict[str, Any]]:
    """Form descriptors shared by the catalog endpoint and config coercion."""

    return _DEFAULT_FIELDS
