"""Conservative canonical resolution; qualified mentions decide, names only suggest.

Breaking v2: entity identity derives from caller-qualified mention IDs, never
from class plus normalized display name. Two different qualified mentions with
the same spelling are distinct entities until an explicit reviewed merge decides
otherwise. Name overlap is a review candidate signal via ``candidates()``, not
an automatic merge. Merges are pointer-based: absorbed mentions keep their home
entity and follow its merge pointer, so variants observed while merged stay with
their home mention and cannot leak into the survivor on unmerge.
"""

from __future__ import annotations

from ..core.contracts import contract_id
from ..core.extraction import ReviewDecision
from ..core.graph import ApprovalStatus


def normalize(name: str) -> str:
    """Normalized display form for candidate lookup only; never entity identity."""

    if not isinstance(name, str) or not name.strip():
        raise ValueError("resolution names must be nonblank strings")
    return " ".join(name.strip().lower().split())


def _mention_id(mention_id: str) -> str:
    if not isinstance(mention_id, str) or not mention_id.strip() or len(mention_id) > 1024:
        raise ValueError("mention IDs must be nonblank strings up to 1024 characters")
    if ":" not in mention_id:
        raise ValueError("mention IDs must be source/domain-qualified (contain ':')")
    return mention_id


def _class_id(class_id: str) -> str:
    if not isinstance(class_id, str) or not class_id.strip() or len(class_id) > 1024:
        raise ValueError("class IDs must be nonblank strings up to 1024 characters")
    return class_id


