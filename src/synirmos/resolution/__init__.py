"""Conservative canonical resolution; names propose, reviewed keys decide."""

from __future__ import annotations

from ..core.contracts import contract_id


def canonical_key(class_id: str, name: str) -> str:
    return contract_id("canonical", class_id, name.strip().lower())


def normalize(name: str) -> str:
    return " ".join(name.strip().lower().split())


class ResolutionMap:
    """Exact key first, normalized name+class second; ambiguity never auto-merges."""

    def __init__(self) -> None:
        self._by_key: dict[str, str] = {}
        self._by_name: dict[tuple[str, str], str] = {}
        self._merges: list[tuple[str, str, list[str], list[tuple[str, str]]]] = []

    def resolve(self, class_id: str, name: str) -> tuple[str, bool]:
        key = canonical_key(class_id, name)
        if key in self._by_key:
            return self._by_key[key], False
        norm = (class_id, normalize(name))
        if norm in self._by_name:
            entity = self._by_name[norm]
            self._by_key[key] = entity
            return entity, False
        entity_id = contract_id("entity", class_id, normalize(name))
        self._by_key[key] = entity_id
        self._by_name[norm] = entity_id
        return entity_id, True

    def merge(self, survivor: str, absorbed: str, *, reviewed: bool) -> str:
        if not reviewed:
            raise ValueError("merges require an explicit reviewed decision")
        if survivor == absorbed:
            return survivor
        remapped_keys = [k for k, v in self._by_key.items() if v == absorbed]
        remapped_norms = [n for n, v in self._by_name.items() if v == absorbed]
        for k in remapped_keys:
            self._by_key[k] = survivor
        for n in remapped_norms:
            self._by_name[n] = survivor
        self._merges.append((survivor, absorbed, remapped_keys, remapped_norms))
        return survivor

    def unmerge(self, survivor: str, absorbed: str) -> None:
        for i in range(len(self._merges) - 1, -1, -1):
            s, a, keys, norms = self._merges[i]
            if s == survivor and a == absorbed:
                del self._merges[i]
                for k in keys:
                    self._by_key[k] = absorbed
                for n in norms:
                    self._by_name[n] = absorbed
                return
        raise ValueError("no such merge to unmerge")
