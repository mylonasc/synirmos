"""Bundled synthetic documents for demonstration and testing.

The samples are ordinary Markdown captures. They are intentionally fictional and
contain no personal or confidential data; the studio never fetches them from the
network.
"""

from __future__ import annotations

from dataclasses import dataclass

from .config import SAMPLES_DIR


@dataclass(frozen=True, slots=True)
class Sample:
    name: str
    title: str
    description: str
    media_type: str
    filename: str
    preset_id: str | None = None


SAMPLES: tuple[Sample, ...] = (
    Sample(
        name="research",
        title="The Kelp Forest Carbon Study",
        description="Researchers, affiliations, methods and publications.",
        media_type="text/markdown",
        filename="research.md",
        preset_id="research",
    ),
    Sample(
        name="contract",
        title="Master Services Agreement",
        description="Parties, obligations, governing law and monetary amounts.",
        media_type="text/markdown",
        filename="contract.md",
        preset_id="legal",
    ),
    Sample(
        name="product",
        title="Atlas Platform Launch",
        description="Products, features, metrics, teams and architecture notes.",
        media_type="text/markdown",
        filename="product.md",
        preset_id="product",
    ),
)

_BY_NAME = {sample.name: sample for sample in SAMPLES}


class SampleNotFound(LookupError):
    pass


def list_samples() -> list[dict[str, str]]:
    return [
        {
            "name": sample.name,
            "title": sample.title,
            "description": sample.description,
            "preset_id": sample.preset_id,
        }
        for sample in SAMPLES
    ]


def load_sample(name: str) -> tuple[Sample, str]:
    try:
        sample = _BY_NAME[name]
    except KeyError as exc:
        raise SampleNotFound(f"unknown sample {name!r}") from exc
    path = SAMPLES_DIR / sample.filename
    if not path.is_file():
        raise SampleNotFound(f"sample file for {name!r} is missing")
    return sample, path.read_text(encoding="utf-8")


__all__ = ["SAMPLES", "Sample", "SampleNotFound", "list_samples", "load_sample"]