class ResolutionMap:
    """Qualified-mention resolution with explicit reviewed merges.

    ``resolve(mention_id, class_id, name)`` is stable per qualified mention:
    the same mention ID always returns the same current canonical entity (after
    following active merge pointers). A new mention ID always creates a distinct
    entity, even when its normalized name matches another entity. Use
    ``candidates()`` to stage ambiguous name matches for human review; never
    auto-merge them.
    """

    def __init__(self) -> None:
        self._mentions: dict[str, str] = {}
        self._entities: dict[str, dict] = {}
        self._name_index: dict[tuple[str, str], set[str]] = {}
        self._merges: list[dict] = []

    def resolve(self, mention_id: str, class_id: str, name: str) -> tuple[str, bool]:
        mention = _mention_id(mention_id)
        cls = _class_id(class_id)
        if not isinstance(name, str) or not name.strip() or len(name) > 1024:
            raise ValueError("resolution names must be nonblank strings up to 1024 characters")
        if mention in self._mentions:
            home = self._mentions[mention]
            state = self._entities[home]
            if state.get("class_id") != cls:
                raise ValueError(
                    "mention ID reused with a different class; use a distinct qualified ID"
                )
            if name not in state["aliases"]:
                state["aliases"].add(name)
                self._name_index.setdefault((cls, normalize(name)), set()).add(home)
            return self._current(home), False
        entity_id = contract_id("entity", mention)
        if entity_id in self._entities:
            raise ValueError(
                "mention ID collides with an existing entity; use a distinct qualified ID"
            )
        self._entities[entity_id] = {"class_id": cls, "canonical": name, "aliases": {name}}
        self._mentions[mention] = entity_id
        self._name_index.setdefault((cls, normalize(name)), set()).add(entity_id)
        return entity_id, True

    def candidates(self, class_id: str, name: str) -> tuple[str, ...]:
        """All current canonical entities sharing a normalized name; review, don't merge."""

        cls = _class_id(class_id)
        norm = normalize(name)
        found = set()
        for home in self._name_index.get((cls, norm), set()):
            found.add(self._current(home))
        return tuple(sorted(found))

    def merge(self, survivor: str, absorbed: str, *, review: ReviewDecision) -> str:
        """Reviewed pointer merge; same decision replays idempotently."""

        self._require_review(review)
        if not isinstance(survivor, str) or not survivor.strip():
            raise ValueError("survivor must be a nonblank entity ID")
        if not isinstance(absorbed, str) or not absorbed.strip():
            raise ValueError("absorbed must be a nonblank entity ID")
        if survivor == absorbed:
            return survivor
        if survivor not in self._entities or absorbed not in self._entities:
            raise ValueError("merge references unknown entities")
        for record in self._merges:
            if (
                record["survivor"] == survivor
                and record["absorbed"] == absorbed
                and record["decision_id"] == review.decision_id
            ):
                return survivor
        survivor_state = self._entities[survivor]
        absorbed_state = self._entities[absorbed]
        if survivor_state.get("merged_into") is not None:
            raise ValueError("survivor is itself merged; unmerge the outer merge first")
        if absorbed_state.get("merged_into") is not None:
            raise ValueError("absorbed is already merged; unmerge it first")
        absorbed_state["merged_into"] = survivor
        self._merges.append(
            {"survivor": survivor, "absorbed": absorbed, "decision_id": review.decision_id}
        )
        return survivor

    def unmerge(self, survivor: str, absorbed: str, *, review: ReviewDecision) -> None:
        """Reverse one reviewed merge; later variants stay with their home mention."""

        self._require_review(review)
        index = None
        for i in range(len(self._merges) - 1, -1, -1):
            record = self._merges[i]
            if record["survivor"] == survivor and record["absorbed"] == absorbed:
                index = i
                break
        if index is None:
            raise ValueError("no such merge to unmerge")
        if survivor not in self._entities or absorbed not in self._entities:
            raise ValueError("merge references unknown entities")
        survivor_state = self._entities[survivor]
        absorbed_state = self._entities[absorbed]
        if survivor_state.get("merged_into") is not None:
            raise ValueError("survivor is itself merged; unmerge the outer merge first")
        if absorbed_state.get("merged_into") != survivor:
            raise ValueError("absorbed is not currently merged into this survivor")
        del absorbed_state["merged_into"]
        del self._merges[index]

    def to_state(self) -> dict:
        """Serializable snapshot for restart/replay without re-deriving identity."""

        return {
            "format": "resolution-map-v2",
            "mentions": dict(self._mentions),
            "entities": {
                entity_id: {
                    "class_id": state["class_id"],
                    "canonical": state["canonical"],
                    "aliases": sorted(state["aliases"]),
                    **(
                        {"merged_into": state["merged_into"]}
                        if state.get("merged_into") is not None
                        else {}
                    ),
                }
                for entity_id, state in self._entities.items()
            },
            "merges": [dict(record) for record in self._merges],
        }

    @classmethod
    def from_state(cls, state: dict) -> ResolutionMap:
        if not isinstance(state, dict) or state.get("format") != "resolution-map-v2":
            raise ValueError("unsupported resolution map state")
        result = cls()
        result._mentions = dict(state.get("mentions", {}))
        entities: dict[str, dict] = {}
        for entity_id, raw in state.get("entities", {}).items():
            if not isinstance(raw, dict):
                raise ValueError("invalid resolution entity state")
            entities[entity_id] = {
                "class_id": raw["class_id"],
                "canonical": raw["canonical"],
                "aliases": set(raw.get("aliases", ())),
            }
            if raw.get("merged_into") is not None:
                entities[entity_id]["merged_into"] = raw["merged_into"]
        result._entities = entities
        result._merges = [dict(record) for record in state.get("merges", [])]
        for entity_id, entity_state in result._entities.items():
            for alias in entity_state["aliases"]:
                result._name_index.setdefault(
                    (entity_state["class_id"], normalize(alias)), set()
                ).add(entity_id)
        return result

    def _current(self, entity_id: str) -> str:
        seen = set()
        current = entity_id
        while self._entities[current].get("merged_into") is not None:
            if current in seen:
                raise ValueError("resolution merge cycle detected")
            seen.add(current)
            current = self._entities[current]["merged_into"]
        return current

    @staticmethod
    def _require_review(review: ReviewDecision) -> None:
        if not isinstance(review, ReviewDecision):
            raise ValueError("merges require an explicit ReviewDecision")
        if review.status != ApprovalStatus.APPROVED:
            raise ValueError("merges require an approved review decision")
        if not review.rationale.strip():
            raise ValueError("merge reviews require a nonblank rationale")
