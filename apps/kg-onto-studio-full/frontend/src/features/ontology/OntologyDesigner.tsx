import { useEffect, useMemo, useState } from "react";
import {
  AlertCircle,
  ArrowRight,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Code2,
  FileUp,
  Filter,
  GitBranch,
  Plus,
  RotateCcw,
  Save,
  Search,
  Sparkles,
  Trash2,
} from "lucide-react";
import type { OntologyDict, OntologyRelationSpec, SimpleState } from "../../api/types";
import { ApiError } from "../../api/client";
import {
  useImportOntologyPreset,
  useSaveOntology,
  useUploadOntologyFile,
} from "../../api/queries";
import { classColor, cn } from "../../lib/utils";
import { LargeOntologyPanel } from "./LargeOntologyPanel";
import { SchemaDiagram } from "./SchemaDiagram";
import {
  cloneOntology,
  formatTermList,
  fromTermList,
  hasAncestor,
  isValidIdentifier,
  ontologyEquals,
  toTermList,
  validateOntologyDraft,
} from "./schemaUtils";

interface OntologyDesignerProps {
  state: SimpleState;
}

export function OntologyDesigner({ state }: OntologyDesignerProps) {
  const [draft, setDraft] = useState<OntologyDict>(() => cloneOntology(state.ontology));
  const [activePreset, setActivePreset] = useState<string>(state.preset);
  const [viewMode, setViewMode] = useState<"diagram" | "json">("diagram");
  const [jsonText, setJsonText] = useState<string>(() => JSON.stringify(state.ontology, null, 2));
  const [jsonParseError, setJsonParseError] = useState<string | null>(null);

  const [selectedClass, setSelectedClass] = useState<string | null>(null);
  const [selectedRelation, setSelectedRelation] = useState<string | null>(null);

  // Search & filter state for large ontologies (e.g. Drammar 22C/30R, Biomedical 18C/20R)
  const [classSearch, setClassSearch] = useState("");
  const [relSearch, setRelSearch] = useState("");
  const [onlySelectedClassRels, setOnlySelectedClassRels] = useState(false);

  // Expandable detail editors so large ontologies stay compact & scannable
  const [expandedClass, setExpandedClass] = useState<string | null>(null);
  const [expandedRel, setExpandedRel] = useState<string | null>(null);

  // Add class form
  const [newClassName, setNewClassName] = useState("");
  const [newClassParent, setNewClassParent] = useState("");
  const [classFormError, setClassFormError] = useState<string | null>(null);

  // Add relation form
  const [newRelName, setNewRelName] = useState("");
  const [newRelDomain, setNewRelDomain] = useState("");
  const [newRelRange, setNewRelRange] = useState("");
  const [relFormError, setRelFormError] = useState<string | null>(null);

  const [toast, setToast] = useState<{ kind: "ok" | "err"; text: string } | null>(null);

  const saveMutation = useSaveOntology();
  const importPresetMutation = useImportOntologyPreset();
  const uploadOntologyMutation = useUploadOntologyFile();

  const serverIsLarge = state.ontology_summary?.mode === "large";
  const showingLargeView =
    serverIsLarge &&
    (activePreset === state.preset ||
      activePreset === "plant_ontology" ||
      activePreset === "plant_ontology_slice" ||
      activePreset === "custom_large");

  // Keep draft synced when backend ontology changes externally (e.g. after Reset KB)
  const serverJson = useMemo(() => JSON.stringify(state.ontology), [state.ontology]);
  useEffect(() => {
    const next = cloneOntology(state.ontology);
    setDraft(next);
    setActivePreset(state.preset);
    setJsonText(JSON.stringify(next, null, 2));
    setJsonParseError(null);
  }, [serverJson, state.preset, state.ontology]);

  const isDirty = useMemo(
    () => !ontologyEquals(draft, state.ontology) || activePreset !== state.preset,
    [draft, state.ontology, activePreset, state.preset],
  );

  const validationIssues = useMemo(() => validateOntologyDraft(draft), [draft]);
  const entityNames = useMemo(() => Object.keys(draft.entities), [draft.entities]);
  const relationNames = useMemo(() => Object.keys(draft.relations), [draft.relations]);

  const filteredEntityNames = useMemo(() => {
    const q = classSearch.trim().toLowerCase();
    if (!q) return entityNames;
    return entityNames.filter((name) => {
      const spec = draft.entities[name];
      const hay = [
        name,
        ...(spec?.parents ?? []),
        spec?.definition ?? "",
        spec?.description ?? "",
      ]
        .join(" ")
        .toLowerCase();
      return hay.includes(q);
    });
  }, [classSearch, draft.entities, entityNames]);

  const filteredRelationNames = useMemo(() => {
    const q = relSearch.trim().toLowerCase();
    return relationNames.filter((name) => {
      const spec = draft.relations[name];
      const domains = toTermList(spec?.domain);
      const ranges = toTermList(spec?.range);
      if (onlySelectedClassRels && selectedClass) {
        if (!domains.includes(selectedClass) && !ranges.includes(selectedClass)) {
          return false;
        }
      }
      if (!q) return true;
      const hay = [
        name,
        ...domains,
        ...ranges,
        spec?.inverse_of ?? "",
        spec?.definition ?? "",
        spec?.description ?? "",
      ]
        .join(" ")
        .toLowerCase();
      return hay.includes(q);
    });
  }, [draft.relations, onlySelectedClassRels, relSearch, relationNames, selectedClass]);

  function updateDraft(updater: (prev: OntologyDict) => OntologyDict, presetOverride?: string) {
    setDraft((prev) => {
      const next = updater(cloneOntology(prev));
      setJsonText(JSON.stringify(next, null, 2));
      setJsonParseError(null);
      return next;
    });
    setActivePreset(presetOverride ?? "custom");
    setToast(null);
  }

  async function applyPreset(presetKey: string) {
    const preset = state.presets[presetKey];
    if (!preset) return;
    if (preset.source_kind === "file" || presetKey.startsWith("plant_ontology")) {
      setToast(null);
      try {
        const res = await importPresetMutation.mutateAsync(presetKey);
        setActivePreset(res.preset);
        setToast({
          kind: "ok",
          text: `Loaded ${res.ontology_summary?.source_name ?? preset.label} (${(res.ontology_summary?.class_count ?? 0).toLocaleString()} classes).`,
        });
      } catch (err) {
        setToast({
          kind: "err",
          text:
            err instanceof ApiError
              ? err.message
              : err instanceof Error
                ? err.message
                : "Failed to load large ontology preset",
        });
      }
      return;
    }
    const next = cloneOntology(preset.ontology);
    setDraft(next);
    setActivePreset(presetKey);
    setJsonText(JSON.stringify(next, null, 2));
    setJsonParseError(null);
    setSelectedClass(null);
    setSelectedRelation(null);
    setExpandedClass(null);
    setExpandedRel(null);
    setClassSearch("");
    setRelSearch("");
    setOnlySelectedClassRels(false);
    setToast(null);
  }

  async function handleUploadOntology(file: File | null) {
    if (!file) return;
    setToast(null);
    try {
      const res = await uploadOntologyMutation.mutateAsync(file);
      setActivePreset(res.preset);
      setToast({
        kind: "ok",
        text: `Imported ${file.name} (${(res.ontology_summary?.class_count ?? 0).toLocaleString()} classes, ${res.ontology_summary?.property_count ?? 0} properties).`,
      });
    } catch (err) {
      setToast({
        kind: "err",
        text:
          err instanceof ApiError
            ? err.message
            : err instanceof Error
              ? err.message
              : "Failed to import ontology file",
      });
    }
  }

  function handleAddClass(e: React.FormEvent) {
    e.preventDefault();
    const trimmed = newClassName.trim();
    if (!isValidIdentifier(trimmed)) {
      setClassFormError("Class name must start with a letter (e.g. Molecule, Target).");
      return;
    }
    if (trimmed in draft.entities) {
      setClassFormError(`Class "${trimmed}" already exists.`);
      return;
    }
    updateDraft((next) => {
      next.entities[trimmed] = newClassParent ? { parents: [newClassParent] } : {};
      return next;
    });
    setNewClassName("");
    setNewClassParent("");
    setClassFormError(null);
    setSelectedClass(trimmed);
    setExpandedClass(trimmed);
  }

  function handleToggleParent(className: string, parentName: string) {
    updateDraft((next) => {
      const current = new Set(next.entities[className]?.parents ?? []);
      if (current.has(parentName)) {
        current.delete(parentName);
      } else {
        current.add(parentName);
      }
      if (current.size > 0) {
        next.entities[className] = { ...next.entities[className], parents: [...current] };
      } else {
        const rest = { ...next.entities[className] };
        delete rest.parents;
        next.entities[className] = rest;
      }
      return next;
    });
  }

  function handleDeleteClass(className: string) {
    updateDraft((next) => {
      delete next.entities[className];
      for (const [other, spec] of Object.entries(next.entities)) {
        if (spec.parents?.includes(className)) {
          const remaining = spec.parents.filter((p) => p !== className);
          if (remaining.length > 0) {
            next.entities[other] = { ...spec, parents: remaining };
          } else {
            const cleaned = { ...spec };
            delete cleaned.parents;
            next.entities[other] = cleaned;
          }
        }
      }
      for (const [rel, spec] of Object.entries(next.relations)) {
        const cleaned = { ...spec };
        const nextDomain = fromTermList(toTermList(cleaned.domain).filter((d) => d !== className));
        const nextRange = fromTermList(toTermList(cleaned.range).filter((r) => r !== className));
        if (nextDomain) cleaned.domain = nextDomain;
        else delete cleaned.domain;
        if (nextRange) cleaned.range = nextRange;
        else delete cleaned.range;
        next.relations[rel] = cleaned;
      }
      return next;
    });
    if (selectedClass === className) setSelectedClass(null);
    if (expandedClass === className) setExpandedClass(null);
  }

  function handleAddRelation(e: React.FormEvent) {
    e.preventDefault();
    const trimmed = newRelName.trim().toUpperCase().replace(/\s+/g, "_");
    if (!isValidIdentifier(trimmed)) {
      setRelFormError("Relation name must start with a letter (e.g. INHIBITS, DEPENDS_ON).");
      return;
    }
    if (trimmed in draft.relations) {
      setRelFormError(`Relation "${trimmed}" already exists.`);
      return;
    }
    updateDraft((next) => {
      const spec: OntologyRelationSpec = {};
      if (newRelDomain) spec.domain = newRelDomain;
      if (newRelRange) spec.range = newRelRange;
      next.relations[trimmed] = spec;
      return next;
    });
    setNewRelName("");
    setNewRelDomain("");
    setNewRelRange("");
    setRelFormError(null);
    setSelectedRelation(trimmed);
    setExpandedRel(trimmed);
  }

  function handleUpdateRelation(relName: string, patch: Partial<OntologyRelationSpec>) {
    updateDraft((next) => {
      const current = { ...(next.relations[relName] ?? {}), ...patch };
      const domain = fromTermList(toTermList(current.domain));
      const range = fromTermList(toTermList(current.range));
      if (domain) current.domain = domain;
      else delete current.domain;
      if (range) current.range = range;
      else delete current.range;
      if (!current.inverse_of) delete current.inverse_of;
      if (!current.symmetric) delete current.symmetric;
      if (!current.transitive) delete current.transitive;
      next.relations[relName] = current;
      return next;
    });
  }

  function handleToggleRelationEndpoint(
    relName: string,
    field: "domain" | "range",
    className: string,
  ) {
    const spec = draft.relations[relName] ?? {};
    const current = new Set(toTermList(spec[field]));
    if (current.has(className)) current.delete(className);
    else current.add(className);
    handleUpdateRelation(relName, { [field]: fromTermList([...current]) });
  }

  function handleDeleteRelation(relName: string) {
    updateDraft((next) => {
      delete next.relations[relName];
      for (const [other, spec] of Object.entries(next.relations)) {
        if (spec.inverse_of === relName) {
          const cleaned = { ...spec };
          delete cleaned.inverse_of;
          next.relations[other] = cleaned;
        }
      }
      return next;
    });
    if (selectedRelation === relName) setSelectedRelation(null);
    if (expandedRel === relName) setExpandedRel(null);
  }

  function handleJsonChange(raw: string) {
    setJsonText(raw);
    try {
      const parsed = JSON.parse(raw) as unknown;
      if (
        !parsed ||
        typeof parsed !== "object" ||
        !("entities" in parsed) ||
        !("relations" in parsed) ||
        typeof (parsed as OntologyDict).entities !== "object" ||
        typeof (parsed as OntologyDict).relations !== "object"
      ) {
        setJsonParseError('JSON must be an object with "entities" and "relations" maps.');
        return;
      }
      setDraft(cloneOntology(parsed as OntologyDict));
      setActivePreset("custom");
      setJsonParseError(null);
    } catch (err) {
      setJsonParseError(err instanceof Error ? err.message : "Invalid JSON");
    }
  }

  async function handleSave() {
    if (validationIssues.length > 0 || jsonParseError) return;
    setToast(null);
    try {
      const res = await saveMutation.mutateAsync({
        ontology: draft,
        preset: activePreset,
      });
      setToast({
        kind: "ok",
        text: `Saved ontology (${res.entity_types.length} classes, ${res.relation_types.length} relations).`,
      });
    } catch (err) {
      const message =
        err instanceof ApiError
          ? err.message
          : err instanceof Error
            ? err.message
            : "Failed to save ontology";
      setToast({ kind: "err", text: message });
    }
  }

  function handleRevert() {
    const clean = cloneOntology(state.ontology);
    setDraft(clean);
    setActivePreset(state.preset);
    setJsonText(JSON.stringify(clean, null, 2));
    setJsonParseError(null);
    setToast(null);
  }

  return (
    <div className="mx-auto flex max-w-6xl flex-col gap-6 pb-20">
      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <div className="flex items-center gap-2">
            <span className="rounded-md bg-indigo-500/15 px-2 py-0.5 text-xs font-semibold text-indigo-300 ring-1 ring-inset ring-indigo-500/30">
              Step 1
            </span>
            <h1 className="text-xl font-semibold tracking-tight text-white">Ontology Designer</h1>
          </div>
          <p className="mt-1 text-sm text-slate-400">
            Define compact schemas via{" "}
            <code className="rounded bg-slate-800 px-1.5 py-0.5 text-xs text-indigo-200">
              Ontology.from_dict
            </code>{" "}
            or import large OBO 1.4 / OWL / RDF ontologies (like Plant Ontology) via{" "}
            <code className="rounded bg-slate-800 px-1.5 py-0.5 text-xs text-indigo-200">
              Ontology.load
            </code>{" "}
            with standalone LanceDB TBox indexing.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 transition hover:border-indigo-500/50 hover:bg-slate-800">
            <FileUp className="h-3.5 w-3.5 text-indigo-400" />
            {uploadOntologyMutation.isPending ? "Importing..." : "Import OBO / OWL / TTL"}
            <input
              type="file"
              accept=".obo,.owl,.rdf,.xml,.ttl,.json"
              className="sr-only"
              onChange={(e) => {
                const file = e.target.files?.[0] ?? null;
                e.target.value = "";
                void handleUploadOntology(file);
              }}
            />
          </label>
          {!showingLargeView && isDirty && (
            <button
              type="button"
              disabled={
                validationIssues.length > 0 || Boolean(jsonParseError) || saveMutation.isPending
              }
              onClick={handleSave}
              className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-semibold text-white shadow-sm transition hover:bg-indigo-500 disabled:opacity-40"
            >
              <Save className="h-3.5 w-3.5" />
              {saveMutation.isPending ? "Saving..." : "Apply Ontology"}
            </button>
          )}
          {!showingLargeView && (
            <div className="inline-flex rounded-lg border border-slate-800 bg-slate-900 p-0.5">
              <button
                type="button"
                onClick={() => setViewMode("diagram")}
                className={cn(
                  "inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium transition",
                  viewMode === "diagram"
                    ? "bg-slate-800 text-white shadow-sm"
                    : "text-slate-400 hover:text-slate-200",
                )}
              >
                <GitBranch className="h-3.5 w-3.5" />
                Visual Schema
              </button>
              <button
                type="button"
                onClick={() => setViewMode("json")}
                className={cn(
                  "inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium transition",
                  viewMode === "json"
                    ? "bg-slate-800 text-white shadow-sm"
                    : "text-slate-400 hover:text-slate-200",
                )}
              >
                <Code2 className="h-3.5 w-3.5" />
                JSON Definition
              </button>
            </div>
          )}
        </div>
      </div>

      {/* Preset cards */}
      <section aria-label="Ontology presets">
        <div className="mb-2 flex items-center justify-between">
          <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
            Ontology Presets ({Object.keys(state.presets).length})
          </h2>
          {activePreset === "custom" && (
            <span className="inline-flex items-center gap-1 rounded-full bg-amber-500/15 px-2.5 py-0.5 text-[11px] font-medium text-amber-300 ring-1 ring-amber-500/30">
              <Sparkles className="h-3 w-3" />
              Custom schema
            </span>
          )}
        </div>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {Object.entries(state.presets).map(([key, preset]) => {
            const isSelected =
              activePreset === key ||
              (key === "plant_ontology" && activePreset === "plant_ontology_slice");
            const isFilePreset = preset.source_kind === "file";
            const entCount =
              preset.class_count ?? Object.keys(preset.ontology.entities ?? {}).length;
            const relCount =
              preset.relation_count ?? Object.keys(preset.ontology.relations ?? {}).length;
            const isLargePreset = isFilePreset || entCount >= 10;
            return (
              <button
                key={key}
                type="button"
                disabled={importPresetMutation.isPending}
                onClick={() => void applyPreset(key)}
                className={cn(
                  "flex flex-col items-start rounded-xl border p-3.5 text-left transition",
                  isSelected
                    ? "border-indigo-500/70 bg-indigo-500/10 ring-1 ring-indigo-500/40"
                    : "border-slate-800 bg-slate-900/60 hover:border-slate-700 hover:bg-slate-900",
                )}
              >
                <div className="flex w-full items-center justify-between gap-2">
                  <span className="text-sm font-semibold text-slate-100">{preset.label}</span>
                  <div className="flex shrink-0 items-center gap-1">
                    {isLargePreset && (
                      <span
                        className={cn(
                          "rounded px-1.5 py-0.5 text-[10px] font-semibold",
                          isFilePreset
                            ? "bg-emerald-500/20 text-emerald-200"
                            : "bg-indigo-500/20 text-indigo-200",
                        )}
                      >
                        {isFilePreset ? "OBO · Large" : "Large"}
                      </span>
                    )}
                    <span className="rounded bg-slate-800/90 px-1.5 py-0.5 text-[11px] text-slate-300">
                      {entCount.toLocaleString()}C · {relCount}R
                    </span>
                  </div>
                </div>
                <p className="mt-1 line-clamp-2 text-xs text-slate-400">{preset.description}</p>
              </button>
            );
          })}
        </div>
      </section>

      {showingLargeView ? (
        <LargeOntologyPanel state={state} />
      ) : (
        <>
      {/* Schema diagram or JSON editor */}
      {viewMode === "diagram" ? (
        <SchemaDiagram
          ontology={draft}
          selectedClass={selectedClass}
          selectedRelation={selectedRelation}
          onSelectClass={(name) => {
            setSelectedClass(name);
            if (name) setExpandedClass(name);
          }}
          onSelectRelation={(name) => {
            setSelectedRelation(name);
            if (name) setExpandedRel(name);
          }}
        />
      ) : (
        <section className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <div className="mb-2 flex items-center justify-between">
            <label htmlFor="ontology-json" className="text-xs font-semibold text-slate-300">
              Ontology.from_dict JSON
            </label>
            {jsonParseError ? (
              <span className="text-xs text-rose-400">{jsonParseError}</span>
            ) : (
              <span className="text-xs text-emerald-400">Valid JSON</span>
            )}
          </div>
          <textarea
            id="ontology-json"
            value={jsonText}
            onChange={(e) => handleJsonChange(e.target.value)}
            rows={16}
            spellCheck={false}
            className="w-full rounded-lg border border-slate-700 bg-slate-950 p-3 font-mono text-xs text-slate-200 focus:border-indigo-500 focus:outline-none focus:ring-1 focus:ring-indigo-500"
          />
        </section>
      )}

      {/* Two-column visual editor: Entity Classes & Relations */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        {/* Entity classes panel */}
        <section className="flex flex-col rounded-xl border border-slate-800 bg-slate-900/60 p-4">
          <div className="mb-3 flex items-center justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold text-slate-100">
                Entity Classes ({entityNames.length})
              </h2>
              <p className="text-xs text-slate-400">
                Subclasses automatically support hierarchy-aware retrieval.
              </p>
            </div>
            {classSearch && (
              <span className="text-[11px] text-slate-400">
                Showing {filteredEntityNames.length}
              </span>
            )}
          </div>

          <form onSubmit={handleAddClass} className="mb-3 flex flex-wrap gap-2">
            <input
              type="text"
              value={newClassName}
              onChange={(e) => {
                setNewClassName(e.target.value);
                setClassFormError(null);
              }}
              placeholder="New class (e.g. Database)"
              aria-label="New class name"
              className="min-w-0 flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-sm text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
            />
            <select
              value={newClassParent}
              onChange={(e) => setNewClassParent(e.target.value)}
              aria-label="Parent class"
              className="max-w-44 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-200 focus:border-indigo-500 focus:outline-none"
            >
              <option value="">No parent</option>
              {entityNames.map((name) => (
                <option key={name} value={name}>
                  Parent: {name}
                </option>
              ))}
            </select>
            <button
              type="submit"
              className="inline-flex items-center gap-1 rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-indigo-500"
            >
              <Plus className="h-3.5 w-3.5" />
              Add Class
            </button>
          </form>
          {classFormError && <p className="mb-2 text-xs text-rose-400">{classFormError}</p>}

          {entityNames.length > 5 && (
            <div className="relative mb-3">
              <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-500" />
              <input
                type="search"
                value={classSearch}
                onChange={(e) => setClassSearch(e.target.value)}
                placeholder="Filter classes by name, parent, or definition..."
                aria-label="Filter entity classes"
                className="w-full rounded-lg border border-slate-800 bg-slate-950/90 py-1.5 pl-8 pr-3 text-xs text-slate-200 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
              />
            </div>
          )}

          <div className="flex max-h-[34rem] flex-col gap-2 overflow-y-auto pr-1">
            {filteredEntityNames.length === 0 ? (
              <p className="rounded-lg border border-dashed border-slate-800 py-6 text-center text-xs text-slate-500">
                {entityNames.length === 0
                  ? "No entity classes defined yet."
                  : "No classes match the current filter."}
              </p>
            ) : (
              filteredEntityNames.map((name) => {
                const spec = draft.entities[name] ?? {};
                const parents = spec.parents ?? [];
                const palette = classColor(name);
                const isSelected = selectedClass === name;
                const isExpanded = expandedClass === name || entityNames.length <= 6;
                const eligibleParents = entityNames.filter(
                  (cand) => cand !== name && !hasAncestor(draft.entities, cand, name),
                );
                const definition = spec.definition ?? spec.description;
                return (
                  <div
                    key={name}
                    onClick={() => setSelectedClass(name)}
                    className={cn(
                      "rounded-lg border p-2.5 transition",
                      isSelected
                        ? "border-indigo-400/70 bg-slate-800/80"
                        : "border-slate-800 bg-slate-950/60 hover:border-slate-700",
                    )}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex min-w-0 items-center gap-2">
                        {entityNames.length > 6 && (
                          <button
                            type="button"
                            onClick={(ev) => {
                              ev.stopPropagation();
                              setExpandedClass(isExpanded ? null : name);
                            }}
                            aria-label={`Toggle parents for ${name}`}
                            className="rounded p-0.5 text-slate-400 hover:bg-slate-800 hover:text-slate-200"
                          >
                            {isExpanded ? (
                              <ChevronDown className="h-3.5 w-3.5" />
                            ) : (
                              <ChevronRight className="h-3.5 w-3.5" />
                            )}
                          </button>
                        )}
                        <span className={cn("h-2.5 w-2.5 shrink-0 rounded-full", palette.dot)} />
                        <span className="truncate text-sm font-semibold text-slate-100">
                          {name}
                        </span>
                        {parents.length > 0 && (
                          <span className="truncate rounded bg-sky-500/15 px-1.5 py-0.5 text-[11px] text-sky-300">
                            ↳ {parents.join(", ")}
                          </span>
                        )}
                      </div>
                      <button
                        type="button"
                        onClick={(ev) => {
                          ev.stopPropagation();
                          handleDeleteClass(name);
                        }}
                        aria-label={`Delete class ${name}`}
                        className="shrink-0 rounded p-1 text-slate-500 transition hover:bg-rose-500/15 hover:text-rose-300"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>

                    {definition && (
                      <p className="mt-1 line-clamp-2 text-[11px] text-slate-400">{definition}</p>
                    )}

                    {isExpanded && eligibleParents.length > 0 && (
                      <div className="mt-2.5 flex flex-wrap items-center gap-1.5 border-t border-slate-800/70 pt-2">
                        <span className="text-[11px] text-slate-500">Parents:</span>
                        {eligibleParents.map((cand) => {
                          const active = parents.includes(cand);
                          return (
                            <button
                              key={cand}
                              type="button"
                              onClick={(ev) => {
                                ev.stopPropagation();
                                handleToggleParent(name, cand);
                              }}
                              className={cn(
                                "rounded-md border px-2 py-0.5 text-[11px] transition",
                                active
                                  ? "border-sky-500/50 bg-sky-500/15 text-sky-200"
                                  : "border-slate-800 bg-slate-900 text-slate-400 hover:border-slate-700 hover:text-slate-200",
                              )}
                            >
                              {cand}
                            </button>
                          );
                        })}
                      </div>
                    )}
                  </div>
                );
              })
            )}
          </div>
        </section>

        {/* Relations panel */}
        <section className="flex flex-col rounded-xl border border-slate-800 bg-slate-900/60 p-4">
          <div className="mb-3 flex items-center justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold text-slate-100">
                Relations ({relationNames.length})
              </h2>
              <p className="text-xs text-slate-400">
                Configure domain/range constraints and bounded reasoning axioms.
              </p>
            </div>
            {(relSearch || onlySelectedClassRels) && (
              <span className="text-[11px] text-slate-400">
                Showing {filteredRelationNames.length}
              </span>
            )}
          </div>

          <form onSubmit={handleAddRelation} className="mb-3 flex flex-col gap-2">
            <div className="flex gap-2">
              <input
                type="text"
                value={newRelName}
                onChange={(e) => {
                  setNewRelName(e.target.value);
                  setRelFormError(null);
                }}
                placeholder="New relation (e.g. CALLS)"
                aria-label="New relation name"
                className="min-w-0 flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-sm text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
              />
              <button
                type="submit"
                className="inline-flex items-center gap-1 rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-indigo-500"
              >
                <Plus className="h-3.5 w-3.5" />
                Add Relation
              </button>
            </div>
            <div className="flex items-center gap-2">
              <select
                value={newRelDomain}
                onChange={(e) => setNewRelDomain(e.target.value)}
                aria-label="New relation domain"
                className="min-w-0 flex-1 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-200 focus:border-indigo-500 focus:outline-none"
              >
                <option value="">Any domain (*)</option>
                {entityNames.map((cls) => (
                  <option key={cls} value={cls}>
                    {cls}
                  </option>
                ))}
              </select>
              <ArrowRight className="h-3.5 w-3.5 shrink-0 text-slate-500" />
              <select
                value={newRelRange}
                onChange={(e) => setNewRelRange(e.target.value)}
                aria-label="New relation range"
                className="min-w-0 flex-1 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-200 focus:border-indigo-500 focus:outline-none"
              >
                <option value="">Any range (*)</option>
                {entityNames.map((cls) => (
                  <option key={cls} value={cls}>
                    {cls}
                  </option>
                ))}
              </select>
            </div>
          </form>
          {relFormError && <p className="mb-2 text-xs text-rose-400">{relFormError}</p>}

          {relationNames.length > 5 && (
            <div className="mb-3 flex flex-wrap items-center gap-2">
              <div className="relative min-w-0 flex-1">
                <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-500" />
                <input
                  type="search"
                  value={relSearch}
                  onChange={(e) => setRelSearch(e.target.value)}
                  placeholder="Filter relations by name, domain, range..."
                  aria-label="Filter relations"
                  className="w-full rounded-lg border border-slate-800 bg-slate-950/90 py-1.5 pl-8 pr-3 text-xs text-slate-200 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
                />
              </div>
              {selectedClass && (
                <button
                  type="button"
                  onClick={() => setOnlySelectedClassRels((v) => !v)}
                  className={cn(
                    "inline-flex items-center gap-1 rounded-lg border px-2.5 py-1.5 text-[11px] font-medium transition",
                    onlySelectedClassRels
                      ? "border-indigo-500/60 bg-indigo-500/20 text-indigo-200"
                      : "border-slate-800 bg-slate-950 text-slate-400 hover:text-slate-200",
                  )}
                >
                  <Filter className="h-3 w-3" />
                  {selectedClass} only
                </button>
              )}
            </div>
          )}

          <div className="flex max-h-[34rem] flex-col gap-2 overflow-y-auto pr-1">
            {filteredRelationNames.length === 0 ? (
              <p className="rounded-lg border border-dashed border-slate-800 py-6 text-center text-xs text-slate-500">
                {relationNames.length === 0
                  ? "No relations defined yet."
                  : "No relations match the current filter."}
              </p>
            ) : (
              filteredRelationNames.map((relName) => {
                const spec = draft.relations[relName] ?? {};
                const isSelected = selectedRelation === relName;
                const isExpanded = expandedRel === relName || relationNames.length <= 8;
                const inverseOptions = relationNames.filter((r) => r !== relName);
                const domains = toTermList(spec.domain);
                const ranges = toTermList(spec.range);
                const definition = spec.definition ?? spec.description;
                return (
                  <div
                    key={relName}
                    onClick={() => setSelectedRelation(relName)}
                    className={cn(
                      "rounded-lg border p-2.5 transition",
                      isSelected
                        ? "border-indigo-400/70 bg-slate-800/80"
                        : "border-slate-800 bg-slate-950/60 hover:border-slate-700",
                    )}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex min-w-0 flex-wrap items-center gap-1.5">
                        {relationNames.length > 8 && (
                          <button
                            type="button"
                            onClick={(ev) => {
                              ev.stopPropagation();
                              setExpandedRel(isExpanded ? null : relName);
                            }}
                            aria-label={`Toggle details for ${relName}`}
                            className="rounded p-0.5 text-slate-400 hover:bg-slate-800 hover:text-slate-200"
                          >
                            {isExpanded ? (
                              <ChevronDown className="h-3.5 w-3.5" />
                            ) : (
                              <ChevronRight className="h-3.5 w-3.5" />
                            )}
                          </button>
                        )}
                        <span className="font-mono text-xs font-semibold text-indigo-300">
                          {relName}
                        </span>
                        <span className="text-[11px] text-slate-400">
                          {formatTermList(spec.domain)} → {formatTermList(spec.range)}
                        </span>
                        {spec.inverse_of && (
                          <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-indigo-200">
                            ↔ {spec.inverse_of}
                          </span>
                        )}
                        {spec.symmetric && (
                          <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 text-[10px] text-emerald-300">
                            sym
                          </span>
                        )}
                        {spec.transitive && (
                          <span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-[10px] text-amber-300">
                            trans
                          </span>
                        )}
                      </div>
                      <button
                        type="button"
                        onClick={(ev) => {
                          ev.stopPropagation();
                          handleDeleteRelation(relName);
                        }}
                        aria-label={`Delete relation ${relName}`}
                        className="shrink-0 rounded p-1 text-slate-500 transition hover:bg-rose-500/15 hover:text-rose-300"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>

                    {definition && (
                      <p className="mt-1 line-clamp-2 text-[11px] text-slate-400">{definition}</p>
                    )}

                    {isExpanded && (
                      <div className="mt-2.5 space-y-2.5 border-t border-slate-800/70 pt-2.5">
                        {domains.length <= 1 && ranges.length <= 1 ? (
                          <div className="grid grid-cols-2 gap-2">
                            <label className="flex flex-col gap-1 text-[11px] text-slate-400">
                              Domain
                              <select
                                value={domains[0] ?? ""}
                                onChange={(e) =>
                                  handleUpdateRelation(relName, {
                                    domain: e.target.value || undefined,
                                  })
                                }
                                className="rounded-md border border-slate-800 bg-slate-900 px-2 py-1 text-xs text-slate-200 focus:border-indigo-500 focus:outline-none"
                              >
                                <option value="">Any (*)</option>
                                {entityNames.map((cls) => (
                                  <option key={cls} value={cls}>
                                    {cls}
                                  </option>
                                ))}
                              </select>
                            </label>
                            <label className="flex flex-col gap-1 text-[11px] text-slate-400">
                              Range
                              <select
                                value={ranges[0] ?? ""}
                                onChange={(e) =>
                                  handleUpdateRelation(relName, {
                                    range: e.target.value || undefined,
                                  })
                                }
                                className="rounded-md border border-slate-800 bg-slate-900 px-2 py-1 text-xs text-slate-200 focus:border-indigo-500 focus:outline-none"
                              >
                                <option value="">Any (*)</option>
                                {entityNames.map((cls) => (
                                  <option key={cls} value={cls}>
                                    {cls}
                                  </option>
                                ))}
                              </select>
                            </label>
                          </div>
                        ) : (
                          <div className="space-y-2 text-[11px]">
                            <div>
                              <span className="text-slate-400">Domains (union):</span>
                              <div className="mt-1 flex flex-wrap gap-1">
                                {entityNames.map((cls) => {
                                  const active = domains.includes(cls);
                                  return (
                                    <button
                                      key={cls}
                                      type="button"
                                      onClick={(ev) => {
                                        ev.stopPropagation();
                                        handleToggleRelationEndpoint(relName, "domain", cls);
                                      }}
                                      className={cn(
                                        "rounded border px-1.5 py-0.5 text-[10px]",
                                        active
                                          ? "border-indigo-500/60 bg-indigo-500/20 text-indigo-200"
                                          : "border-slate-800 bg-slate-900 text-slate-400",
                                      )}
                                    >
                                      {cls}
                                    </button>
                                  );
                                })}
                              </div>
                            </div>
                            <div>
                              <span className="text-slate-400">Ranges (union):</span>
                              <div className="mt-1 flex flex-wrap gap-1">
                                {entityNames.map((cls) => {
                                  const active = ranges.includes(cls);
                                  return (
                                    <button
                                      key={cls}
                                      type="button"
                                      onClick={(ev) => {
                                        ev.stopPropagation();
                                        handleToggleRelationEndpoint(relName, "range", cls);
                                      }}
                                      className={cn(
                                        "rounded border px-1.5 py-0.5 text-[10px]",
                                        active
                                          ? "border-indigo-500/60 bg-indigo-500/20 text-indigo-200"
                                          : "border-slate-800 bg-slate-900 text-slate-400",
                                      )}
                                    >
                                      {cls}
                                    </button>
                                  );
                                })}
                              </div>
                            </div>
                          </div>
                        )}

                        <div className="flex flex-wrap items-center gap-3 text-xs">
                          <label className="flex items-center gap-1.5 text-[11px] text-slate-400">
                            Inverse of
                            <select
                              value={spec.inverse_of ?? ""}
                              onChange={(e) =>
                                handleUpdateRelation(relName, {
                                  inverse_of: e.target.value || undefined,
                                })
                              }
                              className="rounded border border-slate-800 bg-slate-900 px-1.5 py-0.5 text-[11px] text-slate-200"
                            >
                              <option value="">None</option>
                              {inverseOptions.map((opt) => (
                                <option key={opt} value={opt}>
                                  {opt}
                                </option>
                              ))}
                            </select>
                          </label>

                          <label className="inline-flex cursor-pointer items-center gap-1.5 text-[11px] text-slate-300">
                            <input
                              type="checkbox"
                              checked={Boolean(spec.symmetric)}
                              onChange={(e) =>
                                handleUpdateRelation(relName, { symmetric: e.target.checked })
                              }
                              className="rounded border-slate-700 bg-slate-900 accent-indigo-500"
                            />
                            Symmetric
                          </label>

                          <label className="inline-flex cursor-pointer items-center gap-1.5 text-[11px] text-slate-300">
                            <input
                              type="checkbox"
                              checked={Boolean(spec.transitive)}
                              onChange={(e) =>
                                handleUpdateRelation(relName, { transitive: e.target.checked })
                              }
                              className="rounded border-slate-700 bg-slate-900 accent-indigo-500"
                            />
                            Transitive
                          </label>
                        </div>
                      </div>
                    )}
                  </div>
                );
              })
            )}
          </div>
        </section>
      </div>

      {/* Validation issues */}
      {validationIssues.length > 0 && (
        <div
          role="alert"
          className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-3.5 text-xs text-rose-200"
        >
          <div className="flex items-center gap-2 font-semibold text-rose-300">
            <AlertCircle className="h-4 w-4" />
            Resolve {validationIssues.length} schema validation issue(s) before saving
          </div>
          <ul className="mt-1.5 list-disc space-y-0.5 pl-5 text-rose-200/90">
            {validationIssues.map((issue, idx) => (
              <li key={`${issue.path}-${idx}`}>{issue.message}</li>
            ))}
          </ul>
        </div>
      )}

      {/* Save / feedback bar */}
      <div className="sticky bottom-3 z-10 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-slate-900/95 px-4 py-3 shadow-xl backdrop-blur">
        <div className="flex items-center gap-2 text-xs">
          {toast ? (
            <span
              className={cn(
                "inline-flex items-center gap-1.5 font-medium",
                toast.kind === "ok" ? "text-emerald-300" : "text-rose-300",
              )}
            >
              {toast.kind === "ok" ? (
                <CheckCircle2 className="h-4 w-4" />
              ) : (
                <AlertCircle className="h-4 w-4" />
              )}
              {toast.text}
            </span>
          ) : isDirty ? (
            <span className="text-amber-300">Unsaved ontology changes</span>
          ) : (
            <span className="text-slate-400">Ontology is in sync with workspace</span>
          )}
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            disabled={!isDirty || saveMutation.isPending}
            onClick={handleRevert}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 px-3 py-1.5 text-xs font-medium text-slate-300 transition hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-40"
          >
            <RotateCcw className="h-3.5 w-3.5" />
            Revert
          </button>
          <button
            type="button"
            disabled={
              !isDirty ||
              validationIssues.length > 0 ||
              Boolean(jsonParseError) ||
              saveMutation.isPending
            }
            onClick={handleSave}
            className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-1.5 text-xs font-semibold text-white transition hover:bg-indigo-500 disabled:cursor-not-allowed disabled:opacity-40"
          >
            <Save className="h-3.5 w-3.5" />
            {saveMutation.isPending ? "Saving..." : "Apply Ontology"}
          </button>
        </div>
      </div>
        </>
      )}
    </div>
  );
}
