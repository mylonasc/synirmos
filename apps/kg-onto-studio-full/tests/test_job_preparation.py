from kg_onto_studio_full import models
from kg_onto_studio_full.workspace import Workspace


def test_prepared_chat_discovery_can_run_without_the_workspace_lock(tmp_path, monkeypatch):
    workspace = Workspace(tmp_path, env={})
    provider = object()
    calls = []

    def build(*args, **kwargs):
        return provider

    def discovery(settings, tag, *, capability, base_url):
        # Resolver would fail with "workspace is busy" if it still needed the
        # preparation transaction. No network or actual model is involved.
        with workspace.transaction():
            calls.append((tag, capability, base_url, settings.ollama.num_predict))
        return models.ollama.InstalledModel(
            name="fixture:latest", digest="a" * 64, capabilities=("tools",)
        )

    monkeypatch.setattr(models, "build_llm_provider", build)
    monkeypatch.setattr(models, "select_model", discovery)
    settings = models.Settings(ollama_model="fixture")
    with workspace.transaction() as workbench:
        prepared = models.prepare_chat_provider(workbench, settings)
        assert calls == []
    profile, selected_provider, config, descriptor = models.resolve_prepared_chat(prepared)
    assert selected_provider is provider
    assert calls == [("fixture", "tools", profile.base_url, settings.ollama.num_predict)]
    assert config.model == descriptor.name == "fixture:latest"
    assert config.max_tokens == settings.ollama.num_predict
    assert descriptor.revision == "a" * 64
