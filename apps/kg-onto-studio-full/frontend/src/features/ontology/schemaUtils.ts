import type { OntologyDict, OntologyEntitySpec, OntologyRelationSpec } from "../../api/types";

const ENTITY_NAME_RE = /^[A-Za-z][A-Za-z0-9_-]{0,63}$/;
const RELATION_NAME_RE = /^[A-Za-z][A-Za-z0-9_-]{0,63}$/;

export interface OntologyValidationIssue {
  path: string;
  message: string;
}

export function cloneOntology(src: OntologyDict): OntologyDict {
  const entities: Record<string, OntologyEntitySpec> = {};
  for (const [name, spec] of Object.entries(src.entities ?? {})) {
    const clean: OntologyEntitySpec = {};
    if (spec?.parents && spec.parents.length > 0) {
      clean.parents = [...spec.parents];
    }
    if (spec?.description) {
      clean.description = spec.description;
    }
    entities[name] = clean;
  }

  const relations: Record<string, OntologyRelationSpec> = {};
  for (const [name, spec] of Object.entries(src.relations ?? {})) {
    const clean: OntologyRelationSpec = {};
    if (spec?.domain) clean.domain = spec.domain;
    if (spec?.range) clean.range = spec.range;
    if (spec?.inverse_of) clean.inverse_of = spec.inverse_of;
    if (spec?.symmetric) clean.symmetric = true;
    if (spec?.transitive) clean.transitive = true;
    if (spec?.description) clean.description = spec.description;
    relations[name] = clean;
  }

  return { entities, relations };
}

export function canonicalOntologyJson(src: OntologyDict): string {
  const sortedEntities: Record<string, OntologyEntitySpec> = {};
  for (const key of Object.keys(src.entities ?? {}).sort()) {
    const spec = src.entities[key] ?? {};
    const norm: OntologyEntitySpec = {};
    const parents = [...(spec.parents ?? [])].filter(Boolean).sort();
    if (parents.length > 0) norm.parents = parents;
    if (spec.description) norm.description = spec.description;
    sortedEntities[key] = norm;
  }

  const sortedRelations: Record<string, OntologyRelationSpec> = {};
  for (const key of Object.keys(src.relations ?? {}).sort()) {
    const spec = src.relations[key] ?? {};
    const norm: OntologyRelationSpec = {};
    if (spec.domain) norm.domain = spec.domain;
    if (spec.range) norm.range = spec.range;
    if (spec.inverse_of) norm.inverse_of = spec.inverse_of;
    if (spec.symmetric) norm.symmetric = true;
    if (spec.transitive) norm.transitive = true;
    if (spec.description) norm.description = spec.description;
    sortedRelations[key] = norm;
  }

  return JSON.stringify({ entities: sortedEntities, relations: sortedRelations });
}

export function ontologyEquals(a: OntologyDict, b: OntologyDict): boolean {
  return canonicalOntologyJson(a) === canonicalOntologyJson(b);
}

export function hasAncestor(
  entities: Record<string, OntologyEntitySpec>,
  start: string,
  target: string,
): boolean {
  const visited = new Set<string>();
  const stack = [...(entities[start]?.parents ?? [])];
  while (stack.length > 0) {
    const current = stack.pop()!;
    if (current === target) return true;
    if (visited.has(current)) continue;
    visited.add(current);
    for (const parent of entities[current]?.parents ?? []) {
      stack.push(parent);
    }
  }
  return false;
}

export function validateOntologyDraft(draft: OntologyDict): OntologyValidationIssue[] {
  const issues: OntologyValidationIssue[] = [];
  const entityNames = new Set(Object.keys(draft.entities));
  const relationNames = new Set(Object.keys(draft.relations));

  for (const [name, spec] of Object.entries(draft.entities)) {
    if (!ENTITY_NAME_RE.test(name)) {
      issues.push({
        path: `entities.${name}`,
        message: `Entity class "${name}" must start with a letter and use letters, digits, _ or -.`,
      });
    }
    for (const parent of spec.parents ?? []) {
      if (parent === name) {
        issues.push({
          path: `entities.${name}.parents`,
          message: `Entity class "${name}" cannot inherit from itself.`,
        });
      } else if (!entityNames.has(parent)) {
        issues.push({
          path: `entities.${name}.parents`,
          message: `Entity class "${name}" references unknown parent "${parent}".`,
        });
      } else if (hasAncestor(draft.entities, parent, name)) {
        issues.push({
          path: `entities.${name}.parents`,
          message: `Inheritance cycle detected between "${name}" and "${parent}".`,
        });
      }
    }
  }

  for (const [name, spec] of Object.entries(draft.relations)) {
    if (!RELATION_NAME_RE.test(name)) {
      issues.push({
        path: `relations.${name}`,
        message: `Relation "${name}" must start with a letter and use letters, digits, _ or -.`,
      });
    }
    if (spec.domain && !entityNames.has(spec.domain)) {
      issues.push({
        path: `relations.${name}.domain`,
        message: `Relation "${name}" references unknown domain class "${spec.domain}".`,
      });
    }
    if (spec.range && !entityNames.has(spec.range)) {
      issues.push({
        path: `relations.${name}.range`,
        message: `Relation "${name}" references unknown range class "${spec.range}".`,
      });
    }
    if (spec.inverse_of) {
      if (spec.inverse_of === name) {
        issues.push({
          path: `relations.${name}.inverse_of`,
          message: `Relation "${name}" cannot be its own inverse (use symmetric instead).`,
        });
      } else if (!relationNames.has(spec.inverse_of)) {
        issues.push({
          path: `relations.${name}.inverse_of`,
          message: `Relation "${name}" declares unknown inverse "${spec.inverse_of}".`,
        });
      }
    }
  }

  return issues;
}

export function computeClassDepths(
  entities: Record<string, OntologyEntitySpec>,
): Record<string, number> {
  const depths: Record<string, number> = {};
  const visiting = new Set<string>();

  function depthOf(name: string): number {
    if (name in depths) return depths[name];
    if (visiting.has(name)) return 0;
    visiting.add(name);
    const parents = (entities[name]?.parents ?? []).filter((p) => p in entities);
    const d = parents.length === 0 ? 0 : 1 + Math.max(...parents.map(depthOf));
    visiting.delete(name);
    depths[name] = d;
    return d;
  }

  for (const name of Object.keys(entities)) {
    depthOf(name);
  }
  return depths;
}

export function isValidIdentifier(value: string): boolean {
  return ENTITY_NAME_RE.test(value.trim());
}
