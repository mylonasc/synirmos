"""Explicit workspace model and LLM provider settings.

The app never probes a server at startup or on settings save. Named LLM
providers (Ollama or OpenAI-compatible endpoints such as local Strata) are
configured explicitly by the user and instantiated through Synirmos's
:class:`~synirmos.integrations.llm_providers.LLMProviderFactory`.

API keys are stored separately from public provider metadata and are never
returned in API responses, proposal reports, or LanceDB generation manifests.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from importlib.util import find_spec
from typing import Annotated, Any, Literal

import httpx
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    StringConstraints,
    field_validator,
    model_validator,
)

from synirmos.extraction.gliner_relex import DEFAULT_RELEX_MODEL_ID
from synirmos.integrations.llm_providers import (
    ChatModelConfig,
    LLMProvider,
    LLMProviderError,
    LLMProviderFactory,
    ModelDescriptor,
    OllamaProviderConfig,
    OpenAIProviderConfig,
    ollama,
    openai,
)
from synirmos.integrations.llm_providers.ontology_induction import (
    InductionBackend,
    induction_chat_backend_from_provider,
)
from synirmos.processing.ontology.gliner import gliner_for_release, relex_for_release

from .workspace import Missing, Workbench

ChatTag = Annotated[
    str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Za-z0-9_./:-]{0,120}$")
]
Checkpoint = Annotated[
    str,
    StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,59}/[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$"),
]
ProviderId = Annotated[
    str,
    StringConstraints(strip_whitespace=True, pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$"),
]
ProviderName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
]
ProviderKind = Literal["ollama", "openai"]
Probability = Annotated[float, Field(ge=0, le=1)]

_PROVIDER_KIND = "provider"
_SECRET_KIND = "provider_secret"
_ENV_OPENAI_ID = "openai"
_ENV_OPENAI_DISMISSED = "env_openai_dismissed"
_DEFAULT_OPENAI_CHAT_MODEL = "gpt-4.1-mini"
_DEFAULT_OPENAI_EMBEDDING_MODEL = "text-embedding-3-small"
_PROVIDER_LIMIT = 32


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Windows(Options):
    long_above_chars: int = Field(6000, ge=1, le=24000, title="Long-text threshold (characters)")
    long_chunk_words: int = Field(384, ge=1, le=1024, title="Window size (words)")
    long_chunk_overlap: int = Field(64, ge=0, le=1023, title="Window overlap (words)")
    max_relation_evidence_chars: int = Field(
        400, ge=1, le=24000, title="Maximum relation evidence (characters)"
    )
    compile_model: bool = Field(False, title="Compile model on CPU")

    @model_validator(mode="after")
    def check_overlap(self):
        if self.long_chunk_overlap >= self.long_chunk_words:
            raise ValueError("Window overlap must be smaller than the window size")
        return self


class GlinerOptions(Windows):
    word_splitter: Literal["whitespace", "char"] = Field("whitespace", title="Word splitter")
    relation_threshold: Probability | None = Field(
        None,
        title="GLiNER relation threshold",
        description="Blank uses the entity threshold; lower values (e.g. 0.30) improve relation recall.",
    )
    max_sentence_distance: int | None = Field(
        1,
        ge=0,
        le=20,
        title="GLiNER maximum sentence distance",
        description="Maximum sentence distance between relation endpoints (0 = same sentence).",
    )
    enforce_schema_endpoints: bool = Field(
        True,
        title="GLiNER enforce ontology domain/range",
        description="Drop raw relations whose endpoints violate compiled ontology domain/range rules.",
    )


class RelexOptions(Windows):
    """Relation-first relex decoding gates, calibrated for natural-phrase labels.

    Measured on the bundled Drammar + Baskerville preset (Refs #119/#149):
    relation scores for projected natural-phrase labels cluster ~0.4-0.76 for
    genuinely supported edges, while camelCase label variants score below any
    sane gate. The entity gate is the binding constraint on relations, because
    a raw relation survives only when both endpoints match grouped entity
    mentions; sentence distance 2 recovers narrative cross-sentence edges
    without the noise of 3.
    """

    model_id: Checkpoint = Field(DEFAULT_RELEX_MODEL_ID, title="Relex checkpoint")
    threshold: Probability = Field(0.4, title="Entity threshold")
    relation_threshold: Probability | None = Field(
        0.35,
        title="Relation threshold",
        description="Blank uses the entity threshold; supported edges score ~0.4-0.76 on this checkpoint.",
    )
    adjacency_threshold: Probability | None = Field(
        None, title="Adjacency threshold", description="Blank uses the entity threshold."
    )
    max_sentence_distance: int | None = Field(
        2,
        ge=0,
        le=20,
        title="Relex maximum sentence distance",
        description="Maximum sentence distance between relation endpoints (0 = same sentence).",
    )
    enforce_schema_endpoints: bool = Field(
        True,
        title="Relex enforce ontology domain/range",
        description="Drop raw relations whose endpoints violate compiled ontology domain/range rules.",
    )


class ChatOptions(Options):
    temperature: float = Field(0, ge=0, le=2)
    top_p: Probability | None = None
    top_k: int | None = Field(None, ge=0, le=100)
    seed: int | None = Field(None, ge=0, le=2**31 - 1)
    num_ctx: int = Field(8192, ge=1024, le=32768, title="Context window (tokens)")
    num_predict: int = Field(1800, ge=64, le=4096, title="Maximum output tokens per response")
    timeout: int = Field(90, ge=5, le=180, title="Request timeout (seconds)")


class JereOptions(Options):
    max_context_chars: int = Field(4000, ge=1, le=24000, title="Maximum passage (characters)")
    max_observation_chars: int = Field(
        2000, ge=1, le=8000, title="Maximum tool observation (characters)"
    )
    max_tool_steps: int = Field(10, ge=0, le=30, title="Tool steps (accepted result)")
    request_timeout_seconds: float = Field(
        30.0, ge=1.0, le=300.0, title="Request timeout (seconds)"
    )
    inline_known_entities: int = Field(
        32,
        ge=0,
        le=200,
        title="Inline known KG entities",
        description="Push up to N exposed approved entities directly into the first prompt turn.",
    )
    enable_graph_tools: bool = Field(
        True,
        title="Enable graph lookup tools",
        description="Allow JERE to invoke graph search/neighbor tools in addition to inline context.",
    )
    allow_repeated_entity_quotes: bool = Field(
        True,
        title="Allow repeated entity mentions",
        description="Ground verbatim entity mentions that recur multiple times in one passage.",
    )
    max_attempts: int = Field(2, ge=1, le=3, title="Proposal attempts")


class CandidateOptions(Options):
    max_entities: int = Field(32, ge=0, le=32)
    max_relations: int = Field(48, ge=0, le=48)
    max_evidence_spans: int = Field(112, ge=0, le=112)
    max_input_tokens: int = Field(16000, ge=1, le=16000, title="GLiNER input token estimate limit")


class Settings(Options):
    gliner_checkpoint: Checkpoint = "fastino/gliner2.5-small-v1"
    gliner_threshold: Probability = 0.3
    gliner: GlinerOptions = Field(default_factory=GlinerOptions)
    relex: RelexOptions = Field(default_factory=RelexOptions)
    ollama_port: int = Field(default=11434, ge=1024, le=65535)
    ollama_model: ChatTag = ""
    ollama: ChatOptions = Field(default_factory=ChatOptions)
    jere: JereOptions = Field(default_factory=JereOptions)
    candidates: CandidateOptions = Field(default_factory=CandidateOptions)

    @property
    def ollama_url(self) -> str:
        return f"http://127.0.0.1:{self.ollama_port}"


class ProviderProfile(Options):
    """Non-secret persisted configuration for one named LLM provider."""

    id: ProviderId
    name: ProviderName
    kind: ProviderKind
    base_url: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
    organization: (
        Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)] | None
    ) = None
    chat_model: ChatTag = ""
    embedding_model: ChatTag = ""
    supports_chat: bool = True
    supports_embeddings: bool = False
    timeout: int = Field(90, ge=5, le=300)
    num_gpu: int | None = Field(0, ge=0, le=256)
    keep_alive: int | None = Field(0, ge=0, le=3600)
    max_retries: int = Field(0, ge=0, le=5)
    check_embedding_ctx_length: bool = False
    use_env_api_key: bool = False

    @field_validator("base_url")
    @classmethod
    def check_base_url(cls, value: str) -> str:
        cleaned = value.strip().rstrip("/")
        if not cleaned.startswith(("http://", "https://")):
            raise ValueError("Provider base URL must start with http:// or https://")
        return cleaned

    @field_validator("organization")
    @classmethod
    def clean_organization(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @model_validator(mode="after")
    def check_capabilities(self):
        if not self.supports_chat and not self.supports_embeddings:
            raise ValueError("Enable at least one capability: chat or embeddings")
        return self


class ProviderProfileInput(ProviderProfile):
    """API payload for creating or updating a named provider profile."""

    api_key: Annotated[str, Field(max_length=512)] | None = None
    clear_api_key: bool = False


class ProviderCatalogProbe(Options):
    """Explicit probe payload for listing models before or after saving a provider."""

    kind: ProviderKind
    base_url: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
    api_key: Annotated[str, Field(max_length=512)] | None = None
    organization: (
        Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)] | None
    ) = None
    provider_id: ProviderId | None = None
    timeout: int = Field(10, ge=2, le=60)

    @field_validator("base_url")
    @classmethod
    def check_base_url(cls, value: str) -> str:
        cleaned = value.strip().rstrip("/")
        if not cleaned.startswith(("http://", "https://")):
            raise ValueError("Provider base URL must start with http:// or https://")
        return cleaned

    @field_validator("organization")
    @classmethod
    def clean_organization(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


def get(w: Workbench) -> Settings:
    """Load workspace model settings, falling back to defaults when unset."""
    try:
        return Settings.model_validate(w.get("settings", "models"))
    except Missing:
        return Settings()


def capabilities() -> dict[str, bool]:
    """Report installed optional model backends without importing heavy SDKs."""
    return {
        "gliner": find_spec("gliner2") is not None,
        "gliner-relex": find_spec("gliner") is not None,
        "ollama": find_spec("langchain_ollama") is not None,
        "openai": find_spec("langchain_openai") is not None,
    }


def configuration_schema() -> dict[str, Any]:
    """Return JSON schema property descriptors for nested settings groups."""
    schema = Settings.model_json_schema()
    return {
        key: schema["$defs"][item["$ref"].split("/")[-1]]["properties"]
        for key, item in schema["properties"].items()
        if "$ref" in item
    }


def _resolve_api_key(
    w: Workbench, provider_id: str, *, profile: ProviderProfile | None = None
) -> tuple[Literal["saved", "environment"] | None, str | None]:
    """Resolve a provider's API key from saved workspace storage or ``OPENAI_API_KEY``."""
    try:
        secret = w.get(_SECRET_KIND, provider_id)
    except Missing:
        secret = None
    if isinstance(secret, dict):
        value = secret.get("api_key")
        if isinstance(value, str) and value:
            return "saved", value

    active_profile = profile
    if active_profile is None:
        try:
            active_profile = get_provider(w, provider_id)
        except Missing:
            active_profile = None
    if (
        active_profile is not None
        and active_profile.kind == "openai"
        and active_profile.use_env_api_key
    ):
        env_key = (w.env.get("OPENAI_API_KEY") or "").strip()
        if env_key:
            return "environment", env_key
    return None, None


def _get_api_key(
    w: Workbench, provider_id: str, *, profile: ProviderProfile | None = None
) -> str | None:
    """Read a provider's effective API key without persisting environment secrets."""
    _, key = _resolve_api_key(w, provider_id, profile=profile)
    return key


def _delete_row(w: Workbench, kind: str, handle: str) -> None:
    """Delete a single catalog entry inside the active workspace transaction."""
    with w.db:
        w.db.execute("DELETE FROM catalog WHERE kind = ? AND id = ?", (kind, handle))


def provider_view(w: Workbench, profile: ProviderProfile) -> dict[str, Any]:
    """Serialize a provider profile for API responses without exposing secrets."""
    source, key = _resolve_api_key(w, profile.id, profile=profile)
    return {
        **profile.model_dump(mode="json"),
        "has_api_key": key is not None,
        "api_key_source": source,
    }


def list_providers(w: Workbench) -> list[dict[str, Any]]:
    """List all configured provider profiles with secret-safe metadata."""
    profiles = [ProviderProfile.model_validate(row) for row in w.rows(_PROVIDER_KIND)]
    return [provider_view(w, profile) for profile in profiles]


def get_provider(w: Workbench, provider_id: str) -> ProviderProfile:
    """Load one configured provider profile by identifier."""
    return ProviderProfile.model_validate(w.get(_PROVIDER_KIND, provider_id))


def bootstrap_env_providers(w: Workbench) -> dict[str, Any] | None:
    """Auto-configure the OpenAI provider at startup when ``OPENAI_API_KEY`` is set.

    Never writes the environment API key into SQLite and never probes the
    network at startup. Honors ``OPENAI_BASE_URL`` (or ``OPENAI_API_BASE``),
    ``OPENAI_ORGANIZATION`` (or ``OPENAI_ORG_ID``), ``OPENAI_CHAT_MODEL``, and
    ``OPENAI_EMBEDDING_MODEL``. Does not overwrite an existing ``"openai"``
    profile or recreate one the user explicitly deleted.
    """
    env_key = (w.env.get("OPENAI_API_KEY") or "").strip()
    if not env_key:
        return None
    if any(row["id"] == _ENV_OPENAI_ID for row in w.rows(_PROVIDER_KIND)):
        return None
    try:
        if w.get("settings", _ENV_OPENAI_DISMISSED).get("dismissed"):
            return None
    except Missing:
        pass

    raw_endpoint = (
        w.env.get("OPENAI_BASE_URL") or w.env.get("OPENAI_API_BASE") or openai.DEFAULT_BASE_URL
    ).strip()
    endpoint = raw_endpoint.rstrip("/")
    if not endpoint.startswith(("http://", "https://")):
        return None

    is_hosted_openai = endpoint == openai.DEFAULT_BASE_URL
    chat_model = (
        w.env.get("OPENAI_CHAT_MODEL") or (_DEFAULT_OPENAI_CHAT_MODEL if is_hosted_openai else "")
    ).strip()
    embedding_model = (
        w.env.get("OPENAI_EMBEDDING_MODEL")
        or (_DEFAULT_OPENAI_EMBEDDING_MODEL if is_hosted_openai else "")
    ).strip()
    organization = (
        w.env.get("OPENAI_ORGANIZATION") or w.env.get("OPENAI_ORG_ID") or ""
    ).strip() or None

    profile = ProviderProfile(
        id=_ENV_OPENAI_ID,
        name="OpenAI" if is_hosted_openai else "OpenAI (environment)",
        kind="openai",
        base_url=endpoint,
        organization=organization,
        chat_model=chat_model,
        embedding_model=embedding_model,
        supports_chat=True,
        supports_embeddings=True,
        check_embedding_ctx_length=False,
        use_env_api_key=True,
    )
    w.put(_PROVIDER_KIND, profile.id, profile.model_dump(mode="json"))
    return provider_view(w, profile)


def save_provider(w: Workbench, data: ProviderProfileInput) -> dict[str, Any]:
    """Create or update a named LLM provider and its optional API key."""
    existing_profile: ProviderProfile | None = None
    try:
        existing_profile = get_provider(w, data.id)
    except Missing:
        if len(w.rows(_PROVIDER_KIND)) >= _PROVIDER_LIMIT:
            raise ValueError(
                f"Local demo limit reached for providers ({_PROVIDER_LIMIT})"
            ) from None

    use_env_api_key = data.use_env_api_key
    if data.clear_api_key:
        use_env_api_key = False
    elif (
        existing_profile is not None
        and existing_profile.use_env_api_key
        and not (data.api_key and data.api_key.strip())
    ):
        use_env_api_key = True

    profile = ProviderProfile.model_validate(
        {
            **data.model_dump(exclude={"api_key", "clear_api_key"}),
            "use_env_api_key": use_env_api_key and data.kind == "openai",
        }
    )
    w.put(_PROVIDER_KIND, profile.id, profile.model_dump(mode="json"))
    if profile.id == _ENV_OPENAI_ID:
        _delete_row(w, "settings", _ENV_OPENAI_DISMISSED)
    if data.clear_api_key:
        _delete_row(w, _SECRET_KIND, profile.id)
    elif data.api_key is not None and data.api_key.strip():
        w.put(_SECRET_KIND, profile.id, {"api_key": data.api_key.strip()})
    return provider_view(w, profile)


def delete_provider(w: Workbench, provider_id: str) -> dict[str, str]:
    """Delete a configured provider profile and any stored API key."""
    get_provider(w, provider_id)
    _delete_row(w, _PROVIDER_KIND, provider_id)
    _delete_row(w, _SECRET_KIND, provider_id)
    if provider_id == _ENV_OPENAI_ID:
        w.put("settings", _ENV_OPENAI_DISMISSED, {"dismissed": True})
    return {"deleted": provider_id}


def local_gliner(settings: Settings, release, engine: str):
    """Build a CPU-pinned GLiNER2.5 or GLiNER-Relex extractor for ``release``.

    Both engines consume release names projected to natural-phrase labels
    (``holdsAsset`` -> ``holds asset``) with definitions as entity-label
    descriptions; the checkpoints are trained on natural-word vocabularies
    and camelCase compounds collapse their scores (Refs #119/#149). Saved
    thresholds apply as configured; the relex stage gates are documented on
    :class:`RelexOptions` and in ``synirmos.extraction.gliner_relex``.
    """
    if not capabilities()[engine]:
        raise ValueError(f"This extractor requires the {engine} extra: uv sync --extra {engine}")
    if engine == "gliner-relex":
        return relex_for_release(release, device="cpu", **settings.relex.model_dump())
    return gliner_for_release(
        release,
        model_id=settings.gliner_checkpoint,
        threshold=settings.gliner_threshold,
        device="cpu",
        **settings.gliner.model_dump(),
    )


def installed_models(settings: Settings) -> tuple[ollama.InstalledModel, ...]:
    """List installed Ollama models using the legacy loopback port setting."""
    return _ollama_catalog(settings.ollama_url)


def _ollama_catalog(base_url: str, *, timeout: float = 4.0) -> tuple[ollama.InstalledModel, ...]:
    """Query an Ollama server's ``/api/tags`` endpoint without redirects or proxies."""
    url = base_url.rstrip("/")
    try:
        with httpx.Client(timeout=timeout, trust_env=False, follow_redirects=False) as client:
            response = client.get(f"{url}/api/tags")
            response.raise_for_status()
            data = response.json()
            return tuple(ollama.InstalledModel.model_validate(row) for row in data["models"])
    except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
        raise ValueError(f"Could not read the Ollama catalog at {url}") from exc


def _list_catalog(
    *,
    kind: ProviderKind,
    base_url: str,
    api_key: str | None = None,
    organization: str | None = None,
    timeout: float = 10.0,
) -> list[dict[str, Any]]:
    """Query an Ollama or OpenAI-compatible catalog via :class:`LLMProvider.list_models`."""
    url = base_url.rstrip("/")
    factory = LLMProviderFactory.default()
    if kind == "ollama":
        entries = _ollama_catalog(url, timeout=timeout)
        return [
            {
                "name": entry.name,
                "digest": entry.digest,
                "revision": entry.digest,
                "capabilities": entry.capabilities,
            }
            for entry in entries
        ]

    provider = factory.create_provider(
        OpenAIProviderConfig(
            base_url=url,
            api_key=SecretStr(api_key) if api_key else None,
            organization=organization,
            timeout=timeout,
        )
    )
    try:
        descriptors = provider.list_models(timeout=timeout)
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status in {401, 403}:
            raise ValueError(
                f"Authentication failed at {url}/models (HTTP {status}); check the API key"
            ) from exc
        if status == 404:
            raise ValueError(
                f"Model list endpoint {url}/models returned 404; check the Base URL "
                "(OpenAI-compatible APIs usually end with /v1)"
            ) from exc
        raise ValueError(f"Could not read the model list at {url}/models (HTTP {status})") from exc
    except (httpx.HTTPError, LLMProviderError, ValueError) as exc:
        raise ValueError(
            f"Could not read the OpenAI-compatible model list at {url}/models"
        ) from exc

    return [
        {
            "name": item.name,
            "revision": item.revision,
            "capabilities": item.capabilities,
        }
        for item in descriptors
    ]


def probe_provider_models(w: Workbench, data: ProviderCatalogProbe) -> list[dict[str, Any]]:
    """List available models from form inputs, optionally reusing a saved provider's API key."""
    api_key = data.api_key.strip() if data.api_key and data.api_key.strip() else None
    if api_key is None and data.provider_id is not None:
        api_key = _get_api_key(w, data.provider_id)
    return _list_catalog(
        kind=data.kind,
        base_url=data.base_url,
        api_key=api_key,
        organization=data.organization,
        timeout=float(data.timeout),
    )


def discover_provider_models(w: Workbench, provider_id: str) -> list[dict[str, Any]]:
    """Explicitly list advertised models for a configured Ollama or OpenAI provider."""
    profile = get_provider(w, provider_id)
    return _list_catalog(
        kind=profile.kind,
        base_url=profile.base_url,
        api_key=_get_api_key(w, profile.id),
        organization=profile.organization,
        timeout=min(10.0, float(profile.timeout)),
    )


def select_model(
    settings: Settings, tag: str, *, capability: str, base_url: str | None = None
) -> ollama.InstalledModel:
    """Resolve an Ollama model tag to its installed digest and verify capability."""
    if not tag:
        raise ValueError("Select an installed Ollama model in Model settings first")
    if "cloud" in tag.casefold() or ".." in tag:
        raise ValueError(
            "Only local model tags are supported; use an Ollama server with cloud disabled"
        )
    name = tag if ":" in tag.rsplit("/", 1)[-1] else f"{tag}:latest"
    catalog = _ollama_catalog(base_url or settings.ollama_url)
    selected = next((model for model in catalog if model.name == name), None)
    if selected is None:
        raise ValueError(f"Ollama model {name!r} is not installed on the selected server")
    if selected.capabilities is not None and capability not in selected.capabilities:
        raise ValueError(f"Ollama model {name!r} does not advertise {capability!r}")
    return selected


def require_adapter(kind: ProviderKind) -> None:
    """Fail with an actionable install hint if the provider's LangChain extra is absent."""
    if not capabilities()[kind]:
        raise ValueError(f"The {kind} provider requires the {kind} extra: uv sync --extra {kind}")


def build_llm_provider(
    w: Workbench,
    profile: ProviderProfile,
    *,
    settings: Settings | None = None,
    timeout_override: int | None = None,
) -> LLMProvider[Any]:
    """Construct a Synirmos :class:`LLMProvider` for a configured workspace profile."""
    require_adapter(profile.kind)
    factory = LLMProviderFactory.default()
    effective_timeout = float(timeout_override if timeout_override is not None else profile.timeout)
    if profile.kind == "ollama":
        num_ctx = settings.ollama.num_ctx if settings is not None else None
        config = OllamaProviderConfig(
            base_url=profile.base_url,
            num_gpu=profile.num_gpu,
            num_ctx=num_ctx,
            keep_alive=profile.keep_alive,
            timeout=effective_timeout,
            client_kwargs={
                "timeout": effective_timeout,
                "trust_env": False,
                "follow_redirects": False,
            },
        )
        return factory.create_provider(config)

    api_key = _get_api_key(w, profile.id)
    config = OpenAIProviderConfig(
        base_url=profile.base_url,
        api_key=SecretStr(api_key) if api_key else None,
        organization=profile.organization,
        timeout=effective_timeout,
        max_retries=profile.max_retries,
        check_embedding_ctx_length=profile.check_embedding_ctx_length,
    )
    return factory.create_provider(config)


def legacy_ollama_profile(settings: Settings) -> ProviderProfile:
    """Represent the legacy loopback Ollama settings as a :class:`ProviderProfile`."""
    return ProviderProfile(
        id="legacy-ollama",
        name="Local Ollama",
        kind="ollama",
        base_url=settings.ollama_url,
        chat_model=settings.ollama_model,
        supports_chat=True,
        supports_embeddings=True,
        timeout=settings.ollama.timeout,
        num_gpu=0,
        keep_alive=0,
    )


@dataclass(frozen=True)
class PreparedChatProvider:
    """Ephemeral local settings and a client; never persist this object in a job."""

    profile: ProviderProfile
    provider: LLMProvider[Any] = field(repr=False)
    settings: Settings = field(repr=False)
    timeout: float
    induction: bool


def prepare_chat_provider(
    w: Workbench,
    settings: Settings,
    *,
    provider_id: str | None = None,
    induction: bool = False,
) -> PreparedChatProvider:
    """Read local settings and credentials; model discovery happens separately."""
    if provider_id is not None:
        profile = get_provider(w, provider_id)
        if not profile.supports_chat:
            raise ValueError(f"Provider {profile.name!r} is not enabled for chat models")
        if not profile.chat_model:
            raise ValueError(
                f"Configure a chat model for provider {profile.name!r} in Model settings first"
            )
    else:
        profile = legacy_ollama_profile(settings)

    effective_timeout = (
        float(settings.jere.request_timeout_seconds)
        if not induction
        else float(profile.timeout if provider_id else settings.ollama.timeout)
    )
    provider = build_llm_provider(
        w,
        profile,
        settings=settings,
        timeout_override=int(max(5, round(effective_timeout))),
    )
    return PreparedChatProvider(
        profile, provider, settings.model_copy(deep=True), effective_timeout, induction
    )


def resolve_prepared_chat(
    prepared: PreparedChatProvider,
) -> tuple[ProviderProfile, LLMProvider[Any], ChatModelConfig, ModelDescriptor]:
    """Resolve the selected model without a Workbench or a workspace lock."""
    profile, provider, settings, induction = (
        prepared.profile,
        prepared.provider,
        prepared.settings,
        prepared.induction,
    )
    chat_opts = settings.ollama
    extra_options: dict[str, Any] = {}
    if profile.kind == "ollama":
        if chat_opts.top_k is not None:
            extra_options["top_k"] = chat_opts.top_k
        selected = select_model(
            settings,
            profile.chat_model,
            capability="completion" if induction else "tools",
            base_url=profile.base_url,
        )
        descriptor = ModelDescriptor(
            provider="ollama",
            name=selected.name,
            revision=selected.digest,
            capabilities=selected.capabilities,
        )
    else:
        descriptor = provider.resolve_model(profile.chat_model)

    chat_config = ChatModelConfig(
        model=descriptor.name,
        temperature=chat_opts.temperature,
        max_tokens=chat_opts.num_predict,
        top_p=chat_opts.top_p,
        seed=chat_opts.seed,
        timeout=prepared.timeout,
        json_mode=induction,
        extra_options=extra_options,
    )
    return profile, provider, chat_config, descriptor


def resolve_chat_provider(
    w: Workbench,
    settings: Settings,
    *,
    provider_id: str | None = None,
    induction: bool = False,
) -> tuple[ProviderProfile, LLMProvider[Any], ChatModelConfig, ModelDescriptor]:
    """Resolve a chat-capable provider, model config, and descriptor for JERE or induction."""
    return resolve_prepared_chat(
        prepare_chat_provider(w, settings, provider_id=provider_id, induction=induction)
    )


def chat(settings: Settings, *, induction: bool = False):
    """Legacy helper returning ``(InstalledModel, ChatOllama)`` via :class:`LLMProviderFactory`."""
    require_adapter("ollama")
    selected = select_model(
        settings, settings.ollama_model, capability="completion" if induction else "tools"
    )
    factory = LLMProviderFactory.default()
    chat_opts = settings.ollama
    provider = factory.create_provider(
        OllamaProviderConfig(
            base_url=settings.ollama_url,
            num_gpu=0,
            num_ctx=chat_opts.num_ctx,
            keep_alive=0,
            timeout=float(chat_opts.timeout),
            client_kwargs={
                "timeout": chat_opts.timeout,
                "trust_env": False,
                "follow_redirects": False,
            },
        )
    )
    extra = {"top_k": chat_opts.top_k} if chat_opts.top_k is not None else {}
    model = provider.build_chat_model(
        ChatModelConfig(
            model=selected.name,
            temperature=chat_opts.temperature,
            max_tokens=chat_opts.num_predict,
            top_p=chat_opts.top_p,
            seed=chat_opts.seed,
            json_mode=induction,
            extra_options=extra,
        )
    )
    return selected, model


def induction(
    settings: Settings,
    *,
    w: Workbench | None = None,
    provider_id: str | None = None,
) -> tuple[ProviderProfile, ModelDescriptor, InductionBackend]:
    """Build a provider-agnostic ontology-induction backend with safe error handling."""
    if w is None and provider_id is not None:
        raise ValueError("Workspace handle is required when selecting a named provider")
    if w is not None:
        profile, provider, chat_config, descriptor = resolve_chat_provider(
            w, settings, provider_id=provider_id, induction=True
        )
        backend = induction_chat_backend_from_provider(provider, chat_config)
    else:
        selected, model = chat(settings, induction=True)
        from synirmos.integrations.llm_providers.ontology_induction import induction_chat_backend

        profile = legacy_ollama_profile(settings)
        descriptor = ModelDescriptor(
            provider="ollama",
            name=selected.name,
            revision=selected.digest,
            capabilities=selected.capabilities,
        )
        backend = induction_chat_backend(model)

    def request(payload: str, max_bytes: int) -> bytes:
        try:
            return backend(payload, max_bytes)
        except Exception as exc:
            raise ValueError(
                f"LLM request to {profile.name} failed; check the server, credentials, and model"
            ) from exc

    return profile, descriptor, request
