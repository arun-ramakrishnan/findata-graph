"use strict";
(() => {
  var __defProp = Object.defineProperty;
  var __export = (target, all) => {
    for (var name in all)
      __defProp(target, name, { get: all[name], enumerable: true });
  };

  // src/core/dom.ts
  function getEl(id) {
    const node = document.getElementById(id);
    if (!node) {
      throw new Error(`expected element #${id} not found in DOM`);
    }
    return node;
  }
  function escapeHtml(text) {
    const div = document.createElement("div");
    div.textContent = text;
    return div.innerHTML;
  }
  function escapeAttr(text) {
    return text.replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  }

  // node_modules/valibot/dist/index.mjs
  var store$4;
  var DEFAULT_CONFIG = {
    lang: void 0,
    message: void 0,
    abortEarly: void 0,
    abortPipeEarly: void 0
  };
  // @__NO_SIDE_EFFECTS__
  function getGlobalConfig(config$1) {
    if (!config$1 && !store$4) return DEFAULT_CONFIG;
    return {
      lang: config$1?.lang ?? store$4?.lang,
      message: config$1?.message,
      abortEarly: config$1?.abortEarly ?? store$4?.abortEarly,
      abortPipeEarly: config$1?.abortPipeEarly ?? store$4?.abortPipeEarly
    };
  }
  var store$3;
  // @__NO_SIDE_EFFECTS__
  function getGlobalMessage(lang2) {
    return store$3?.get(lang2);
  }
  var store$2;
  // @__NO_SIDE_EFFECTS__
  function getSchemaMessage(lang2) {
    return store$2?.get(lang2);
  }
  var store$1;
  // @__NO_SIDE_EFFECTS__
  function getSpecificMessage(reference, lang2) {
    return store$1?.get(reference)?.get(lang2);
  }
  // @__NO_SIDE_EFFECTS__
  function _stringify(input) {
    const type = typeof input;
    if (type === "string") return `"${input}"`;
    if (type === "number" || type === "bigint" || type === "boolean") return `${input}`;
    if (type === "object" || type === "function") return (input && Object.getPrototypeOf(input)?.constructor?.name) ?? "null";
    return type;
  }
  function _addIssue(context, label, dataset, config$1, other) {
    const input = other && "input" in other ? other.input : dataset.value;
    const expected = other?.expected ?? context.expects ?? null;
    const received = other?.received ?? /* @__PURE__ */ _stringify(input);
    const issue = {
      kind: context.kind,
      type: context.type,
      input,
      expected,
      received,
      message: `Invalid ${label}: ${expected ? `Expected ${expected} but r` : "R"}eceived ${received}`,
      requirement: context.requirement,
      path: other?.path,
      issues: other?.issues,
      lang: config$1.lang,
      abortEarly: config$1.abortEarly,
      abortPipeEarly: config$1.abortPipeEarly
    };
    const isSchema = context.kind === "schema";
    const message$1 = other?.message ?? context.message ?? /* @__PURE__ */ getSpecificMessage(context.reference, issue.lang) ?? (isSchema ? /* @__PURE__ */ getSchemaMessage(issue.lang) : null) ?? config$1.message ?? /* @__PURE__ */ getGlobalMessage(issue.lang);
    if (message$1 !== void 0) issue.message = typeof message$1 === "function" ? message$1(issue) : message$1;
    if (isSchema) dataset.typed = false;
    if (dataset.issues) dataset.issues.push(issue);
    else dataset.issues = [issue];
  }
  // @__NO_SIDE_EFFECTS__
  function _isSameValueZero(value1, value2) {
    return value1 === value2 || Number.isNaN(value1) && Number.isNaN(value2);
  }
  // @__NO_SIDE_EFFECTS__
  function _isValidObjectKey(object$1, key) {
    return Object.prototype.hasOwnProperty.call(object$1, key) && key !== "__proto__" && key !== "prototype" && key !== "constructor";
  }
  // @__NO_SIDE_EFFECTS__
  function _joinExpects(values$1, separator) {
    const list = [...new Set(values$1)];
    if (list.length > 1) return `(${list.join(` ${separator} `)})`;
    return list[0] ?? "never";
  }
  function _standardSchema(schema) {
    schema["~standard"] = {
      version: 1,
      vendor: "valibot",
      validate: (value$1) => schema["~run"]({ value: value$1 }, /* @__PURE__ */ getGlobalConfig())
    };
    return schema;
  }
  // @__NO_SIDE_EFFECTS__
  function getDotPath(issue) {
    if (issue.path) {
      let key = "";
      let separator = "";
      for (const item of issue.path) if (typeof item.key === "string" || typeof item.key === "number") {
        key += `${separator}${item.key}`;
        separator = ".";
      } else return null;
      return key;
    }
    return null;
  }
  // @__NO_SIDE_EFFECTS__
  function getFallback(schema, dataset, config$1) {
    return typeof schema.fallback === "function" ? schema.fallback(dataset, config$1) : schema.fallback;
  }
  // @__NO_SIDE_EFFECTS__
  function getDefault(schema, dataset, config$1) {
    return typeof schema.default === "function" ? schema.default(dataset, config$1) : schema.default;
  }
  // @__NO_SIDE_EFFECTS__
  function array(item, message$1) {
    return _standardSchema({
      kind: "schema",
      type: "array",
      reference: array,
      expects: "Array",
      async: false,
      item,
      message: message$1,
      "~run"(dataset, config$1) {
        const input = dataset.value;
        if (Array.isArray(input)) {
          dataset.typed = true;
          dataset.value = [];
          for (let key = 0; key < input.length; key++) {
            const value$1 = input[key];
            const itemDataset = this.item["~run"]({ value: value$1 }, config$1);
            if (itemDataset.issues) {
              const pathItem = {
                type: "array",
                origin: "value",
                input,
                key,
                value: value$1
              };
              for (const issue of itemDataset.issues) {
                if (issue.path) issue.path.unshift(pathItem);
                else issue.path = [pathItem];
                dataset.issues?.push(issue);
              }
              if (!dataset.issues) dataset.issues = itemDataset.issues;
              if (config$1.abortEarly) {
                dataset.typed = false;
                break;
              }
            }
            if (!itemDataset.typed) dataset.typed = false;
            dataset.value.push(itemDataset.value);
          }
        } else _addIssue(this, "type", dataset, config$1);
        return dataset;
      }
    });
  }
  // @__NO_SIDE_EFFECTS__
  function boolean(message$1) {
    return _standardSchema({
      kind: "schema",
      type: "boolean",
      reference: boolean,
      expects: "boolean",
      async: false,
      message: message$1,
      "~run"(dataset, config$1) {
        if (typeof dataset.value === "boolean") dataset.typed = true;
        else _addIssue(this, "type", dataset, config$1);
        return dataset;
      }
    });
  }
  // @__NO_SIDE_EFFECTS__
  function literal(literal_, message$1) {
    return _standardSchema({
      kind: "schema",
      type: "literal",
      reference: literal,
      expects: /* @__PURE__ */ _stringify(literal_),
      async: false,
      literal: literal_,
      message: message$1,
      "~run"(dataset, config$1) {
        if (/* @__PURE__ */ _isSameValueZero(dataset.value, this.literal)) dataset.typed = true;
        else _addIssue(this, "type", dataset, config$1);
        return dataset;
      }
    });
  }
  // @__NO_SIDE_EFFECTS__
  function nullable(wrapped, default_) {
    return _standardSchema({
      kind: "schema",
      type: "nullable",
      reference: nullable,
      expects: `(${wrapped.expects} | null)`,
      async: false,
      wrapped,
      default: default_,
      "~run"(dataset, config$1) {
        if (dataset.value === null) {
          if (this.default !== void 0) dataset.value = /* @__PURE__ */ getDefault(this, dataset, config$1);
          if (dataset.value === null) {
            dataset.typed = true;
            return dataset;
          }
        }
        return this.wrapped["~run"](dataset, config$1);
      }
    });
  }
  // @__NO_SIDE_EFFECTS__
  function number(message$1) {
    return _standardSchema({
      kind: "schema",
      type: "number",
      reference: number,
      expects: "number",
      async: false,
      message: message$1,
      "~run"(dataset, config$1) {
        if (typeof dataset.value === "number" && !isNaN(dataset.value)) dataset.typed = true;
        else _addIssue(this, "type", dataset, config$1);
        return dataset;
      }
    });
  }
  // @__NO_SIDE_EFFECTS__
  function object(entries$1, message$1) {
    return _standardSchema({
      kind: "schema",
      type: "object",
      reference: object,
      expects: "Object",
      async: false,
      entries: entries$1,
      message: message$1,
      "~run"(dataset, config$1) {
        const input = dataset.value;
        if (input && typeof input === "object") {
          dataset.typed = true;
          dataset.value = {};
          for (const key in this.entries) {
            const valueSchema = this.entries[key];
            const isKeyPresent = key in input;
            if (isKeyPresent || (valueSchema.type === "exact_optional" || valueSchema.type === "optional" || valueSchema.type === "nullish") && valueSchema.default !== void 0) {
              const value$1 = isKeyPresent ? input[key] : /* @__PURE__ */ getDefault(valueSchema);
              const valueDataset = valueSchema["~run"]({ value: value$1 }, config$1);
              if (valueDataset.issues) {
                const pathItem = {
                  type: "object",
                  origin: "value",
                  input,
                  key,
                  value: value$1
                };
                for (const issue of valueDataset.issues) {
                  if (issue.path) issue.path.unshift(pathItem);
                  else issue.path = [pathItem];
                  dataset.issues?.push(issue);
                }
                if (!dataset.issues) dataset.issues = valueDataset.issues;
                if (config$1.abortEarly) {
                  dataset.typed = false;
                  break;
                }
              }
              if (!valueDataset.typed) dataset.typed = false;
              dataset.value[key] = valueDataset.value;
            } else if (valueSchema.fallback !== void 0) dataset.value[key] = /* @__PURE__ */ getFallback(valueSchema);
            else if (valueSchema.type !== "exact_optional" && valueSchema.type !== "optional" && valueSchema.type !== "nullish") {
              _addIssue(this, "key", dataset, config$1, {
                input: void 0,
                expected: `"${key}"`,
                path: [{
                  type: "object",
                  origin: "key",
                  input,
                  key,
                  value: input[key]
                }]
              });
              if (config$1.abortEarly) break;
            }
          }
        } else _addIssue(this, "type", dataset, config$1);
        return dataset;
      }
    });
  }
  // @__NO_SIDE_EFFECTS__
  function optional(wrapped, default_) {
    return _standardSchema({
      kind: "schema",
      type: "optional",
      reference: optional,
      expects: `(${wrapped.expects} | undefined)`,
      async: false,
      wrapped,
      default: default_,
      "~run"(dataset, config$1) {
        if (dataset.value === void 0) {
          if (this.default !== void 0) dataset.value = /* @__PURE__ */ getDefault(this, dataset, config$1);
          if (dataset.value === void 0) {
            dataset.typed = true;
            return dataset;
          }
        }
        return this.wrapped["~run"](dataset, config$1);
      }
    });
  }
  // @__NO_SIDE_EFFECTS__
  function picklist(options, message$1) {
    return _standardSchema({
      kind: "schema",
      type: "picklist",
      reference: picklist,
      expects: /* @__PURE__ */ _joinExpects(options.map(_stringify), "|"),
      async: false,
      options,
      message: message$1,
      "~run"(dataset, config$1) {
        if (this.options.includes(dataset.value)) dataset.typed = true;
        else _addIssue(this, "type", dataset, config$1);
        return dataset;
      }
    });
  }
  // @__NO_SIDE_EFFECTS__
  function record(key, value$1, message$1) {
    return _standardSchema({
      kind: "schema",
      type: "record",
      reference: record,
      expects: "Object",
      async: false,
      key,
      value: value$1,
      message: message$1,
      "~run"(dataset, config$1) {
        const input = dataset.value;
        if (input && typeof input === "object") {
          dataset.typed = true;
          dataset.value = {};
          for (const entryKey in input) if (/* @__PURE__ */ _isValidObjectKey(input, entryKey)) {
            const entryValue = input[entryKey];
            const keyDataset = this.key["~run"]({ value: entryKey }, config$1);
            if (keyDataset.issues) {
              const pathItem = {
                type: "object",
                origin: "key",
                input,
                key: entryKey,
                value: entryValue
              };
              for (const issue of keyDataset.issues) {
                issue.path = [pathItem];
                dataset.issues?.push(issue);
              }
              if (!dataset.issues) dataset.issues = keyDataset.issues;
              if (config$1.abortEarly) {
                dataset.typed = false;
                break;
              }
            }
            const valueDataset = this.value["~run"]({ value: entryValue }, config$1);
            if (valueDataset.issues) {
              const pathItem = {
                type: "object",
                origin: "value",
                input,
                key: entryKey,
                value: entryValue
              };
              for (const issue of valueDataset.issues) {
                if (issue.path) issue.path.unshift(pathItem);
                else issue.path = [pathItem];
                dataset.issues?.push(issue);
              }
              if (!dataset.issues) dataset.issues = valueDataset.issues;
              if (config$1.abortEarly) {
                dataset.typed = false;
                break;
              }
            }
            if (!keyDataset.typed || !valueDataset.typed) dataset.typed = false;
            if (keyDataset.typed) dataset.value[keyDataset.value] = valueDataset.value;
          }
        } else _addIssue(this, "type", dataset, config$1);
        return dataset;
      }
    });
  }
  // @__NO_SIDE_EFFECTS__
  function string(message$1) {
    return _standardSchema({
      kind: "schema",
      type: "string",
      reference: string,
      expects: "string",
      async: false,
      message: message$1,
      "~run"(dataset, config$1) {
        if (typeof dataset.value === "string") dataset.typed = true;
        else _addIssue(this, "type", dataset, config$1);
        return dataset;
      }
    });
  }
  // @__NO_SIDE_EFFECTS__
  function tuple(items, message$1) {
    return _standardSchema({
      kind: "schema",
      type: "tuple",
      reference: tuple,
      expects: "Array",
      async: false,
      items,
      message: message$1,
      "~run"(dataset, config$1) {
        const input = dataset.value;
        if (Array.isArray(input)) {
          dataset.typed = true;
          dataset.value = [];
          for (let key = 0; key < this.items.length; key++) {
            const value$1 = input[key];
            const itemDataset = this.items[key]["~run"]({ value: value$1 }, config$1);
            if (itemDataset.issues) {
              const pathItem = {
                type: "array",
                origin: "value",
                input,
                key,
                value: value$1
              };
              for (const issue of itemDataset.issues) {
                if (issue.path) issue.path.unshift(pathItem);
                else issue.path = [pathItem];
                dataset.issues?.push(issue);
              }
              if (!dataset.issues) dataset.issues = itemDataset.issues;
              if (config$1.abortEarly) {
                dataset.typed = false;
                break;
              }
            }
            if (!itemDataset.typed) dataset.typed = false;
            dataset.value.push(itemDataset.value);
          }
        } else _addIssue(this, "type", dataset, config$1);
        return dataset;
      }
    });
  }
  // @__NO_SIDE_EFFECTS__
  function _subIssues(datasets) {
    let issues;
    if (datasets) for (const dataset of datasets) if (issues) for (const issue of dataset.issues) issues.push(issue);
    else issues = dataset.issues;
    return issues;
  }
  // @__NO_SIDE_EFFECTS__
  function union(options, message$1) {
    return _standardSchema({
      kind: "schema",
      type: "union",
      reference: union,
      expects: /* @__PURE__ */ _joinExpects(options.map((option) => option.expects), "|"),
      async: false,
      options,
      message: message$1,
      "~run"(dataset, config$1) {
        let validDataset;
        let typedDatasets;
        let untypedDatasets;
        for (const schema of this.options) {
          const optionDataset = schema["~run"]({ value: dataset.value }, config$1);
          if (optionDataset.typed) if (optionDataset.issues) if (typedDatasets) typedDatasets.push(optionDataset);
          else typedDatasets = [optionDataset];
          else {
            validDataset = optionDataset;
            break;
          }
          else if (untypedDatasets) untypedDatasets.push(optionDataset);
          else untypedDatasets = [optionDataset];
        }
        if (validDataset) return validDataset;
        if (typedDatasets) {
          if (typedDatasets.length === 1) return typedDatasets[0];
          _addIssue(this, "type", dataset, config$1, { issues: /* @__PURE__ */ _subIssues(typedDatasets) });
          dataset.typed = true;
        } else if (untypedDatasets?.length === 1) return untypedDatasets[0];
        else _addIssue(this, "type", dataset, config$1, { issues: /* @__PURE__ */ _subIssues(untypedDatasets) });
        return dataset;
      }
    });
  }
  // @__NO_SIDE_EFFECTS__
  function unknown() {
    return _standardSchema({
      kind: "schema",
      type: "unknown",
      reference: unknown,
      expects: "unknown",
      async: false,
      "~run"(dataset) {
        dataset.typed = true;
        return dataset;
      }
    });
  }
  // @__NO_SIDE_EFFECTS__
  function safeParse(schema, input, config$1) {
    const dataset = schema["~run"]({ value: input }, /* @__PURE__ */ getGlobalConfig(config$1));
    return {
      typed: dataset.typed,
      success: !dataset.issues,
      output: dataset.value,
      issues: dataset.issues
    };
  }

  // types/schemas_valibot.ts
  var ErrorResponseSchema = object({ error: string() });
  var SectorEntitySchema = object({
    name: string(),
    file_path: string(),
    frontmatter: record(string(), unknown()),
    content: string()
  });
  var SuperSectorSchema = object({ name: string(), sectors: array(string()) });
  var SectorsResponseSchema = object({
    classifications: array(string()),
    sector_entities: array(SectorEntitySchema),
    super_sectors: array(SuperSectorSchema)
  });
  var StatsResponseSchema = object({
    entity_counts: record(string(), number()),
    top_sectors: record(string(), number()),
    market_cap_counts: record(string(), number()),
    total_entities: number()
  });
  var EntityListItemSchema = object({
    name: string(),
    entity_type: string(),
    sector_classification: nullable(string()),
    market_cap: nullable(string()),
    enhanced_tags: array(string()),
    file_path: nullable(string())
  });
  var EntityDetailSchema = object({
    frontmatter: optional(record(string(), unknown())),
    content: optional(string()),
    raw_content: optional(string()),
    name: string(),
    entity_type: string(),
    sector_classification: nullable(string()),
    market_cap: nullable(string()),
    enhanced_tags: array(string()),
    file_path: nullable(string())
  });
  var SearchResultSchema = object({
    doc_type: string(),
    file_path: string(),
    title: nullable(string()),
    sector: nullable(string()),
    section_title: nullable(string()),
    snippet: string(),
    similarity: nullable(number())
  });
  var SearchResponseSchema = object({
    results: array(SearchResultSchema),
    total_count: number(),
    limit: number(),
    offset: number()
  });
  var GraphRefreshResponseSchema = object({
    status: picklist(["ok", "error"]),
    message: string()
  });
  var CompanyNeighborsSchema = object({
    entity_type: literal("company"),
    company: string(),
    as_of: nullable(string()),
    file_path: nullable(string()),
    sector: nullable(string()),
    peers: array(string()),
    jv_partners: array(object({ partner: string(), venture: string() })),
    group_siblings: array(string()),
    acquired: array(object({ name: string(), year: union([string(), number()]) })),
    subsidiary_of: nullable(string()),
    suppliers: array(string()),
    customers: array(string()),
    semantic_peers: optional(array(string())),
    invested_by: optional(
      array(
        object({
          institution: string(),
          pctHeld: optional(number()),
          shares: optional(number())
        })
      )
    )
  });
  var SectorNeighborsSchema = object({
    entity_type: literal("sector"),
    sector: string(),
    file_path: nullable(string()),
    members: array(string()),
    member_count: number(),
    market_cap_counts: record(string(), number())
  });
  var SuperSectorNeighborsSchema = object({
    entity_type: literal("super_sector"),
    super_sector: string(),
    file_path: nullable(string()),
    sectors: array(string()),
    sector_count: number()
  });
  var SubSectorNeighborsSchema = object({
    entity_type: literal("sub_sector"),
    sub_sector: string(),
    parent_sector: nullable(string())
  });
  var ThemeNeighborsSchema = object({
    entity_type: literal("theme"),
    theme: string(),
    file_path: nullable(string()),
    members: array(string()),
    member_count: number()
  });
  var ShortestHopSchema = object({ name: string(), hop: number() });
  var ShortestPathResponseSchema = object({
    source: string(),
    target: string(),
    path: nullable(array(ShortestHopSchema)),
    hops: nullable(number()),
    as_of: nullable(string())
  });
  var EventItemSchema = object({
    event_type: string(),
    event_date: nullable(string()),
    period: nullable(string()),
    date_precision: nullable(string()),
    magnitude: nullable(string()),
    counterparty: nullable(string()),
    source_quote: nullable(string()),
    as_of_edition: nullable(string())
  });
  var EventsResponseSchema = object({
    entity: string(),
    entity_type: string(),
    file_path: nullable(string()),
    event_count: number(),
    events: array(EventItemSchema)
  });
  var DocItemSchema = object({
    path: string(),
    name: string(),
    section: string(),
    title: string(),
    size_bytes: number(),
    mtime: number()
  });
  var DocsResponseSchema = object({ docs: array(DocItemSchema) });
  var DocContentResponseSchema = object({
    path: string(),
    name: string(),
    section: string(),
    title: string(),
    content: string(),
    size_bytes: number(),
    mtime: number()
  });
  var DocSearchHitSchema = object({
    path: string(),
    name: string(),
    section: string(),
    title: string(),
    section_title: string(),
    anchor: nullable(number()),
    snippet: string(),
    score: number(),
    similarity: optional(nullable(number()))
  });
  var DocSearchResponseSchema = object({
    query: string(),
    mode: picklist(["hybrid", "bm25", "scan"]),
    stale: boolean(),
    results: array(DocSearchHitSchema)
  });
  var ScriptSearchHitSchema = object({
    path: string(),
    title: string(),
    kind: picklist(["script", "test", "make", "mojo", "ts"]),
    area: nullable(string()),
    purpose: nullable(string()),
    snippet: string(),
    score: number(),
    similarity: nullable(number())
  });
  var ScriptSearchResponseSchema = object({
    query: string(),
    mode: picklist(["hybrid", "bm25", "vector"]),
    stale: boolean(),
    results: array(ScriptSearchHitSchema)
  });
  var GraphCloudNodeSchema = object({
    id: string(),
    label: string(),
    entity_type: string()
  });
  var GraphCloudEdgeSchema = object({
    source: string(),
    target: string(),
    edge_type: string()
  });
  var RelationshipTypeSummarySchema = object({
    edge_type: string(),
    count: number(),
    symmetric: boolean(),
    semantics: string()
  });
  var GraphCloudResponseSchema = object({
    nodes: array(GraphCloudNodeSchema),
    edges: array(GraphCloudEdgeSchema),
    relationship_types: array(RelationshipTypeSummarySchema),
    total_nodes: number(),
    total_edges: number()
  });
  var GraphPositionsResponseSchema = object({
    positions: nullable(record(string(), tuple([number(), number()]))),
    edge_set_hash: string(),
    engine: string(),
    engine_params: record(string(), unknown()),
    computed_at: string(),
    node_count: number(),
    edge_count: number(),
    recomputed: optional(boolean())
  });
  var GraphStructureSchema = object({
    density: nullable(number()),
    diameter: nullable(number()),
    radius: nullable(number()),
    avg_path_length: nullable(number()),
    transitivity: nullable(number()),
    triangles: nullable(number()),
    avg_clustering: nullable(number()),
    assortativity: nullable(number())
  });
  var GraphStatsResponseSchema = object({
    structure: nullable(GraphStructureSchema),
    structure_exact: nullable(record(string(), number())),
    entities: object({ total: number(), by_type: record(string(), number()) }),
    edges: object({ total: number(), by_type: record(string(), number()) }),
    sectors: object({
      count: number(),
      top: array(object({ sector: string(), n: number() })),
      size_distribution: object({ min: number(), max: number(), mean: number() })
    }),
    hygiene: object({
      orphan_companies: number(),
      no_ticker: number(),
      self_loops: number(),
      orphan_edges: number(),
      conflicting_market_cap: number()
    }),
    staleness: object({
      stale: boolean(),
      most_recent_entity_update: nullable(string()),
      most_recent_analytics_compute: nullable(string())
    })
  });
  var MetricGroupSchema = object({
    label: number(),
    size: number(),
    members: array(string())
  });
  var MetricGroupsResponseSchema = object({
    metric: string(),
    total: number(),
    groups: array(MetricGroupSchema),
    modularity: optional(number())
  });
  var MetricRankedRowSchema = object({ entity: string(), value: number() });
  var MetricRankedResponseSchema = object({
    metric: string(),
    total: number(),
    ranked: array(MetricRankedRowSchema)
  });
  var MetricSeedsResponseSchema = object({
    metric: string(),
    total: number(),
    seeds: array(string())
  });
  var LinkPredictionCandidateSchema = object({ name: string(), score: number() });
  var LinkPredictionEntitySchema = object({
    entity: string(),
    method: string(),
    edge_types: array(string()),
    best_score: number(),
    candidates: array(LinkPredictionCandidateSchema)
  });
  var LinkPredictionResponseSchema = object({
    metric: string(),
    total: number(),
    entities: array(LinkPredictionEntitySchema)
  });
  var SuggestionRowSchema = object({
    source: string(),
    target: string(),
    score: number(),
    edition: nullable(string())
  });
  var SuggestionsResponseSchema = object({
    method: string(),
    top: number(),
    suggestions: array(SuggestionRowSchema)
  });
  var NearDuplicatePairSchema = object({
    path_a: string(),
    path_b: string(),
    title_a: string(),
    title_b: string(),
    similarity: number()
  });
  var NearDuplicatesResponseSchema = object({
    doc_type: string(),
    min_sim: number(),
    pairs: array(NearDuplicatePairSchema)
  });
  var CoMentionRowSchema = object({ entity: string(), co_mentions: number() });
  var CoMentionsResponseSchema = object({ ranked: array(CoMentionRowSchema) });
  var SectorBridgeSchema = object({
    edge_type: string(),
    sector_a: string(),
    sector_b: string(),
    count: number()
  });
  var BridgesResponseSchema = object({ bridges: array(SectorBridgeSchema) });
  var YearEdgeCountSchema = object({
    year: string(),
    edge_type: string(),
    count: number()
  });
  var EdgesByYearResponseSchema = object({ timeline: array(YearEdgeCountSchema) });
  var VaultEntitySchema = object({
    name: string(),
    entity_type: string(),
    sector_classification: nullable(string()),
    market_cap: nullable(string()),
    enhanced_tags: array(string()),
    file_path: nullable(string())
  });
  var EntityDetailResponseSchema = object({
    name: string(),
    entity_type: string(),
    sector_classification: nullable(string()),
    market_cap: nullable(string()),
    enhanced_tags: array(string()),
    file_path: nullable(string()),
    frontmatter: record(string(), unknown()),
    content: string(),
    raw_content: string()
  });
  var SimilarNeighborSchema = object({
    file_path: string(),
    title: string(),
    similarity: number()
  });
  var SimilarNotesResponseSchema = object({
    note: string(),
    k: number(),
    doc_type: nullable(string()),
    neighbors: array(SimilarNeighborSchema)
  });
  var EditionCompaniesResponseSchema = object({
    edition: string(),
    k: number(),
    companies: array(SimilarNeighborSchema)
  });
  var SemanticNeighborSchema = object({
    name: string(),
    sector: nullable(string()),
    similarity: number()
  });
  var SemanticResponseSchema = object({
    company: string(),
    k: number(),
    metric: string(),
    cross_sector: boolean(),
    neighbors: array(SemanticNeighborSchema)
  });
  var HyperFamilyCountSchema = object({ edge_type: string(), n: number() });
  var HyperTopEdgeSchema = object({
    edge_type: string(),
    label: string(),
    members: number()
  });
  var HyperBlocksSchema = object({ n: number(), largest: number() });
  var HyperStructureResponseSchema = object({
    n_hyperedges: number(),
    n_incidences: number(),
    families: array(HyperFamilyCountSchema),
    top: array(HyperTopEdgeSchema),
    blocks: nullable(HyperBlocksSchema),
    min_k: optional(number()),
    dropped: optional(number())
  });
  var HyperEdgeMemberSchema = object({
    name: string(),
    role: nullable(string()),
    valid_from: nullable(string())
  });
  var HyperEdgeResponseSchema = object({
    edge_type: string(),
    label: string(),
    members: array(HyperEdgeMemberSchema),
    min_k: optional(number()),
    dropped: optional(number())
  });
  var HyperNeighborEdgeSchema = object({
    edge_type: string(),
    label: string(),
    role: nullable(string())
  });
  var HyperCoMemberSchema = object({ name: string(), shared: number() });
  var HyperNeighborsResponseSchema = object({
    entity: string(),
    hyperedges: array(HyperNeighborEdgeSchema),
    co_members: array(HyperCoMemberSchema),
    min_k: optional(number()),
    dropped: optional(number())
  });
  var EntitiesResponseSchema = object({
    entities: array(VaultEntitySchema),
    total_count: number(),
    limit: number(),
    offset: number()
  });

  // types/guards.ts
  var isEventsResponse = (value) => {
    const result = safeParse(EventsResponseSchema, value);
    if (result.success) return null;
    const issue = result.issues[0];
    const where = getDotPath(issue) ?? "(root)";
    return `${where}: ${issue.message}`;
  };
  var isEntityDetailResponse = (value) => {
    const result = safeParse(EntityDetailResponseSchema, value);
    if (result.success) return null;
    const issue = result.issues[0];
    const where = getDotPath(issue) ?? "(root)";
    return `${where}: ${issue.message}`;
  };
  var isSimilarNotesResponse = (value) => {
    const result = safeParse(SimilarNotesResponseSchema, value);
    if (result.success) return null;
    const issue = result.issues[0];
    const where = getDotPath(issue) ?? "(root)";
    return `${where}: ${issue.message}`;
  };
  var isSemanticResponse = (value) => {
    const result = safeParse(SemanticResponseSchema, value);
    if (result.success) return null;
    const issue = result.issues[0];
    const where = getDotPath(issue) ?? "(root)";
    return `${where}: ${issue.message}`;
  };
  var isEntitiesResponse = (value) => {
    const result = safeParse(EntitiesResponseSchema, value);
    if (result.success) return null;
    const issue = result.issues[0];
    const where = getDotPath(issue) ?? "(root)";
    return `${where}: ${issue.message}`;
  };

  // src/core/api.ts
  var ApiError = class extends Error {
    constructor(status, message) {
      super(message);
      this.status = status;
    }
  };
  var ShapeError = class extends Error {
    constructor(endpoint, detail) {
      super(`${endpoint}: ${detail}`);
      this.endpoint = endpoint;
      this.detail = detail;
    }
  };
  function extractErrorMessage(body, fallback) {
    if (body && typeof body === "object" && "error" in body) {
      const err = body.error;
      if (typeof err === "string" && err) return err;
    }
    return fallback;
  }
  async function fetchJson(url, guard, init) {
    const response = await fetch(url);
    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      throw new ApiError(
        response.status,
        extractErrorMessage(body, response.statusText || `HTTP ${response.status}`)
      );
    }
    const data = await response.json();
    if (guard) {
      const violation = guard(data);
      if (violation) throw new ShapeError(url, violation);
    }
    return data;
  }

  // src/core/reader.ts
  var SERIES_LABELS = {
    The_Chatter: "The Chatter",
    Points_And_Figures: "Points & Figures",
    The_PlotLines: "The Plotlines"
  };
  var WIKILINK_RE = /\[\[([^\[\]|]+?)(?:#[^\[\]|]*)?(?:\|([^\[\]]+?))?\]\]/g;
  var CHIP_KEYS = ["ticker", "sector", "industry", "market_cap", "created", "last_modified"];
  function seriesLabel(filePath) {
    return filePath ? SERIES_LABELS[filePath.split("/")[1]] : void 0;
  }
  function readerTitle(entity) {
    return fmString(entity.frontmatter, "title") ?? entity.name.replace(/_/g, " ");
  }
  function editionBits(entity) {
    const fm = entity.frontmatter;
    const bits = [];
    const publisher = fmPublisher(fm);
    if (publisher) bits.push(escapeHtml(publisher));
    const generated = fmGeneratedAt(fm);
    if (generated) bits.push(`generated ${escapeHtml(generated)}`);
    const stale = fmScalar(fm, "stale_after");
    if (stale) bits.push(`fresh through ${escapeHtml(stale)}`);
    return bits;
  }
  function chipSpans(entity) {
    const fm = entity.frontmatter;
    const chips = [
      `<span class="fm-chip fm-type">${escapeHtml(entity.entity_type.replace(/_/g, " "))}</span>`
    ];
    for (const key of CHIP_KEYS) {
      const value = fmScalar(fm, key);
      if (value) {
        chips.push(
          `<span class="fm-chip"><b>${escapeHtml(key.replace(/_/g, " "))}</b>${escapeHtml(value)}</span>`
        );
      }
    }
    return chips.join("");
  }
  function buildWikilinkIndex(entities) {
    const index = /* @__PURE__ */ new Map();
    for (const entity of entities) {
      if (!entity.file_path) continue;
      const stem = (entity.file_path.split("/").pop() || "").replace(/\.md$/i, "");
      if (stem && !index.has(stem)) index.set(stem, entity.file_path);
      if (entity.name && !index.has(entity.name)) index.set(entity.name, entity.file_path);
    }
    return index;
  }
  function linkifyWikilinks(root, index, hrefFor) {
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
      acceptNode(node) {
        let parent = node.parentElement;
        while (parent && parent !== root) {
          const tag = parent.nodeName;
          if (tag === "CODE" || tag === "PRE" || tag === "A" || tag === "SCRIPT") {
            return NodeFilter.FILTER_REJECT;
          }
          parent = parent.parentElement;
        }
        return node.nodeValue && node.nodeValue.includes("[[") ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_SKIP;
      }
    });
    const targets = [];
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      targets.push(n);
    }
    for (const textNode of targets) {
      const text = textNode.nodeValue || "";
      WIKILINK_RE.lastIndex = 0;
      if (!WIKILINK_RE.test(text)) continue;
      const fragment = document.createDocumentFragment();
      let cursor = 0;
      let match;
      WIKILINK_RE.lastIndex = 0;
      while ((match = WIKILINK_RE.exec(text)) !== null) {
        if (match.index > cursor) {
          fragment.appendChild(document.createTextNode(text.slice(cursor, match.index)));
        }
        const target = (match[1] || "").trim();
        const label = (match[2] || "").trim() || target;
        const href = index.get(target);
        if (href) {
          const resolved = hrefFor(href);
          const anchor = document.createElement("a");
          anchor.className = "wikilink";
          anchor.href = resolved.href;
          if (resolved.datasetHref !== void 0) {
            anchor.dataset.href = resolved.datasetHref;
          }
          anchor.title = href;
          anchor.textContent = label;
          fragment.appendChild(anchor);
        } else {
          const miss = document.createElement("span");
          miss.className = "wikilink wikilink-miss";
          miss.title = "unresolved note";
          miss.textContent = label;
          fragment.appendChild(miss);
        }
        cursor = match.index + match[0].length;
      }
      if (cursor < text.length) {
        fragment.appendChild(document.createTextNode(text.slice(cursor)));
      }
      textNode.replaceWith(fragment);
    }
  }
  function fmString(fm, key) {
    const v = fm[key];
    return typeof v === "string" && v.trim() ? v : null;
  }
  function fmScalar(fm, key) {
    const v = fmString(fm, key);
    if (v === null) return null;
    return /^\d{4}-\d{2}-\d{2}T/.test(v) ? v.slice(0, 10) : v;
  }
  function fmGeneratedAt(fm) {
    const g = fm.generated;
    if (g && typeof g === "object" && "at" in g) {
      const at = g.at;
      if (typeof at === "string" && at) return at.slice(0, 10);
    }
    return null;
  }
  function fmPublisher(fm) {
    const tags = Array.isArray(fm.tags) ? fm.tags.filter((t) => typeof t === "string") : [];
    for (const tag of tags) {
      if (tag.startsWith("publisher/")) {
        return tag.slice("publisher/".length).replace(/\b\w/g, (c) => c.toUpperCase());
      }
    }
    return null;
  }

  // node_modules/sugar-high/lib/shared.js
  var TokenTypes = (
    /** @type {const} */
    "identifier keyword string class property entity jsxliterals sign comment break space".split(" ")
  );
  var [
    T_IDENTIFIER,
    T_KEYWORD,
    T_STRING,
    T_CLASS,
    T_PROPERTY,
    T_ENTITY,
    T_JSX_LITERALS,
    T_SIGN,
    T_COMMENT,
    T_BREAK,
    T_SPACE
  ] = TokenTypes.map((_, index) => index);
  var SugarHigh = (
    /** @type {const} */
    {
      TokenTypes,
      TokenMap: new Map(TokenTypes.map((type, index) => [type, index]))
    }
  );
  function assemble(value, tokens) {
    const lines = [];
    let lineIndex = 0;
    const lineTokens = [];
    let lastWasBreak = false;
    function flushLine(tokens2) {
      let value2 = "";
      const parsedTokens = new Array(tokens2.length);
      for (let i = 0; i < tokens2.length; i++) {
        const [type, tokenValue] = tokens2[i];
        value2 += tokenValue;
        parsedTokens[i] = { type: TokenTypes[type], value: tokenValue };
      }
      lines.push({
        index: lineIndex++,
        value: value2,
        tokens: parsedTokens,
        annotations: []
      });
    }
    for (let index = 0; index < tokens.length; index++) {
      const token = tokens[index];
      const [type, value2] = token;
      if (type !== T_BREAK) {
        if (value2.includes("\n")) {
          const values = value2.split("\n");
          for (let part = 0; part < values.length; part++) {
            const isLineEnd = part < values.length - 1;
            const text = values[part];
            lineTokens.push([type, isLineEnd && text.endsWith("\r") ? text.slice(0, -1) : text]);
            if (isLineEnd) {
              flushLine(lineTokens);
              lineTokens.length = 0;
            }
          }
        } else {
          lineTokens.push(token);
        }
        lastWasBreak = false;
      } else {
        if (lastWasBreak) flushLine([]);
        else {
          const last = lineTokens[lineTokens.length - 1];
          if (value2 === "\n" && last && last[1].endsWith("\r")) {
            lineTokens[lineTokens.length - 1] = [last[0], last[1].slice(0, -1)];
          }
          flushLine(lineTokens);
          lineTokens.length = 0;
        }
        if (index === tokens.length - 1) flushLine([]);
        lastWasBreak = true;
      }
    }
    if (lineTokens.length) flushLine(lineTokens);
    return { value, lines };
  }
  function lineClass(line) {
    return `sh__line${line.annotations.map((annotation) => ` sh__line--${annotation}`).join("")}`;
  }
  function createLine(parsedLine, markLine) {
    const line = {
      index: parsedLine.index,
      value: parsedLine.value,
      tokens: parsedLine.tokens,
      annotations: parsedLine.annotations,
      className: lineClass(parsedLine),
      style: {},
      properties: {}
    };
    markLine?.(line);
    return line;
  }
  function tokenClass(type, extra) {
    return `sh__token--${type}${extra ? ` ${extra}` : ""}`;
  }
  function createToken({ type, value }, cx, mark) {
    const token = {
      type,
      value,
      className: tokenClass(type, cx?.[type]),
      style: { color: `var(--sh-${type})` },
      properties: {}
    };
    mark?.(token);
    return token;
  }
  var openTokens = (cx) => TokenTypes.map((type) => `<span class="${encode(tokenClass(type, cx?.[type]))}" style="color:var(--sh-${type})">`);
  var tokenOpen = /* @__PURE__ */ openTokens();
  var lineOpen = '<span class="sh__line">';
  function html(tokens) {
    if (!tokens.length) return "";
    let out = lineOpen;
    for (let i = 0; i < tokens.length; i++) {
      const [type, value] = tokens[i];
      if (type === T_BREAK) {
        out += "</span>\n" + lineOpen;
        continue;
      }
      const open = tokenOpen[type];
      const next = tokens[i + 1];
      let text = encode(next?.[0] === T_BREAK && next[1] === "\n" && value.endsWith("\r") ? value.slice(0, -1) : value);
      if (text.includes("\n")) text = text.replace(/\r?\n/g, "</span></span>\n" + lineOpen + open);
      out += open + text + "</span>";
    }
    return out + "</span>";
  }
  function render(parsed, options) {
    const cx = options?.cx;
    const mark = options?.mark;
    const markLine = options?.markLine;
    if (!mark && !markLine) {
      const opens = cx ? openTokens(cx) : tokenOpen;
      let out = "";
      for (let i = 0; i < parsed.lines.length; i++) {
        const line = parsed.lines[i];
        if (i) out += "\n";
        out += line.annotations.length ? `<span class="${encode(lineClass(line))}">` : lineOpen;
        for (const { type, value } of line.tokens) {
          out += opens[SugarHigh.TokenMap.get(type)] + encode(value) + "</span>";
        }
        out += "</span>";
      }
      return out;
    }
    return parsed.lines.map((parsedLine) => {
      const line = createLine(parsedLine, markLine);
      const children = parsedLine.tokens.map((parsedToken) => {
        const token = createToken(parsedToken, cx, mark);
        return `<span ${attributes({
          ...token.properties,
          className: token.className,
          style: token.style
        })}>${encode(token.value)}</span>`;
      }).join("");
      return `<span ${attributes({
        ...line.properties,
        className: line.className,
        style: line.style
      })}>${children}</span>`;
    }).join("\n");
  }
  function encode(value) {
    let out = "";
    let start = 0;
    for (let i = 0; i < value.length; i++) {
      const c = value.charCodeAt(i);
      if (c > 62) continue;
      const entity = c === 38 ? "&amp;" : c === 60 ? "&lt;" : c === 62 ? "&gt;" : c === 34 ? "&quot;" : c === 39 ? "&#039;" : null;
      if (entity !== null) {
        out += value.slice(start, i) + entity;
        start = i + 1;
      }
    }
    return start === 0 ? value : out + value.slice(start);
  }
  function attributes(values) {
    const style = Object.entries(values.style || {}).map(([key, value]) => `${key.replace(/[A-Z]/g, (match) => `-${match.toLowerCase()}`)}:${value}`).join(";");
    const properties = Object.entries(values).filter(([key, value]) => /^[\w:-]+$/.test(key) && key !== "className" && key !== "style" && value !== false && value != null).map(([key, value]) => value === true ? key : `${key}="${encode(String(value))}"`).join(" ");
    return `class="${encode(values.className || "")}"${style ? ` style="${encode(style)}"` : ""}${properties ? ` ${properties}` : ""}`;
  }

  // node_modules/sugar-high/lib/core.js
  var signs = new Set("+-*/%=!&|^~?:.,;()[]{}<>#@\\".split(""));
  var noComment = () => 0;
  var isWord = (value) => {
    const c = value.charCodeAt(0);
    return c < 128 ? c >= 97 && c <= 122 || c >= 65 && c <= 90 || c >= 48 && c <= 57 || c === 95 || c === 36 : /[\p{L}\p{N}]/u.test(value);
  };
  var isDigitCode = (c) => c >= 48 && c <= 57;
  var isInlineSpace = (code, index) => {
    const c = code.charCodeAt(index);
    return c < 128 ? c === 32 || c === 9 || c === 11 || c === 12 : /\s/.test(code[index]);
  };
  var isUpperStart = (value) => {
    const c = value.charCodeAt(0);
    return c < 128 ? c >= 65 && c <= 90 : /^\p{Lu}/u.test(value);
  };
  function isKey(code, index, sign, bare) {
    while (isInlineSpace(code, index)) index++;
    const next = code[index + 1];
    return code[index] === sign && (sign === "=" ? !"=>".includes(next) : !bare || !next || /\s/.test(next));
  }
  function tokenize(code, options) {
    if (typeof options?.tokenize === "function") return options.tokenize(code, options);
    const keywords29 = options?.keywords || /* @__PURE__ */ new Set();
    const typeKeywords13 = options?.typeKeywords || /* @__PURE__ */ new Set();
    const onCommentStart14 = options?.onCommentStart || noComment;
    const onCommentEnd14 = options?.onCommentEnd || noComment;
    const word5 = options?.word?.sticky ? options.word : void 0;
    const normalize = options?.caseInsensitive ? (value) => value.toLowerCase() : (value) => value;
    const tokens = [];
    let lastSignificant = "";
    function append(type, value) {
      if (!value) return;
      tokens.push([type, value]);
      if (type !== T_SPACE && type !== T_BREAK) lastSignificant = value;
    }
    for (let i = 0; i < code.length; ) {
      const curr = code[i];
      const next = code[i + 1];
      const commentType = onCommentStart14(curr, next, i, code);
      if (commentType) {
        const start = i++;
        while (i < code.length) {
          if (onCommentEnd14(code[i - 1], code[i], i, code, start) == commentType) {
            i++;
            break;
          }
          i++;
        }
        append(T_COMMENT, code.slice(start, i));
        continue;
      }
      const literalLength = options?.onLiteral?.(curr, i, code);
      if (literalLength) {
        append(T_STRING, code.slice(i, i + literalLength));
        i += literalLength;
        continue;
      }
      if (curr === "\n" || curr === "\r" && next === "\n") {
        const lineBreak = curr === "\r" ? "\r\n" : curr;
        append(T_BREAK, lineBreak);
        i += lineBreak.length;
        continue;
      }
      if (isInlineSpace(code, i)) {
        const start = i++;
        while (i < code.length && isInlineSpace(code, i)) i++;
        append(T_SPACE, code.slice(start, i));
        continue;
      }
      if (word5) word5.lastIndex = i;
      const wordEnd = word5?.test(code) ? word5.lastIndex : 0;
      if (!wordEnd && (curr === '"' || curr === "'")) {
        const quote = curr;
        const start = i++;
        while (i < code.length) {
          if (code[i] === "\\") {
            i++;
          } else if (code[i] === quote) {
            i++;
            break;
          }
          i++;
        }
        const value2 = code.slice(start, i);
        append(options?.keys && isKey(code, i, options.keys) ? T_PROPERTY : T_STRING, value2);
        continue;
      }
      if (wordEnd || isWord(curr)) {
        const start = i++;
        if (wordEnd) i = wordEnd;
        else while (i < code.length && isWord(code[i])) i++;
        if (isDigitCode(curr.charCodeAt(0)) && code[i] === "." && isDigitCode(code.charCodeAt(i + 1))) {
          i++;
          while (i < code.length && isWord(code[i])) i++;
        }
        const value2 = code.slice(start, i);
        const normalized = normalize(value2);
        const type = typeKeywords13.has(normalized) ? T_CLASS : keywords29.has(normalized) ? T_KEYWORD : lastSignificant === "." || options?.keys && isKey(code, i, options.keys, true) ? T_PROPERTY : isDigitCode(value2.charCodeAt(0)) || value2 === "null" || isUpperStart(value2) ? T_CLASS : T_IDENTIFIER;
        append(type, value2);
        continue;
      }
      if (signs.has(curr)) {
        const start = i++;
        if (curr === ".") while (code[i] === ".") i++;
        append(T_SIGN, code.slice(start, i));
        continue;
      }
      const value = code.codePointAt(i) > 65535 ? curr + next : curr;
      append(T_STRING, value);
      i += value.length;
    }
    return tokens;
  }
  function parse(code, options) {
    const parsed = assemble(code, tokenize(code, options));
    if (options?.annotateLine) {
      for (const line of parsed.lines) options.annotateLine(line);
    }
    return parsed;
  }

  // node_modules/sugar-high/lib/lang/c.js
  var c_exports = {};
  __export(c_exports, {
    keywords: () => keywords,
    onCommentEnd: () => onCommentEnd,
    onCommentStart: () => onCommentStart,
    onLiteral: () => onLiteral,
    typeKeywords: () => typeKeywords
  });

  // node_modules/sugar-high/lib/presets/clike-base.js
  var onCommentStart = (currentChar, nextChar) => {
    const pair = currentChar + nextChar;
    if (pair === "//") return 1;
    if (pair === "/*") return 2;
    return 0;
  };
  var onCommentEnd = (prevChar, currChar) => {
    if (currChar === "\n") return 1;
    return prevChar + currChar === "*/" ? 2 : 0;
  };

  // node_modules/sugar-high/lib/presets/c-preprocessor.js
  function onLiteral(curr, index, code) {
    if (curr !== "<" || !/^[ \t]*#[ \t]*include[ \t]*$/.test(
      code.slice(code.lastIndexOf("\n", index - 1) + 1, index)
    )) return 0;
    return code.slice(index).match(/^<[^>\r\n]*>/)?.[0].length || 0;
  }

  // node_modules/sugar-high/lib/lang/c.js
  var typeKeywords = /* @__PURE__ */ new Set([
    "void",
    "char",
    "short",
    "int",
    "long",
    "float",
    "double",
    "signed",
    "unsigned",
    "_Bool",
    "_Complex",
    "_Imaginary"
  ]);
  var keywords = /* @__PURE__ */ new Set([
    "auto",
    "break",
    "case",
    "const",
    "continue",
    "default",
    "do",
    "else",
    "enum",
    "extern",
    "for",
    "goto",
    "if",
    "inline",
    "register",
    "restrict",
    "return",
    "sizeof",
    "static",
    "struct",
    "switch",
    "typedef",
    "union",
    "volatile",
    "while",
    "_Alignas",
    "_Alignof",
    "_Atomic",
    "_Generic",
    "_Noreturn",
    "_Static_assert",
    "_Thread_local"
  ]);

  // node_modules/sugar-high/lib/lang/cpp.js
  var cpp_exports = {};
  __export(cpp_exports, {
    keywords: () => keywords2,
    onCommentEnd: () => onCommentEnd,
    onCommentStart: () => onCommentStart,
    onLiteral: () => onLiteral,
    typeKeywords: () => typeKeywords2
  });
  var keywords2 = /* @__PURE__ */ new Set([
    "alignas",
    "alignof",
    "and",
    "and_eq",
    "asm",
    "auto",
    "bitand",
    "bitor",
    "break",
    "case",
    "catch",
    "class",
    "compl",
    "concept",
    "const",
    "consteval",
    "constexpr",
    "constinit",
    "const_cast",
    "continue",
    "co_await",
    "co_return",
    "co_yield",
    "decltype",
    "default",
    "delete",
    "do",
    "dynamic_cast",
    "else",
    "enum",
    "explicit",
    "export",
    "extern",
    "false",
    "for",
    "friend",
    "goto",
    "if",
    "inline",
    "mutable",
    "namespace",
    "new",
    "noexcept",
    "not",
    "not_eq",
    "nullptr",
    "operator",
    "or",
    "or_eq",
    "private",
    "protected",
    "public",
    "register",
    "reinterpret_cast",
    "requires",
    "return",
    "sizeof",
    "static",
    "static_assert",
    "static_cast",
    "struct",
    "switch",
    "template",
    "this",
    "thread_local",
    "throw",
    "true",
    "try",
    "typedef",
    "typeid",
    "typename",
    "union",
    "using",
    "virtual",
    "volatile",
    "while",
    "xor",
    "xor_eq"
  ]);
  var typeKeywords2 = /* @__PURE__ */ new Set([
    "bool",
    "char",
    "char8_t",
    "char16_t",
    "char32_t",
    "double",
    "float",
    "int",
    "long",
    "short",
    "signed",
    "unsigned",
    "void",
    "wchar_t"
  ]);

  // node_modules/sugar-high/lib/lang/csharp.js
  var csharp_exports = {};
  __export(csharp_exports, {
    keywords: () => keywords3,
    onCommentEnd: () => onCommentEnd,
    onCommentStart: () => onCommentStart,
    onLiteral: () => onLiteral2,
    typeKeywords: () => typeKeywords3
  });

  // node_modules/sugar-high/lib/presets/strings.js
  var literal2 = (starts, ...patterns) => {
    const pattern = new RegExp(patterns.map((p) => p.source).join("|"), "y");
    return (curr, index, code) => {
      if (!starts.includes(curr)) return 0;
      pattern.lastIndex = index;
      return pattern.test(code) ? pattern.lastIndex - index : 0;
    };
  };

  // node_modules/sugar-high/lib/lang/csharp.js
  var keywords3 = /* @__PURE__ */ new Set([
    "abstract",
    "as",
    "async",
    "await",
    "base",
    "break",
    "case",
    "catch",
    "checked",
    "class",
    "const",
    "continue",
    "default",
    "delegate",
    "do",
    "else",
    "enum",
    "event",
    "explicit",
    "extern",
    "false",
    "finally",
    "fixed",
    "for",
    "foreach",
    "from",
    "get",
    "global",
    "goto",
    "if",
    "implicit",
    "in",
    "init",
    "interface",
    "internal",
    "into",
    "is",
    "join",
    "let",
    "lock",
    "namespace",
    "new",
    "null",
    "on",
    "operator",
    "orderby",
    "out",
    "override",
    "params",
    "partial",
    "private",
    "protected",
    "public",
    "readonly",
    "record",
    "ref",
    "remove",
    "required",
    "return",
    "sealed",
    "select",
    "set",
    "sizeof",
    "stackalloc",
    "static",
    "struct",
    "switch",
    "this",
    "throw",
    "true",
    "try",
    "typeof",
    "unchecked",
    "unsafe",
    "using",
    "value",
    "virtual",
    "volatile",
    "when",
    "where",
    "while",
    "with",
    "yield"
  ]);
  var typeKeywords3 = /* @__PURE__ */ new Set([
    "bool",
    "byte",
    "char",
    "decimal",
    "double",
    "dynamic",
    "float",
    "int",
    "long",
    "nint",
    "nuint",
    "object",
    "sbyte",
    "short",
    "string",
    "uint",
    "ulong",
    "ushort",
    "void"
  ]);
  var onLiteral2 = literal2('$@"', /\$*("{3,})[\s\S]*?(?:\1|$)/, /\$*@\$*"(?:""|[^"])*"?/);

  // node_modules/sugar-high/lib/lang/css.js
  var css_exports = {};
  __export(css_exports, {
    keywords: () => keywords4,
    onCommentEnd: () => onCommentEnd2,
    onCommentStart: () => onCommentStart2,
    onLiteral: () => onLiteral3,
    tokenize: () => tokenize2,
    word: () => word
  });
  var keywords4 = /* @__PURE__ */ new Set([
    // css keywords like @media, @import, @keyframes, etc.
    "@media",
    "@import",
    "@keyframes",
    "@font-face",
    "@supports",
    "@page",
    "@counter-style",
    "@font-feature-values",
    "@viewport",
    "@counter-style",
    "@font-feature-values",
    "@document"
  ]);
  var word = /-*[\p{L}_$][\p{L}\p{N}_$]*(?:-+[\p{L}\p{N}_$]+)*/uy;
  var onCommentStart2 = (currentChar, nextChar) => {
    return "/*" === currentChar + nextChar ? 1 : 0;
  };
  var onCommentEnd2 = (prevChar, currChar) => {
    return "*/" === prevChar + currChar ? 1 : 0;
  };
  var onLiteral3 = (curr, index, code) => {
    if (curr !== "#") return 0;
    return code.slice(index).match(/^#(?:[\da-f]{8}|[\da-f]{6}|[\da-f]{4}|[\da-f]{3})(?![\w-])/i)?.[0].length || 0;
  };
  var isIgnored = (type) => type === T_SPACE || type === T_BREAK || type === T_COMMENT;
  var opensBlock = (tokens, start) => {
    let parentheses = 0;
    let brackets = 0;
    for (let index = start; index < tokens.length; index++) {
      const [type, value] = tokens[index];
      if (type !== T_SIGN) continue;
      if (value === "(") parentheses++;
      else if (value === ")") parentheses--;
      else if (value === "[") brackets++;
      else if (value === "]") brackets--;
      else if (!parentheses && !brackets && value === "{") return true;
      else if (!parentheses && !brackets && (value === ";" || value === "}")) return false;
    }
    return false;
  };
  var tokenize2 = (code, options) => {
    const tokens = tokenize(code, { ...options, tokenize: void 0 });
    let blockDepth = 0;
    let declarationStart = false;
    for (let index = 0; index < tokens.length; index++) {
      const token = tokens[index];
      const [type, value] = token;
      if (type === T_SIGN && (value === "{" || value === "}" || value === ";")) {
        if (value !== ";") blockDepth += value === "{" ? 1 : -1;
        declarationStart = value === "{" || value === ";" && blockDepth > 0;
        continue;
      }
      if (!declarationStart || isIgnored(type)) continue;
      let colon = index + 1;
      while (colon < tokens.length && isIgnored(tokens[colon][0])) colon++;
      if ((type === T_IDENTIFIER || type === T_CLASS) && tokens[colon]?.[1] === ":" && tokens[colon][0] === T_SIGN && !opensBlock(tokens, colon + 1)) {
        token[0] = T_PROPERTY;
      }
      declarationStart = false;
    }
    return tokens;
  };

  // node_modules/sugar-high/lib/lang/diff.js
  var diff_exports = {};
  __export(diff_exports, {
    annotateLine: () => annotateLine,
    keywords: () => keywords5
  });
  var keywords5 = /* @__PURE__ */ new Set([]);
  var annotateLine = (line) => {
    let annotation = "";
    if (line.value.startsWith("+") && !line.value.startsWith("+++")) annotation = "diff-add";
    else if (line.value.startsWith("-") && !line.value.startsWith("---")) annotation = "diff-remove";
    else if (line.value.startsWith("@@")) annotation = "diff-hunk";
    else if (/^(diff --git|index |--- |\+\+\+ )/.test(line.value)) {
      annotation = "diff-meta";
      for (const token of line.tokens) {
        if (token.type === "property") token.type = "identifier";
      }
    }
    if (annotation) line.annotations.push(annotation);
  };

  // node_modules/sugar-high/lib/lang/dockerfile.js
  var dockerfile_exports = {};
  __export(dockerfile_exports, {
    caseInsensitive: () => caseInsensitive,
    keywords: () => keywords6,
    onCommentEnd: () => onCommentEnd3,
    onCommentStart: () => onCommentStart3
  });

  // node_modules/sugar-high/lib/presets/hash-comment-base.js
  var onCommentStart3 = (currentChar) => currentChar === "#" ? 1 : 0;
  var onCommentEnd3 = (_prevChar, currChar) => currChar === "\n" ? 1 : 0;

  // node_modules/sugar-high/lib/lang/dockerfile.js
  var caseInsensitive = true;
  var keywords6 = /* @__PURE__ */ new Set(["add", "arg", "cmd", "copy", "entrypoint", "env", "expose", "from", "healthcheck", "label", "maintainer", "onbuild", "run", "shell", "stopsignal", "user", "volume", "workdir"]);

  // node_modules/sugar-high/lib/lang/elixir.js
  var elixir_exports = {};
  __export(elixir_exports, {
    keys: () => keys,
    keywords: () => keywords7,
    onCommentEnd: () => onCommentEnd3,
    onCommentStart: () => onCommentStart3,
    onLiteral: () => onLiteral4,
    word: () => word2
  });
  var keywords7 = /* @__PURE__ */ new Set([
    "after",
    "alias",
    "and",
    "case",
    "catch",
    "cond",
    "def",
    "defdelegate",
    "defexception",
    "defguard",
    "defguardp",
    "defimpl",
    "defmacro",
    "defmacrop",
    "defmodule",
    "defoverridable",
    "defp",
    "defprotocol",
    "defstruct",
    "do",
    "else",
    "end",
    "false",
    "fn",
    "for",
    "if",
    "import",
    "in",
    "nil",
    "not",
    "or",
    "quote",
    "raise",
    "receive",
    "require",
    "rescue",
    "reraise",
    "throw",
    "true",
    "try",
    "unless",
    "unquote",
    "use",
    "when",
    "with"
  ]);
  var keys = ":";
  var word2 = /[A-Za-z_]\w*[?!](?!=)/y;
  var sigil = /~[A-Za-z]+("""|'''|[/|"'([{<])/y;
  var atom = /:(?:[A-Za-z_]\w*[?!]?|"(?:\\.|[^"\\])*")/y;
  var pairs = { "(": ")", "[": "]", "{": "}", "<": ">" };
  function closeAt(code, i, close) {
    for (; i < code.length; i++) {
      if (code[i] === "\\") i++;
      else if (code.startsWith(close, i)) return i + close.length;
    }
    return code.length;
  }
  function onLiteral4(curr, index, code) {
    if (curr === '"' || curr === "'") {
      const fence = curr.repeat(3);
      return code.startsWith(fence, index) ? closeAt(code, index + 3, fence) - index : 0;
    }
    if (/\w/.test(code[index - 1] || "")) return 0;
    if (curr === "~") {
      sigil.lastIndex = index;
      const open = sigil.exec(code)?.[1];
      if (!open) return 0;
      let end = closeAt(code, sigil.lastIndex, open.length > 1 ? open : pairs[open] || open);
      while (/[A-Za-z]/.test(code[end] || "")) end++;
      return end - index;
    }
    if (curr === ":" && code[index - 1] !== ":") {
      atom.lastIndex = index;
      return atom.test(code) ? atom.lastIndex - index : 0;
    }
    const next = code[index + 1];
    if (curr === "?" && next && !/\s/.test(next)) return next === "\\" ? 3 : 2;
    return 0;
  }

  // node_modules/sugar-high/lib/lang/go.js
  var go_exports = {};
  __export(go_exports, {
    keywords: () => keywords8,
    onCommentEnd: () => onCommentEnd,
    onCommentStart: () => onCommentStart,
    onLiteral: () => onLiteral5,
    typeKeywords: () => typeKeywords4
  });
  var typeKeywords4 = /* @__PURE__ */ new Set([
    "bool",
    "byte",
    "complex64",
    "complex128",
    "error",
    "float32",
    "float64",
    "int",
    "int8",
    "int16",
    "int32",
    "int64",
    "rune",
    "string",
    "uint",
    "uint8",
    "uint16",
    "uint32",
    "uint64",
    "uintptr"
  ]);
  var keywords8 = /* @__PURE__ */ new Set([
    "break",
    "case",
    "chan",
    "const",
    "continue",
    "default",
    "defer",
    "else",
    "fallthrough",
    "for",
    "func",
    "go",
    "goto",
    "if",
    "import",
    "interface",
    "map",
    "package",
    "range",
    "return",
    "select",
    "struct",
    "switch",
    "type",
    "var"
  ]);
  var onLiteral5 = literal2("`", /`[^`]*`?/);

  // node_modules/sugar-high/lib/lang/glsl.js
  var glsl_exports = {};
  __export(glsl_exports, {
    keywords: () => keywords9,
    onCommentEnd: () => onCommentEnd,
    onCommentStart: () => onCommentStart,
    typeKeywords: () => typeKeywords5
  });
  var keywords9 = /* @__PURE__ */ new Set([
    "attribute",
    "varying",
    "const",
    "uniform",
    "buffer",
    "shared",
    "coherent",
    "volatile",
    "restrict",
    "readonly",
    "writeonly",
    "layout",
    "centroid",
    "flat",
    "smooth",
    "noperspective",
    "patch",
    "sample",
    "invariant",
    "precise",
    "lowp",
    "mediump",
    "highp",
    "precision",
    "in",
    "out",
    "inout",
    "subroutine",
    "break",
    "continue",
    "do",
    "for",
    "while",
    "switch",
    "case",
    "default",
    "if",
    "else",
    "discard",
    "return",
    "struct",
    "true",
    "false"
  ]);
  var typeKeywords5 = /* @__PURE__ */ new Set([
    "void",
    "bool",
    "int",
    "uint",
    "float",
    "double",
    "atomic_uint",
    "vec2",
    "vec3",
    "vec4",
    "bvec2",
    "bvec3",
    "bvec4",
    "ivec2",
    "ivec3",
    "ivec4",
    "uvec2",
    "uvec3",
    "uvec4",
    "dvec2",
    "dvec3",
    "dvec4",
    "mat2",
    "mat3",
    "mat4",
    "mat2x2",
    "mat2x3",
    "mat2x4",
    "mat3x2",
    "mat3x3",
    "mat3x4",
    "mat4x2",
    "mat4x3",
    "mat4x4",
    "dmat2",
    "dmat3",
    "dmat4",
    "dmat2x2",
    "dmat2x3",
    "dmat2x4",
    "dmat3x2",
    "dmat3x3",
    "dmat3x4",
    "dmat4x2",
    "dmat4x3",
    "dmat4x4",
    "sampler1D",
    "sampler2D",
    "sampler3D",
    "samplerCube",
    "sampler2DShadow",
    "sampler2DArray",
    "sampler2DArrayShadow",
    "samplerCubeShadow",
    "samplerCubeArray",
    "samplerCubeArrayShadow",
    "sampler2DMS",
    "sampler2DMSArray",
    "samplerBuffer",
    "isampler2D",
    "isampler3D",
    "isamplerCube",
    "isampler2DArray",
    "usampler2D",
    "usampler3D",
    "usamplerCube",
    "usampler2DArray",
    "image2D",
    "image3D",
    "imageCube",
    "image2DArray",
    "iimage2D",
    "iimage3D",
    "iimageCube",
    "iimage2DArray",
    "uimage2D",
    "uimage3D",
    "uimageCube",
    "uimage2DArray"
  ]);

  // node_modules/sugar-high/lib/lang/graphql.js
  var graphql_exports = {};
  __export(graphql_exports, {
    keywords: () => keywords10,
    onCommentEnd: () => onCommentEnd3,
    onCommentStart: () => onCommentStart3,
    typeKeywords: () => typeKeywords6
  });
  var keywords10 = /* @__PURE__ */ new Set(["directive", "enum", "extend", "fragment", "implements", "input", "interface", "mutation", "on", "query", "repeatable", "scalar", "schema", "subscription", "type", "union"]);
  var typeKeywords6 = /* @__PURE__ */ new Set(["Boolean", "Float", "ID", "Int", "String"]);

  // node_modules/sugar-high/lib/lang/hcl.js
  var hcl_exports = {};
  __export(hcl_exports, {
    keys: () => keys2,
    keywords: () => keywords11,
    onCommentEnd: () => onCommentEnd4,
    onCommentStart: () => onCommentStart4
  });
  var keywords11 = /* @__PURE__ */ new Set([
    "data",
    "false",
    "for",
    "if",
    "in",
    "locals",
    "module",
    "null",
    "output",
    "provider",
    "resource",
    "terraform",
    "true",
    "variable"
  ]);
  var keys2 = "=";
  var onCommentStart4 = (curr, next) => curr === "#" ? 1 : curr + next === "//" ? 1 : curr + next === "/*" ? 2 : 0;
  var onCommentEnd4 = (prev, curr) => curr === "\n" ? 1 : prev + curr === "*/" ? 2 : 0;

  // node_modules/sugar-high/lib/lang/html.js
  var html_exports = {};
  __export(html_exports, {
    jsx: () => jsx,
    keywords: () => keywords12,
    onCommentEnd: () => onCommentEnd5,
    onCommentStart: () => onCommentStart5,
    regex: () => regex,
    templateStrings: () => templateStrings,
    tokenize: () => tokenize5
  });

  // node_modules/sugar-high/lib/lang/javascript.js
  var javascript_exports = {};
  __export(javascript_exports, {
    tokenize: () => tokenize4
  });

  // node_modules/sugar-high/lib/presets/javascript-runtime.js
  var JSXBrackets = /* @__PURE__ */ new Set(["<", ">", "{", "}", "[", "]"]);
  var Keywords_Js = /* @__PURE__ */ new Set([
    "for",
    "do",
    "while",
    "if",
    "else",
    "return",
    "function",
    "var",
    "let",
    "const",
    "true",
    "false",
    "undefined",
    "this",
    "new",
    "delete",
    "typeof",
    "in",
    "instanceof",
    "void",
    "break",
    "continue",
    "switch",
    "case",
    "default",
    "throw",
    "try",
    "catch",
    "finally",
    "debugger",
    "with",
    "yield",
    "async",
    "await",
    "class",
    "extends",
    "super",
    "import",
    "export",
    "from",
    "static"
  ]);
  var Keywords_Ts = /* @__PURE__ */ new Set([
    ...Keywords_Js,
    "type",
    "interface",
    "enum",
    "implements",
    "readonly",
    "abstract",
    "declare",
    "namespace",
    "module",
    "private",
    "protected",
    "public",
    "override",
    "keyof",
    "infer",
    "is",
    "asserts",
    "satisfies",
    "as",
    "unknown",
    "never",
    "any",
    "number",
    "string",
    "boolean",
    "bigint",
    "symbol",
    "object"
  ]);
  var Signs = /* @__PURE__ */ new Set([...`+-*/%=!&|^~?:.,;'"()#@\\`, ...JSXBrackets]);
  var DefaultOptions = {
    keywords: Keywords_Js,
    onCommentStart: isCommentStart_Js,
    onCommentEnd: isCommentEnd_Js,
    jsx: true,
    regex: true,
    templateStrings: true
  };
  function resolveHighlightOptions(options) {
    return {
      ...DefaultOptions,
      ...options
    };
  }
  function isLikelyTypeScript(code) {
    let tsScore = 0;
    if (/\binterface\s+[A-Za-z_$][\w$]*/.test(code)) tsScore += 2;
    if (/\btype\s+[A-Za-z_$][\w$]*\s*=/.test(code)) tsScore += 2;
    if (/\benum\s+[A-Za-z_$][\w$]*/.test(code)) tsScore += 2;
    if (/\b(?:implements|readonly|declare|namespace|satisfies|infer|keyof|asserts)\b/.test(code)) tsScore += 2;
    if (/:\s*[A-Za-z_$][\w$]*(?:<[^>\n]+>)?(?:\[\])?(?=\s*[,)=;{])/m.test(code)) tsScore += 1;
    if (/\b(?:const|let|var)\s+[A-Za-z_$][\w$]*\s*:\s*/.test(code)) tsScore += 1;
    if (/\)\s*:\s*[A-Za-z_$][\w$]*(?:<[^>\n]+>)?(?:\[\])?\s*(?:=>|\{)/.test(code)) tsScore += 1;
    return tsScore >= 2;
  }
  function typeArgumentEnd(code, startIndex, unmatched) {
    if (unmatched.has(startIndex)) return -1;
    const openings = [];
    let braces = 0;
    for (let i = startIndex; i < code.length; i++) {
      const ch = code[i];
      if (ch === '"' || ch === "'") {
        const quote = ch;
        while (++i < code.length && code[i] !== quote) {
          if (code[i] === "\\") i++;
        }
      } else if (ch === "{" || ch === "(") {
        braces++;
      } else if (ch === "}" || ch === ")") {
        if (!braces) break;
        braces--;
      } else if (ch === ";" && !braces) {
        break;
      } else if (ch === "<") {
        openings.push(i);
      } else if (ch === ">" && code[i - 1] !== "=") {
        openings.pop();
        if (openings.length === 0) return i + 1;
      }
    }
    for (const index of openings) unmatched.add(index);
    return -1;
  }
  function isTypeAssertion(code, start, end) {
    const tail = code.slice(end, end + 320);
    return /^<[\w$]+[<>]/.test(code.slice(start, end)) && /^\s*[\w$(][\w$.()[\]]*\s*(?:;|\/[/*])/.test(tail) && // Prefer JSX when a closing tag appears before a quoted string.
    !/^[^'"`]*<\//.test(tail);
  }
  function isTypeParameterListStart(code, end) {
    let i = end;
    while (isSpace(code, i)) i++;
    if (code[i] !== "(") return false;
    for (let depth = 0, limit = Math.min(code.length, end + 320); i < limit; i++) {
      if (code[i] === "(") depth++;
      else if (code[i] === ")" && !--depth) {
        return /^\s*(?::[\s\S]{0,120}?)?=>/.test(code.slice(i + 1, i + 200));
      }
    }
    return false;
  }
  function isSpace(str, i) {
    const c = str.charCodeAt(i);
    return c < 128 ? c === 32 || c >= 9 && c <= 13 : /\s/.test(str[i]);
  }
  function isSpaces(str, breaks) {
    if (!str) return false;
    for (let i = 0; i < str.length; i++) {
      if (!isSpace(str, i) || !breaks && (str[i] === "\n" || str[i] === "\r")) return false;
    }
    return true;
  }
  function isWord2(chr) {
    if (!chr) return false;
    for (let i = 0; i < chr.length; i++) {
      const c = chr.charCodeAt(i);
      if (!(c >= 128 || c >= 97 && c <= 122 || c >= 65 && c <= 90 || c >= 48 && c <= 57 || c === 95 || c === 36)) return false;
    }
    return true;
  }
  function isSigns(value) {
    for (let i = 0; i < value.length; i++) {
      if (!Signs.has(value[i])) return false;
    }
    return true;
  }
  function isCls(str) {
    return /^[0-9A-Z\p{Lu}]/u.test(str) || str === "null";
  }
  function isIdentifierChar(chr) {
    return isWord2(chr) && !/[0-9]/.test(chr);
  }
  function isIdentifier(str) {
    return isIdentifierChar(str[0]) && isWord2(str);
  }
  function isStrTemplateChr(chr) {
    return chr === "`";
  }
  function isSingleQuotes(chr) {
    return chr === '"' || chr === "'";
  }
  function isCommentStart_Js(curr, next) {
    if (curr !== "/") return 0;
    return next === "*" ? 2 : next === "/" ? 1 : 0;
  }
  function isCommentEnd_Js(prev, curr) {
    return prev === "*" && curr === "/" ? 2 : curr === "\n" ? 1 : 0;
  }
  function isPropertyKey(code, quoteEnd, sign) {
    let i = quoteEnd + 1;
    while (i < code.length && isSpace(code, i)) i++;
    return code[i] === sign;
  }
  function tokenize3(code, options) {
    const mergedOptions = resolveHighlightOptions(options);
    const hasCustomKeywords = mergedOptions.keywords !== DefaultOptions.keywords;
    let isTs = mergedOptions.typescript;
    const tsKeywords = () => isTs ?? (isTs = isLikelyTypeScript(code)) ? Keywords_Ts : Keywords_Js;
    let keywordSet = hasCustomKeywords ? mergedOptions.keywords : isTs == null ? void 0 : tsKeywords();
    const hasKeyword = (word5) => keywordSet ? keywordSet.has(word5) : Keywords_Js.has(word5) || Keywords_Ts.has(word5) && (keywordSet = tsKeywords()).has(word5);
    const {
      onCommentStart: onCommentStart14,
      onCommentEnd: onCommentEnd14
    } = mergedOptions;
    const resolvedTypeKeywords = mergedOptions.typeKeywords instanceof Set ? mergedOptions.typeKeywords : null;
    const supportsJsx = mergedOptions.jsx !== false;
    const supportsRegex = mergedOptions.regex !== false;
    const supportsTemplateStrings = mergedOptions.templateStrings !== false;
    const normalizeKeyword = mergedOptions.caseInsensitive ? (token) => token.toLowerCase() : (token) => token;
    const isTemplateQuote = (chr) => supportsTemplateStrings && isStrTemplateChr(chr);
    let current = "";
    let type = -1;
    let last = [-1, ""];
    let beforeLast = [-2, ""];
    const tokens = [];
    let __jsxEnter = false;
    let __jsxTag = 0;
    let __jsxExprDepth = 0;
    let __jsxTagExpr = 0;
    const jsxContexts = [];
    const unmatchedTypeArguments = /* @__PURE__ */ new Set();
    const openJsx = (tag) => {
      jsxContexts.push([__jsxTag, __jsxExprDepth, __jsxTagExpr]);
      __jsxTag = tag;
      __jsxExprDepth = __jsxTagExpr = 0;
      __jsxEnter = true;
    };
    const closeJsx = () => {
      [__jsxTag, __jsxExprDepth, __jsxTagExpr] = jsxContexts.pop() || [0, 0, 0];
      __jsxEnter = jsxContexts.length > 0;
    };
    const __jsxChild = () => __jsxEnter && !__jsxExprDepth && !__jsxTag;
    const inJsxTag = () => __jsxTag;
    const inJsxLiterals = () => __jsxChild() && jsxContexts.length;
    let __strQuote = null;
    let __strTokenStart = 0;
    let __regexQuoteStart = false;
    const templateStack = [];
    const inStringQuotes = () => __strQuote !== null;
    const inRegexQuotes = () => __regexQuoteStart;
    const inStrTemplateLiterals = () => templateStack.length > 0 && templateStack[templateStack.length - 1] === -1;
    const inStrTemplateExpr = () => templateStack.length > 0 && templateStack[templateStack.length - 1] >= 0;
    const inStringContent = () => inStringQuotes() || inStrTemplateLiterals();
    function classify(token) {
      const isLineBreak = token === "\n" || token === "\r\n";
      if (inJsxTag()) {
        if (inStringQuotes()) {
          return T_STRING;
        }
        const [, lastToken] = last;
        if (isIdentifier(token)) {
          if (lastToken === "<" || lastToken === "</")
            return T_ENTITY;
          if (!__jsxTagExpr && isSpaces(tokens[tokens.length - 1]?.[1], true))
            return T_PROPERTY;
        }
      }
      const isJsxLiterals = inJsxLiterals();
      if (isJsxLiterals) return T_JSX_LITERALS;
      if (inStringQuotes() || inStrTemplateLiterals()) {
        return T_STRING;
      } else if (resolvedTypeKeywords && resolvedTypeKeywords.has(normalizeKeyword(token))) {
        return last[1] === "." ? T_IDENTIFIER : T_CLASS;
      } else if (hasKeyword(normalizeKeyword(token))) {
        return last[1] === "." ? T_IDENTIFIER : T_KEYWORD;
      } else if (isLineBreak) {
        return T_BREAK;
      } else if (isSpaces(token)) {
        return T_SPACE;
      } else if (isSigns(token)) {
        return T_SIGN;
      } else if (isCls(token)) {
        return inJsxTag() && !__jsxTagExpr ? T_IDENTIFIER : T_CLASS;
      } else {
        if (isIdentifier(token)) {
          const isLastPropDot = last[1] === "." && isIdentifier(beforeLast[1]);
          if (!inStringContent() && !isLastPropDot) return T_IDENTIFIER;
          if (isLastPropDot) return T_PROPERTY;
        }
        return T_STRING;
      }
    }
    const append = (type_, token_) => {
      if (token_) {
        current = token_;
      }
      if (current) {
        type = typeof type_ === "number" ? type_ : classify(current);
        const pair = [type, current];
        if (type !== T_SPACE && type !== T_BREAK) {
          beforeLast = last;
          last = pair;
        }
        if (inJsxTag() && type === T_SIGN) {
          if (current === "{" || current === "${") __jsxTagExpr++;
          if (current === "}") __jsxTagExpr--;
        }
        tokens.push(pair);
      }
      current = "";
    };
    for (let i = 0; i < code.length; i++) {
      const curr = code[i];
      const prev = code[i - 1];
      const next = code[i + 1];
      if (isSingleQuotes(curr) && !inJsxLiterals() && !inStrTemplateLiterals()) {
        append();
        let isStringClose = false;
        if (__strQuote && curr === __strQuote) {
          __strQuote = null;
          isStringClose = true;
        } else if (!__strQuote) {
          __strQuote = curr;
          __strTokenStart = tokens.length;
        }
        append(T_STRING, curr);
        if (mergedOptions.keys && isStringClose && isPropertyKey(code, i, mergedOptions.keys)) {
          for (let tokenIndex = __strTokenStart; tokenIndex < tokens.length; tokenIndex++) {
            tokens[tokenIndex][0] = T_PROPERTY;
          }
        }
        continue;
      }
      if (isTemplateQuote(curr) && !inStringQuotes() && !inJsxLiterals()) {
        append();
        if (inStrTemplateLiterals()) templateStack.pop();
        else templateStack.push(-1);
        append(T_STRING, curr);
        continue;
      }
      if (inStrTemplateLiterals()) {
        if (curr === "$" && next === "{") {
          templateStack[templateStack.length - 1] = 0;
          append(T_STRING);
          append(T_SIGN, "${");
          i++;
          continue;
        }
      }
      if (inStrTemplateExpr() && !inStringQuotes() && !inJsxLiterals()) {
        const depthIndex = templateStack.length - 1;
        if (curr === "{") templateStack[depthIndex]++;
        if (curr === "}") {
          if (templateStack[depthIndex] === 0) {
            append();
            templateStack[depthIndex] = -1;
            append(T_SIGN, curr);
            continue;
          }
          templateStack[depthIndex]--;
        }
      }
      if (supportsJsx && curr === "<" && !inStringContent() && !inJsxLiterals()) {
        const lhs = current.trim() || last[1];
        const followsValue = isIdentifier(lhs) && !hasKeyword(lhs) || isCls(lhs) || lhs === ")" || lhs === "]";
        const end = typeArgumentEnd(code, i, unmatchedTypeArguments);
        if (end > i && (followsValue || isTypeParameterListStart(code, end) || isTs && isTypeAssertion(code, i, end))) {
          append();
          for (const [kind, value] of tokenize3(code.slice(i, end), {
            ...mergedOptions,
            jsx: false,
            typescript: tsKeywords() === Keywords_Ts
          })) append(kind, value);
          i = end - 1;
          continue;
        }
      }
      if (__jsxChild()) {
        if (curr === "{") {
          append();
          append(T_SIGN, curr);
          __jsxExprDepth = 1;
          continue;
        }
      }
      if (supportsJsx && curr === "<" && !inStringContent() && (next === ">" || code.slice(i, i + 3) === "</>")) {
        append();
        const closing = next === "/";
        if (closing) closeJsx();
        else openJsx(0);
        append(T_SIGN, closing ? "</>" : "<>");
        i += closing ? 2 : 1;
        continue;
      }
      if (__jsxEnter) {
        if ((!__jsxTag || __jsxTagExpr) && curr === "<" && !inStringContent() && (next === "/" || isIdentifierChar(next))) {
          append();
          if (next === "/") {
            __jsxTag = 2;
            current = "</";
            i++;
          } else {
            openJsx(1);
            current = curr;
          }
          append(T_SIGN);
          continue;
        }
        if (__jsxTag) {
          if (curr === ">" && !"/=".includes(prev) && !inStringContent() && !__jsxTagExpr) {
            append();
            if (__jsxTag === 1) {
              __jsxTag = 0;
            } else {
              closeJsx();
            }
            append(T_SIGN, curr);
            continue;
          }
          if (curr === "/" && next === ">" && !inStringContent() && !__jsxTagExpr) {
            if (current !== "<" && current !== "/") {
              append();
            }
            closeJsx();
            current = "/>";
            i++;
            append(T_SIGN);
            continue;
          }
          if (curr === "<" && !inStringContent() && !__jsxTagExpr) {
            const nested = isIdentifierChar(next) && (current.trim() || last[1]) === "=";
            append();
            if (nested) openJsx(1);
            append(T_SIGN, curr);
            continue;
          }
          if (curr === "-" && current && !inStringContent() && !inJsxLiterals()) {
            let end = i + 1;
            while (end < code.length && /[$\w-]/.test(code[end])) end++;
            append(T_PROPERTY, current + code.slice(i, end));
            i = end - 1;
            continue;
          }
          if (next === "=" && !inStringContent()) {
            if (!isSpaces(curr)) {
              if (isSpaces(current)) {
                append();
              }
              const prop = current + curr;
              if (isIdentifier(prop)) {
                append(T_PROPERTY, prop);
                continue;
              }
            }
          }
        }
      }
      if (supportsJsx && !__jsxTag && curr === "<" && next && /[a-z/]/i.test(next) && !inStringContent() && !inJsxLiterals() && !inRegexQuotes()) {
        let j = i - 1;
        while (j >= 0 && isSpace(code, j)) j--;
        const [kind, value] = last;
        const word5 = current && !isSpaces(current) && isIdentifier(current);
        const followsValue = isCls(current) || current === "true" || current === "false" || (word5 ? !hasKeyword(current) : kind === T_IDENTIFIER || kind === T_CLASS || kind === T_SIGN && (value === ")" || value === "]"));
        if (!followsValue || j < 0 || !/[$\w\])]/.test(code[j])) {
          append();
          if (next === "/") __jsxTag = 2;
          else openJsx(1);
        }
      }
      const isQuotationChar = isSingleQuotes(curr) || isTemplateQuote(curr);
      const isStringTemplateLiterals = inStrTemplateLiterals();
      const isRegexChar = supportsRegex && (!__jsxEnter || __jsxExprDepth > 0 || __jsxTagExpr > 0) && curr === "/" && !isCommentStart_Js(curr, next);
      const isJsxLiterals = inJsxLiterals();
      if (isQuotationChar || isStringTemplateLiterals || isSingleQuotes(__strQuote)) {
        current += curr;
        if (curr === "\\") current += code[++i] || "";
        const stops = __strQuote ? `"'\\` : inStrTemplateLiterals() ? "`$\\" : "";
        if (stops) {
          let end = i + 1;
          while (end < code.length && !stops.includes(code[end])) end++;
          current += code.slice(i + 1, end);
          i = end - 1;
        }
      } else if (isRegexChar) {
        append();
        const [lastType, lastToken] = last;
        if (isRegexChar && lastType !== -1 && !(lastType === T_SIGN && ")" !== lastToken || lastType === T_COMMENT)) {
          current = curr;
          append();
          continue;
        }
        __regexQuoteStart = true;
        const start = i++;
        let foundClose = false;
        let inCharClass = false;
        for (; i < code.length && code[i] !== "\n"; i++) {
          const ch = code[i];
          if (ch === "\\") {
            if (code[i + 1] === "\n") break;
            i++;
            continue;
          }
          if (ch === "[") inCharClass = true;
          if (ch === "]") inCharClass = false;
          if (ch === "/" && !inCharClass) {
            foundClose = true;
            while (code.charCodeAt(i + 1) >= 97 && code.charCodeAt(i + 1) <= 122) {
              i++;
            }
            break;
          }
        }
        __regexQuoteStart = false;
        if (start !== i && foundClose) {
          current = code.slice(start, i + 1);
          append(T_STRING);
        } else {
          current = curr;
          append();
          i = start;
        }
      } else if ((!isJsxLiterals || onCommentStart14 !== isCommentStart_Js) && onCommentStart14(curr, next, i, code)) {
        append();
        const start = i;
        const startCommentType = onCommentStart14(curr, next, i, code);
        if (startCommentType) {
          for (; i < code.length; i++) {
            const endCommentType = onCommentEnd14(code[i - 1], code[i], i, code);
            if (endCommentType == startCommentType) break;
          }
        }
        current = code.slice(start, i + 1);
        append(T_COMMENT);
      } else if (curr === " " || curr === "\n" || curr === "\r" && next === "\n") {
        if (curr === " " && (isSpaces(current) || !current || isJsxLiterals)) {
          let end = i + 1;
          while (code[end] === " ") end++;
          current += code.slice(i, end);
          i = end - 1;
          if (code[end] === "<") {
            append();
          }
        } else {
          append();
          current = curr;
          if (curr === "\r") {
            current = "\r\n";
            i++;
          }
          append();
        }
      } else {
        if (__jsxExprDepth && curr === "}") {
          append();
          current = curr;
          append();
          __jsxExprDepth--;
        } else if (
          // it's jsx literals and is not a jsx bracket
          isJsxLiterals && !JSXBrackets.has(curr) || // it's template literal content (including quotes)
          inStrTemplateLiterals() || // same type char as previous one in current token
          (isWord2(curr) === isWord2(current[current.length - 1]) || __jsxChild()) && !Signs.has(curr)
        ) {
          current += curr;
          if (isJsxLiterals && !JSXBrackets.has(curr) && onCommentStart14 === isCommentStart_Js) {
            let end = i + 1;
            while (end < code.length && !" \n\r<>{}[]".includes(code[end])) end++;
            current += code.slice(i + 1, end);
            i = end - 1;
          }
        } else {
          if (prev === "<" && curr === "/") {
            current = "</";
          }
          append();
          if (prev !== "<" || curr !== "/") {
            current = curr;
          }
          if (curr === "<" && next === "/" || curr === "/" && next === ">") {
            current = curr + next;
            append();
            i++;
          } else if (JSXBrackets.has(curr)) append();
        }
        if (!__jsxTag && !isJsxLiterals && onCommentStart14 === isCommentStart_Js && isWord2(curr)) {
          let end = i + 1;
          while (end < code.length && isWord2(code[end])) end++;
          current += code.slice(i + 1, end);
          i = end - 1;
        }
        if (__jsxExprDepth && curr === "{") __jsxExprDepth++;
      }
    }
    append();
    return tokens;
  }

  // node_modules/sugar-high/lib/lang/javascript.js
  var tokenize4 = tokenize3;

  // node_modules/sugar-high/lib/lang/embedded-html.js
  var htmlOptions = {
    keywords: /* @__PURE__ */ new Set(),
    jsx: true,
    regex: false,
    templateStrings: false,
    onCommentStart: (_currentChar, _nextChar, index, code) => code.startsWith("<!--", index) ? 2 : 0,
    onCommentEnd: (_prevChar, _currChar, index, code) => code.slice(index - 2, index + 1) === "-->" ? 2 : 0
  };
  var tokenizeHtml = (code) => tokenize4(code, htmlOptions);
  var embeddedOpeningTag = /^<\s*(script|style)\b/i;
  var embeddedClosingTag = (tag) => new RegExp(`</\\s*${tag}\\s*>`, "ig");
  function findTagEnd(code, start) {
    let quote = "";
    for (let index = start; index < code.length; index++) {
      const character = code[index];
      if (quote) {
        if (character === quote) quote = "";
      } else if (character === '"' || character === "'") {
        quote = character;
      } else if (character === ">") {
        return index + 1;
      }
    }
    return -1;
  }
  function findEmbeddedBlocks(code) {
    const blocks = [];
    const unclosed = /* @__PURE__ */ new Set();
    let index = 0;
    while (index < code.length) {
      if (code.startsWith("<!--", index)) {
        const commentEnd = code.indexOf("-->", index + 4);
        index = commentEnd === -1 ? code.length : commentEnd + 3;
        continue;
      }
      if (code[index] !== "<") {
        index++;
        continue;
      }
      const openEnd = findTagEnd(code, index);
      if (openEnd === -1) break;
      const opening = code.slice(index, openEnd);
      const match = opening.match(embeddedOpeningTag);
      if (!match) {
        index = openEnd;
        continue;
      }
      const tag = match[1].toLowerCase();
      if (unclosed.has(tag)) {
        index = openEnd;
        continue;
      }
      const closing = embeddedClosingTag(tag);
      closing.lastIndex = openEnd;
      const closeMatch = closing.exec(code);
      if (!closeMatch) {
        unclosed.add(tag);
        index = openEnd;
        continue;
      }
      blocks.push({ start: index, openEnd, closeStart: closeMatch.index, end: closing.lastIndex, tag });
      index = closing.lastIndex;
    }
    return blocks;
  }
  function tokenizeEmbeddedHtml(code) {
    const blocks = findEmbeddedBlocks(code);
    if (!blocks.length) return tokenizeHtml(code);
    const tokens = [];
    const append = (part) => {
      for (let index = 0; index < part.length; index++) tokens.push(part[index]);
    };
    let cursor = 0;
    for (const block of blocks) {
      const { start, openEnd, closeStart, end, tag } = block;
      append(tokenizeHtml(code.slice(cursor, start)));
      append(tokenizeHtml(code.slice(start, openEnd)));
      append(tag === "style" ? tokenize2(code.slice(openEnd, closeStart), css_exports) : tokenize4(code.slice(openEnd, closeStart), { jsx: false }));
      append(tokenizeHtml(code.slice(closeStart, end)));
      cursor = end;
    }
    append(tokenizeHtml(code.slice(cursor)));
    return tokens;
  }

  // node_modules/sugar-high/lib/lang/html.js
  var keywords12 = /* @__PURE__ */ new Set([]);
  var jsx = true;
  var regex = false;
  var templateStrings = false;
  var tokenize5 = tokenizeEmbeddedHtml;
  var onCommentStart5 = (_currentChar, _nextChar, index, code) => code.startsWith("<!--", index) ? 2 : 0;
  var onCommentEnd5 = (_prevChar, _currChar, index, code) => code.slice(index - 2, index + 1) === "-->" ? 2 : 0;

  // node_modules/sugar-high/lib/lang/java.js
  var java_exports = {};
  __export(java_exports, {
    keywords: () => keywords13,
    onCommentEnd: () => onCommentEnd,
    onCommentStart: () => onCommentStart,
    typeKeywords: () => typeKeywords7
  });
  var typeKeywords7 = /* @__PURE__ */ new Set([
    "boolean",
    "byte",
    "char",
    "double",
    "float",
    "int",
    "long",
    "short",
    "void"
  ]);
  var keywords13 = /* @__PURE__ */ new Set([
    "abstract",
    "assert",
    "break",
    "case",
    "catch",
    "class",
    "const",
    "continue",
    "default",
    "do",
    "else",
    "enum",
    "extends",
    "final",
    "finally",
    "for",
    "goto",
    "if",
    "implements",
    "import",
    "instanceof",
    "interface",
    "native",
    "new",
    "package",
    "private",
    "protected",
    "public",
    "return",
    "static",
    "strictfp",
    "super",
    "switch",
    "synchronized",
    "this",
    "throw",
    "throws",
    "transient",
    "try",
    "volatile",
    "while"
  ]);

  // node_modules/sugar-high/lib/lang/json.js
  var json_exports = {};
  __export(json_exports, {
    keys: () => keys3,
    keywords: () => keywords14,
    onCommentEnd: () => onCommentEnd,
    onCommentStart: () => onCommentStart
  });
  var keywords14 = /* @__PURE__ */ new Set(["true", "false", "null"]);
  var keys3 = ":";

  // node_modules/sugar-high/lib/lang/kotlin.js
  var kotlin_exports = {};
  __export(kotlin_exports, {
    keywords: () => keywords15,
    onCommentEnd: () => onCommentEnd,
    onCommentStart: () => onCommentStart,
    onLiteral: () => onLiteral6,
    typeKeywords: () => typeKeywords8
  });
  var keywords15 = /* @__PURE__ */ new Set(["as", "break", "by", "catch", "class", "companion", "const", "constructor", "continue", "data", "do", "else", "enum", "false", "finally", "for", "fun", "get", "if", "import", "in", "infix", "init", "interface", "internal", "is", "lateinit", "noinline", "null", "object", "open", "operator", "out", "override", "package", "private", "protected", "public", "reified", "return", "sealed", "set", "suspend", "tailrec", "this", "throw", "true", "try", "typealias", "val", "var", "vararg", "when", "where", "while"]);
  var typeKeywords8 = /* @__PURE__ */ new Set(["Any", "Boolean", "Byte", "Char", "Double", "Float", "Int", "Long", "Nothing", "Short", "String", "Unit"]);
  var onLiteral6 = literal2('"', /"""[\s\S]*?(?:"""|$)/);

  // node_modules/sugar-high/lib/lang/lua.js
  var lua_exports = {};
  __export(lua_exports, {
    keywords: () => keywords16,
    onCommentEnd: () => onCommentEnd6,
    onCommentStart: () => onCommentStart6,
    onLiteral: () => onLiteral7
  });
  var keywords16 = /* @__PURE__ */ new Set([
    "and",
    "break",
    "do",
    "else",
    "elseif",
    "end",
    "false",
    "for",
    "function",
    "goto",
    "if",
    "in",
    "local",
    "nil",
    "not",
    "or",
    "repeat",
    "return",
    "then",
    "true",
    "until",
    "while"
  ]);
  function onCommentStart6(curr, next, index, code) {
    if (curr === "#" && index === 0 && next === "!") return 1;
    if (curr + next !== "--") return 0;
    return /^--\[=*\[/.test(code.slice(index)) ? 2 : 1;
  }
  function onCommentEnd6(_prev, curr, index, code, start) {
    if (curr === "\n") return 1;
    if (curr !== "]") return 0;
    const opener = code.slice(start).match(/^--\[(=*)\[/);
    if (!opener) return 0;
    const closing = `]${opener[1]}]`;
    if (code.slice(index - closing.length + 1, index + 1) === closing) return 2;
    return 0;
  }
  function onLiteral7(curr, index, code) {
    if (curr !== "[") return 0;
    const opener = code.slice(index).match(/^\[(=*)\[/);
    if (!opener) return 0;
    const closing = `]${opener[1]}]`;
    const end = code.indexOf(closing, index + opener[0].length);
    return end === -1 ? code.length - index : end + closing.length - index;
  }

  // node_modules/sugar-high/lib/lang/markdown.js
  var markdown_exports = {};
  __export(markdown_exports, {
    annotateLine: () => annotateLine2,
    keywords: () => keywords17,
    onCommentEnd: () => onCommentEnd7,
    onCommentStart: () => onCommentStart7,
    tokenize: () => tokenize6
  });

  // node_modules/sugar-high/lib/presets/plain-base.js
  var onCommentStart7 = () => 0;
  var onCommentEnd7 = () => 0;

  // node_modules/sugar-high/lib/lang/markdown.js
  var keywords17 = /* @__PURE__ */ new Set([]);
  var tokenize6 = (code) => {
    const tokens = [];
    let fence = "";
    let fenceQuoted = false;
    const append = (type, value) => {
      if (!value) return;
      const previous = tokens[tokens.length - 1];
      if (previous?.[0] === type) previous[1] += value;
      else tokens.push([type, value]);
    };
    for (const part of code.match(/[^\n]*(?:\n|$)/g) || []) {
      if (!part) continue;
      const newline = part.match(/\r?\n$/)?.[0] || "";
      const line = part.slice(0, part.length - newline.length);
      const ranges = [];
      const container = line.match(/^(?: {0,3}>[ \t]?)*/)?.[0] || "";
      if (!fence || fenceQuoted) {
        for (const match of container.matchAll(/>/g)) {
          ranges.push([match.index, match.index + 1]);
        }
      }
      let start = container.length;
      let spaces = 0;
      while (spaces < 3 && line[start] === " ") {
        start++;
        spaces++;
      }
      const fenceMarker = line.slice(start).match(/^(`{3,}|~{3,})/)?.[1];
      if (fence) {
        if (fenceMarker?.[0] === fence[0] && fenceMarker.length >= fence.length && /^\s*$/.test(line.slice(start + fenceMarker.length))) {
          ranges.push([start, start + fenceMarker.length]);
          fence = "";
          fenceQuoted = false;
        }
      } else if (fenceMarker) {
        ranges.push([start, start + fenceMarker.length]);
        fence = fenceMarker;
        fenceQuoted = container.includes(">");
      } else {
        const prefix = line.slice(start).match(
          /^(#{1,6}(?=\s)|(?:[-+*]|\d+[.)])(?=\s)|(?:(?:\*\s*){3,}|(?:-\s*){3,}|(?:_\s*){3,})$)/
        )?.[1];
        if (prefix) ranges.push([start, start + prefix.length]);
        for (const match of line.matchAll(/(`+)(.*?)\1|(\*{1,3}|_{1,3}|~{2})(?=\S)(.*?\S)\3/g)) {
          const marker = match[1] || match[3];
          if (line[match.index - 1] === "\\" || marker[0] === "_" && /\w/.test(line[match.index - 1] || "")) continue;
          ranges.push(
            [match.index, match.index + marker.length],
            [match.index + match[0].length - marker.length, match.index + match[0].length]
          );
        }
      }
      let offset = 0;
      for (const [rangeStart, rangeEnd] of ranges.sort((a, b) => a[0] - b[0])) {
        if (rangeStart < offset) continue;
        append(T_IDENTIFIER, line.slice(offset, rangeStart));
        append(T_SIGN, line.slice(rangeStart, rangeEnd));
        offset = rangeEnd;
      }
      append(T_IDENTIFIER, line.slice(offset) + newline);
    }
    return tokens;
  };
  var annotateLine2 = (line) => {
    let annotation = "";
    if (/^#{1,6}\s/.test(line.value)) annotation = "markdown-heading";
    else if (/^\s*>/.test(line.value)) annotation = "markdown-quote";
    else if (/^\s*(?:[-*+] |\d+[.)] )/.test(line.value)) annotation = "markdown-list";
    else if (/^\s*```/.test(line.value)) annotation = "markdown-fence";
    if (annotation) line.annotations.push(annotation);
  };

  // node_modules/sugar-high/lib/lang/php.js
  var php_exports = {};
  __export(php_exports, {
    keywords: () => keywords18,
    onCommentEnd: () => onCommentEnd8,
    onCommentStart: () => onCommentStart8,
    typeKeywords: () => typeKeywords9
  });
  var keywords18 = /* @__PURE__ */ new Set(["abstract", "and", "array", "as", "break", "callable", "case", "catch", "class", "clone", "const", "continue", "declare", "default", "do", "echo", "else", "elseif", "empty", "enddeclare", "endfor", "endforeach", "endif", "endswitch", "endwhile", "enum", "eval", "exit", "extends", "false", "final", "finally", "fn", "for", "foreach", "from", "function", "global", "goto", "if", "implements", "include", "include_once", "instanceof", "insteadof", "interface", "isset", "list", "match", "namespace", "new", "null", "or", "print", "private", "protected", "public", "readonly", "require", "require_once", "return", "static", "switch", "throw", "trait", "true", "try", "unset", "use", "var", "while", "xor", "yield"]);
  var typeKeywords9 = /* @__PURE__ */ new Set(["bool", "float", "int", "iterable", "mixed", "never", "object", "string", "void"]);
  var onCommentStart8 = (curr, next) => curr === "#" ? 1 : curr + next === "//" ? 1 : curr + next === "/*" ? 2 : 0;
  var onCommentEnd8 = (prev, curr) => curr === "\n" ? 1 : prev + curr === "*/" ? 2 : 0;

  // node_modules/sugar-high/lib/lang/plaintext.js
  var plaintext_exports = {};
  __export(plaintext_exports, {
    tokenize: () => tokenize7
  });
  var tokenize7 = (code) => [[T_IDENTIFIER, code]];

  // node_modules/sugar-high/lib/lang/powershell.js
  var powershell_exports = {};
  __export(powershell_exports, {
    caseInsensitive: () => caseInsensitive2,
    keywords: () => keywords19,
    onCommentEnd: () => onCommentEnd9,
    onCommentStart: () => onCommentStart9
  });
  var caseInsensitive2 = true;
  var keywords19 = /* @__PURE__ */ new Set(["begin", "break", "catch", "class", "continue", "data", "define", "do", "dynamicparam", "else", "elseif", "end", "enum", "exit", "filter", "finally", "for", "foreach", "from", "function", "if", "in", "param", "process", "return", "switch", "throw", "trap", "try", "until", "using", "while"]);
  var onCommentStart9 = (curr, next) => curr === "#" ? 1 : curr + next === "<#" ? 2 : 0;
  var onCommentEnd9 = (prev, curr) => curr === "\n" ? 1 : prev + curr === "#>" ? 2 : 0;

  // node_modules/sugar-high/lib/lang/python.js
  var python_exports = {};
  __export(python_exports, {
    keywords: () => keywords20,
    onCommentEnd: () => onCommentEnd10,
    onCommentStart: () => onCommentStart10
  });
  var keywords20 = /* @__PURE__ */ new Set([
    "and",
    "as",
    "assert",
    "async",
    "await",
    "break",
    "class",
    "continue",
    "def",
    "del",
    "elif",
    "else",
    "except",
    "finally",
    "for",
    "from",
    "global",
    "if",
    "import",
    "in",
    "is",
    "lambda",
    "nonlocal",
    "not",
    "or",
    "pass",
    "raise",
    "return",
    "try",
    "while",
    "with",
    "yield"
  ]);
  var onCommentStart10 = (currentChar, _nextChar) => {
    return currentChar === "#" ? 1 : 0;
  };
  var onCommentEnd10 = (_prevChar, currChar) => {
    return currChar === "\n" ? 1 : 0;
  };

  // node_modules/sugar-high/lib/lang/ruby.js
  var ruby_exports = {};
  __export(ruby_exports, {
    keywords: () => keywords21,
    onCommentEnd: () => onCommentEnd11,
    onCommentStart: () => onCommentStart11
  });
  var keywords21 = /* @__PURE__ */ new Set([
    "BEGIN",
    "END",
    "__ENCODING__",
    "__FILE__",
    "__LINE__",
    "alias",
    "and",
    "begin",
    "break",
    "case",
    "class",
    "def",
    "defined",
    "do",
    "else",
    "elsif",
    "end",
    "ensure",
    "false",
    "for",
    "if",
    "in",
    "module",
    "next",
    "nil",
    "not",
    "or",
    "redo",
    "rescue",
    "retry",
    "return",
    "self",
    "super",
    "then",
    "true",
    "undef",
    "unless",
    "until",
    "when",
    "while",
    "yield"
  ]);
  function isBlockCommentStart(index, code) {
    if (index > 0 && code[index - 1] !== "\n") return false;
    return /^=begin(?:\s|$)/.test(code.slice(index));
  }
  function onCommentStart11(curr, _next, index, code) {
    if (curr === "#") return 1;
    if (curr === "=" && isBlockCommentStart(index, code)) return 2;
    return 0;
  }
  function onCommentEnd11(_prev, curr, index, code) {
    if (curr !== "\n") return 0;
    const lineStart = code.lastIndexOf("\n", index - 1) + 1;
    const line = code.slice(lineStart, index);
    if (/^=end(?:\s|$)/.test(line)) return 2;
    return 1;
  }

  // node_modules/sugar-high/lib/lang/rust.js
  var rust_exports = {};
  __export(rust_exports, {
    keywords: () => keywords22,
    onCommentEnd: () => onCommentEnd,
    onCommentStart: () => onCommentStart,
    word: () => word3
  });
  var keywords22 = /* @__PURE__ */ new Set([
    "as",
    "break",
    "const",
    "continue",
    "crate",
    "else",
    "enum",
    "extern",
    "false",
    "fn",
    "for",
    "if",
    "impl",
    "in",
    "let",
    "loop",
    "match",
    "mod",
    "move",
    "mut",
    "pub",
    "ref",
    "return",
    "self",
    "Self",
    "static",
    "struct",
    "super",
    "trait",
    "true",
    "type",
    "unsafe",
    "use",
    "where",
    "while",
    "async",
    "await",
    "dyn",
    "abstract",
    "become",
    "box",
    "do",
    "final",
    "macro",
    "override",
    "priv",
    "typeof",
    "unsized",
    "virtual",
    "yield",
    "try"
  ]);
  var word3 = /'(?:\\.[^'\n]*'?|\w+'?)?/y;

  // node_modules/sugar-high/lib/lang/shell.js
  var shell_exports = {};
  __export(shell_exports, {
    keywords: () => keywords23,
    onCommentEnd: () => onCommentEnd3,
    onCommentStart: () => onCommentStart3
  });
  var keywords23 = /* @__PURE__ */ new Set([
    "case",
    "coproc",
    "do",
    "done",
    "elif",
    "else",
    "esac",
    "export",
    "fi",
    "for",
    "function",
    "if",
    "in",
    "local",
    "readonly",
    "return",
    "select",
    "then",
    "time",
    "until",
    "while"
  ]);

  // node_modules/sugar-high/lib/lang/sql.js
  var sql_exports = {};
  __export(sql_exports, {
    caseInsensitive: () => caseInsensitive3,
    keywords: () => keywords24,
    onCommentEnd: () => onCommentEnd12,
    onCommentStart: () => onCommentStart12,
    typeKeywords: () => typeKeywords10
  });
  var keywords24 = /* @__PURE__ */ new Set([
    "add",
    "all",
    "alter",
    "and",
    "as",
    "asc",
    "between",
    "by",
    "case",
    "check",
    "column",
    "constraint",
    "create",
    "cross",
    "database",
    "default",
    "delete",
    "desc",
    "distinct",
    "drop",
    "else",
    "end",
    "exists",
    "foreign",
    "from",
    "full",
    "group",
    "having",
    "in",
    "index",
    "inner",
    "insert",
    "into",
    "is",
    "join",
    "key",
    "left",
    "like",
    "limit",
    "not",
    "null",
    "offset",
    "on",
    "or",
    "order",
    "outer",
    "primary",
    "references",
    "right",
    "select",
    "set",
    "table",
    "then",
    "union",
    "unique",
    "update",
    "values",
    "view",
    "when",
    "where",
    "with"
  ]);
  var typeKeywords10 = /* @__PURE__ */ new Set([
    "bigint",
    "binary",
    "bit",
    "blob",
    "boolean",
    "char",
    "date",
    "datetime",
    "decimal",
    "double",
    "float",
    "int",
    "integer",
    "interval",
    "json",
    "numeric",
    "real",
    "smallint",
    "text",
    "time",
    "timestamp",
    "uuid",
    "varchar"
  ]);
  var caseInsensitive3 = true;
  var onCommentStart12 = (currentChar, nextChar) => {
    const pair = currentChar + nextChar;
    if (pair === "--") return 1;
    if (pair === "/*") return 2;
    return 0;
  };
  var onCommentEnd12 = (prevChar, currChar) => {
    if (currChar === "\n") return 1;
    return prevChar + currChar === "*/" ? 2 : 0;
  };

  // node_modules/sugar-high/lib/lang/swift.js
  var swift_exports = {};
  __export(swift_exports, {
    keywords: () => keywords25,
    onCommentEnd: () => onCommentEnd,
    onCommentStart: () => onCommentStart,
    typeKeywords: () => typeKeywords11
  });
  var keywords25 = /* @__PURE__ */ new Set(["as", "associatedtype", "break", "case", "catch", "class", "continue", "convenience", "default", "defer", "deinit", "didSet", "do", "dynamic", "else", "enum", "extension", "fallthrough", "false", "fileprivate", "final", "for", "func", "get", "guard", "if", "import", "in", "indirect", "infix", "init", "inout", "internal", "is", "lazy", "let", "mutating", "nil", "nonmutating", "open", "operator", "override", "precedencegroup", "private", "protocol", "public", "repeat", "required", "rethrows", "return", "self", "set", "some", "static", "struct", "subscript", "super", "switch", "throw", "throws", "true", "try", "typealias", "unowned", "var", "weak", "where", "while", "willSet"]);
  var typeKeywords11 = /* @__PURE__ */ new Set(["Any", "Bool", "Character", "Double", "Float", "Int", "Never", "String", "UInt", "Void"]);

  // node_modules/sugar-high/lib/lang/toml.js
  var toml_exports = {};
  __export(toml_exports, {
    keys: () => keys4,
    keywords: () => keywords26,
    onCommentEnd: () => onCommentEnd3,
    onCommentStart: () => onCommentStart3
  });
  var keywords26 = /* @__PURE__ */ new Set(["false", "true"]);
  var keys4 = "=";

  // node_modules/sugar-high/lib/lang/typescript.js
  var typescript_exports = {};
  __export(typescript_exports, {
    tokenize: () => tokenize8
  });
  var tokenize8 = (code, options) => tokenize3(code, {
    ...options,
    typescript: true
  });

  // node_modules/sugar-high/lib/lang/svelte.js
  var svelte_exports = {};
  __export(svelte_exports, {
    jsx: () => jsx,
    keywords: () => keywords12,
    onCommentEnd: () => onCommentEnd5,
    onCommentStart: () => onCommentStart5,
    regex: () => regex,
    templateStrings: () => templateStrings,
    tokenize: () => tokenizeEmbeddedHtml
  });

  // node_modules/sugar-high/lib/lang/vue.js
  var vue_exports = {};
  __export(vue_exports, {
    jsx: () => jsx,
    keywords: () => keywords12,
    onCommentEnd: () => onCommentEnd5,
    onCommentStart: () => onCommentStart5,
    regex: () => regex,
    templateStrings: () => templateStrings,
    tokenize: () => tokenizeEmbeddedHtml
  });

  // node_modules/sugar-high/lib/lang/yaml.js
  var yaml_exports = {};
  __export(yaml_exports, {
    keys: () => keys5,
    keywords: () => keywords27,
    onCommentEnd: () => onCommentEnd3,
    onCommentStart: () => onCommentStart3,
    word: () => word4
  });
  var keywords27 = /* @__PURE__ */ new Set([
    "false",
    "False",
    "FALSE",
    "no",
    "No",
    "NO",
    "null",
    "Null",
    "NULL",
    "off",
    "Off",
    "OFF",
    "on",
    "On",
    "ON",
    "true",
    "True",
    "TRUE",
    "yes",
    "Yes",
    "YES"
  ]);
  var keys5 = ":";
  var word4 = /[\p{L}\p{N}_$]+(?:'[\p{L}\p{N}_$]*)*/uy;

  // node_modules/sugar-high/lib/lang/zig.js
  var zig_exports = {};
  __export(zig_exports, {
    keywords: () => keywords28,
    onCommentEnd: () => onCommentEnd13,
    onCommentStart: () => onCommentStart13,
    onLiteral: () => onLiteral8,
    typeKeywords: () => typeKeywords12
  });
  var keywords28 = /* @__PURE__ */ new Set([
    "addrspace",
    "align",
    "allowzero",
    "and",
    "anyframe",
    "anytype",
    "asm",
    "async",
    "await",
    "break",
    "callconv",
    "catch",
    "comptime",
    "const",
    "continue",
    "defer",
    "else",
    "enum",
    "errdefer",
    "error",
    "export",
    "extern",
    "false",
    "fn",
    "for",
    "if",
    "inline",
    "linksection",
    "noalias",
    "noinline",
    "nosuspend",
    "null",
    "opaque",
    "or",
    "orelse",
    "packed",
    "pub",
    "resume",
    "return",
    "struct",
    "suspend",
    "switch",
    "test",
    "threadlocal",
    "true",
    "try",
    "undefined",
    "union",
    "unreachable",
    "usingnamespace",
    "var",
    "volatile",
    "while"
  ]);
  var typeKeywords12 = /* @__PURE__ */ new Set([
    "anyerror",
    "anyopaque",
    "bool",
    "c_char",
    "c_int",
    "c_long",
    "c_longdouble",
    "c_longlong",
    "c_short",
    "c_uint",
    "c_ulong",
    "c_ulonglong",
    "c_ushort",
    "comptime_float",
    "comptime_int",
    "f16",
    "f32",
    "f64",
    "f80",
    "f128",
    "i8",
    "i16",
    "i32",
    "i64",
    "i128",
    "isize",
    "noreturn",
    "type",
    "u8",
    "u16",
    "u32",
    "u64",
    "u128",
    "usize",
    "void"
  ]);
  var onCommentStart13 = (curr, next) => curr + next === "//" ? 1 : 0;
  var onCommentEnd13 = (_prev, curr) => curr === "\n" ? 1 : 0;
  function onLiteral8(curr, index, code) {
    if (curr !== "\\" || code[index + 1] !== "\\") return 0;
    const lineStart = code.lastIndexOf("\n", index - 1) + 1;
    if (code.slice(lineStart, index).trim()) return 0;
    const lineEnd = code.indexOf("\n", index + 2);
    return (lineEnd === -1 ? code.length : lineEnd) - index;
  }

  // node_modules/sugar-high/lib/presets/configs.js
  function createConfigs() {
    return {
      javascript: javascript_exports,
      typescript: typescript_exports,
      css: css_exports,
      python: python_exports,
      c: c_exports,
      go: go_exports,
      glsl: glsl_exports,
      java: java_exports,
      rust: rust_exports,
      json: json_exports,
      diff: diff_exports,
      shell: shell_exports,
      cpp: cpp_exports,
      csharp: csharp_exports,
      sql: sql_exports,
      html: html_exports,
      vue: vue_exports,
      svelte: svelte_exports,
      yaml: yaml_exports,
      markdown: markdown_exports,
      plaintext: plaintext_exports,
      ruby: ruby_exports,
      kotlin: kotlin_exports,
      swift: swift_exports,
      php: php_exports,
      toml: toml_exports,
      powershell: powershell_exports,
      dockerfile: dockerfile_exports,
      graphql: graphql_exports,
      hcl: hcl_exports,
      zig: zig_exports,
      lua: lua_exports,
      elixir: elixir_exports
    };
  }
  var configs = /* @__PURE__ */ createConfigs();
  function configFor(name) {
    return configs[name || "javascript"];
  }

  // node_modules/sugar-high/lib/index.js
  function highlight(code, options) {
    const { lang: lang2, cx, mark, markLine } = options || {};
    const config = configFor(lang2);
    if (!cx && !mark && !markLine && !config?.annotateLine) {
      return html(tokenize(code, config));
    }
    const parsed = parse(code, config);
    return render(parsed, { cx, mark, markLine });
  }

  // node_modules/sugar-high/lib/lang.js
  var metadata = [
    { id: "javascript", extension: "js", aliases: ["js", "jsx", "node"] },
    { id: "typescript", extension: "ts", aliases: ["ts", "tsx"] },
    { id: "css", extension: "css", aliases: ["scss"] },
    { id: "python", extension: "py", aliases: ["py", "python3"] },
    { id: "c", extension: "c", aliases: [] },
    { id: "go", extension: "go", aliases: ["golang"] },
    { id: "glsl", extension: "glsl", aliases: ["vert", "frag", "geom", "tesc", "tese", "comp"] },
    { id: "java", extension: "java", aliases: [] },
    { id: "rust", extension: "rs", aliases: ["rs"] },
    { id: "json", extension: "json", aliases: ["jsonc"] },
    { id: "diff", extension: "diff", aliases: ["patch"] },
    { id: "shell", extension: "sh", aliases: ["sh", "bash", "zsh"] },
    { id: "cpp", extension: "cpp", aliases: ["c++", "cc", "cxx"] },
    { id: "csharp", extension: "cs", aliases: ["c#", "cs", "dotnet"] },
    { id: "sql", extension: "sql", aliases: [] },
    { id: "html", extension: "html", aliases: ["htm", "xml"] },
    { id: "vue", extension: "vue", aliases: [] },
    { id: "svelte", extension: "svelte", aliases: [] },
    { id: "yaml", extension: "yaml", aliases: ["yml"] },
    { id: "markdown", extension: "md", aliases: ["md", "mdx"] },
    { id: "plaintext", extension: "txt", aliases: ["text", "plain"] },
    { id: "ruby", extension: "rb", aliases: [] },
    { id: "kotlin", extension: "kt", aliases: ["kts"] },
    { id: "swift", extension: "swift", aliases: [] },
    { id: "php", extension: "php", aliases: [] },
    { id: "toml", extension: "toml", aliases: [] },
    { id: "powershell", extension: "ps1", aliases: ["pwsh"] },
    { id: "dockerfile", extension: "dockerfile", aliases: ["docker"] },
    { id: "graphql", extension: "graphql", aliases: ["gql"] },
    { id: "hcl", extension: "hcl", aliases: ["terraform", "tf"] },
    { id: "zig", extension: "zig", aliases: [] },
    { id: "lua", extension: "lua", aliases: [] },
    { id: "elixir", extension: "ex", aliases: ["exs"] }
  ];
  var names = /* @__PURE__ */ new Map(metadata.flatMap(({ id, extension, aliases }) => [id, extension, ...aliases].map((name) => [name, id])));
  function lang(name) {
    if (typeof name !== "string") return void 0;
    return names.get(name.trim().toLowerCase().replace(/^\./, ""));
  }

  // src/core/toast.ts
  function showToast(message, kind) {
    const toast = document.createElement("div");
    toast.className = `toast ${kind}`;
    toast.innerHTML = `<span>${escapeHtml(message)}</span>`;
    document.body.appendChild(toast);
    setTimeout(() => toast.remove(), 3e3);
  }

  // src/core/markdown.ts
  function processRichContent(content) {
    let processedHtml = processExternalContent(marked.parse(content));
    processedHtml = DOMPurify.sanitize(processedHtml, {
      ADD_TAGS: ["iframe"],
      ADD_ATTR: ["frameborder", "allowfullscreen", "loading"]
    });
    const headings = [];
    processedHtml = processedHtml.replace(
      /<h([1-6])[^>]*>(.*?)<\/h[1-6]>/gi,
      (match, level, text) => {
        const id = text.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "");
        headings.push({
          level: parseInt(level, 10),
          text: text.replace(/<[^>]*>/g, ""),
          id
        });
        return `<h${level} id="${id}">${text}</h${level}>`;
      }
    );
    processedHtml = processedHtml.replace(
      /<img([^>]+)src="([^"]+)"([^>]*)>/gi,
      (_match, before, src, after) => {
        const imgId = `img-${Math.random().toString(36).substring(2, 11)}`;
        return `<img${before}src="${src}"${after} class="rich-image" data-img-id="${imgId}" data-lightbox="${escapeAttr(src)}" loading="lazy">`;
      }
    );
    processedHtml = processedHtml.replace(
      /<pre><code class="language-(\w+)">([\s\S]*?)<\/code><\/pre>/gi,
      (_match, lang2, code) => {
        const codeId = `code-${Math.random().toString(36).substring(2, 11)}`;
        const highlightedCode = highlightCode(code, lang2);
        return `
            <div class="code-block">
                <div class="code-header">
                    <span class="code-language">${lang2}</span>
                    <button class="code-copy" data-copy="${codeId}" title="Copy code">
                        <i class="fas fa-copy"></i>
                    </button>
                </div>
                <pre><code id="${codeId}" class="language-${lang2}">${highlightedCode}</code></pre>
            </div>
        `;
      }
    );
    processedHtml = processedHtml.replace(
      /<code>([\s\S]*?)<\/code>/gi,
      '<code class="inline-code">$1</code>'
    );
    processedHtml = processedHtml.replace(
      /<table([^>]*)>([\s\S]*?)<\/table>/gi,
      (_match, attributes2, tableContent) => {
        return `
            <div class="table-wrapper">
                <table${attributes2}>${tableContent}</table>
            </div>
        `;
      }
    );
    processedHtml = processedHtml.replace(
      /<blockquote>([\s\S]*?)<\/blockquote>/gi,
      '<blockquote class="rich-blockquote">$1</blockquote>'
    );
    return {
      html: processedHtml,
      headings
    };
  }
  function highlightCode(code, language) {
    try {
      return highlight(code, { lang: lang(language) });
    } catch (e) {
      console.warn("Syntax highlighting failed:", e);
    }
    return escapeHtml(code);
  }
  function copyCode(codeId) {
    const codeElement = getEl(codeId);
    if (codeElement) {
      const text = codeElement.textContent;
      navigator.clipboard.writeText(text || "").then(() => {
        showToast("Code copied to clipboard!", "success");
      }).catch((err) => {
        console.error("Failed to copy code:", err);
        showToast("Failed to copy code", "error");
      });
    }
  }
  function openLightbox(imageSrc) {
    const lightbox = getEl("image-lightbox");
    const lightboxImage = getEl("lightbox-image");
    const caption = document.querySelector(".lightbox-caption");
    lightboxImage.src = imageSrc;
    caption.textContent = imageSrc.split("/").pop() || "Image";
    lightbox.style.display = "flex";
    document.body.style.overflow = "hidden";
  }
  function closeLightbox() {
    const lightbox = getEl("image-lightbox");
    lightbox.style.display = "none";
    document.body.style.overflow = "";
  }
  function processExternalContent(html2) {
    html2 = html2.replace(
      /<p>\s*https?:\/\/(?:www\.)?youtube\.com\/watch\?v=([a-zA-Z0-9_-]+)\s*<\/p>/gi,
      '<div class="video-embed"><iframe src="https://www.youtube.com/embed/$1" frameborder="0" loading="lazy" allowfullscreen></iframe></div>'
    );
    html2 = html2.replace(/<a href="([^"]+)"([^>]*)>/gi, (match, href, rest) => {
      const isExternal = href.startsWith("http") && !href.includes(window.location.hostname);
      const externalClass = isExternal ? "external-link" : "";
      const externalIcon = isExternal ? '<i class="fas fa-external-link-alt"></i>' : "";
      return `<a href="${href}"${rest} class="${externalClass}">${externalIcon}`;
    });
    return html2;
  }
  var lightboxOpener = openLightbox;
  function setLightboxOpener(opener) {
    lightboxOpener = opener;
  }
  function wireRichInteractions(root) {
    root.addEventListener("click", (e) => {
      const target = e.target;
      const img = target.closest("img.rich-image[data-lightbox]");
      if (img) {
        lightboxOpener(img.dataset.lightbox || img.src);
        return;
      }
      const copy = target.closest(".code-copy[data-copy]");
      if (copy && copy.dataset.copy) {
        copyCode(copy.dataset.copy);
      }
    });
  }

  // src/entity.ts
  var EntityPage = class {
    constructor() {
      this.entity = null;
      /** stem/name → repo-relative file_path, the wikilink resolver. */
      this.wikilinks = null;
      /** Lightbox navigation state (image order = document order). */
      this.images = [];
      this.currentImageIndex = 0;
      const raw = window.location.pathname.split("/").slice(2).join("/");
      let decoded = raw;
      try {
        decoded = decodeURIComponent(raw);
      } catch {
      }
      this.entityPath = decoded;
      this.bindEvents();
      setLightboxOpener((src) => this.openLightbox(src));
      void this.loadEntity();
    }
    bindEvents() {
      getEl("toggle-rail").addEventListener("click", () => {
        const rail = getEl("entity-rail");
        const hidden = rail.classList.toggle("collapsed");
        getEl("toggle-rail").classList.toggle("active", !hidden);
      });
      getEl("export-content").addEventListener("click", () => this.exportContent());
      getEl("print-content").addEventListener("click", () => {
        window.print();
        showToast("Print dialog opened", "success");
      });
      getEl("toggle-fullscreen").addEventListener("click", () => this.toggleFullscreen());
      document.addEventListener("fullscreenchange", () => this.updateFullscreenButton());
      getEl("close-lightbox").addEventListener("click", () => closeLightbox());
      getEl("image-lightbox").addEventListener("click", (e) => {
        if (e.target.id === "image-lightbox") closeLightbox();
      });
      getEl("lightbox-prev").addEventListener("click", () => this.navigateLightbox(-1));
      getEl("lightbox-next").addEventListener("click", () => this.navigateLightbox(1));
      document.addEventListener("keydown", (e) => {
        const lightbox = getEl("image-lightbox");
        if (lightbox.style.display !== "flex") return;
        if (e.key === "Escape") {
          closeLightbox();
        } else if (e.key === "ArrowLeft") {
          e.preventDefault();
          this.navigateLightbox(-1);
        } else if (e.key === "ArrowRight") {
          e.preventDefault();
          this.navigateLightbox(1);
        }
      });
    }
    // --- load + render ----------------------------------------------------- //
    async loadEntity() {
      try {
        const entity = await fetchJson(
          `/api/entity/${encodeURIComponent(this.entityPath)}`,
          isEntityDetailResponse
        );
        this.entity = entity;
        this.displayEntity();
      } catch (error) {
        console.error("Error loading entity:", error);
        this.showError(error instanceof Error ? error.message : "unknown error");
      }
    }
    displayEntity() {
      const entity = this.entity;
      if (!entity) return;
      const fm = entity.frontmatter;
      const isEdition = entity.entity_type === "edition" || fmString(fm, "type") === "newsletter";
      document.title = `${entity.name} \u2014 FinData Knowledge Graph`;
      getEl("page-title").textContent = entity.name;
      getEl("breadcrumb-current").textContent = `${entity.entity_type.replace(/_/g, " ")}: ${entity.name}`;
      this.renderHeader(entity, isEdition);
      this.renderFacts(entity);
      const contentEl = getEl("entity-content");
      if (entity.content) {
        const { html: html2, headings } = processRichContent(entity.content);
        contentEl.innerHTML = html2;
        wireRichInteractions(contentEl);
        this.renderToc(headings);
        this.collectImages();
      } else {
        contentEl.innerHTML = '<div class="no-content"><i class="fas fa-file-alt"></i><p>No content available for this entity.</p></div>';
      }
      getEl("loading-state").style.display = "none";
      getEl("main-content").style.display = "grid";
      void this.ensureWikilinkIndex().then((index) => {
        if (index)
          linkifyWikilinks(contentEl, index, (href) => ({
            href: `/entity/${encodeURIComponent(href)}`
          }));
      });
      void this.loadEvents(entity.name);
      void this.loadSemanticPeers(entity.name);
      if (entity.file_path) void this.loadSimilarNotes(entity.file_path);
    }
    /** Title block: chips (companies/sectors) or masthead (editions). */
    renderHeader(entity, isEdition) {
      const mount = getEl("entity-metadata");
      if (isEdition) {
        const series = seriesLabel(entity.file_path);
        const title = readerTitle(entity);
        const bits = editionBits(entity);
        mount.innerHTML = `
                <header class="edition-masthead">
                    <div class="masthead-pub">${escapeHtml(series || "Newsletter")}</div>
                    <h1 class="masthead-title">${escapeHtml(title)}</h1>
                    ${bits.length ? `<div class="masthead-meta">${bits.join(' <span class="dot">\xB7</span> ')}</div>` : ""}
                </header>
            `;
        return;
      }
      const tags = entity.enhanced_tags.length ? `<div class="entity-tags">${entity.enhanced_tags.map((t) => `<span class="entity-tag">${escapeHtml(t)}</span>`).join("")}</div>` : "";
      mount.innerHTML = `
            <header class="entity-head">
                <h1>${escapeHtml(readerTitle(entity))}</h1>
                <div class="fm-chips">${chipSpans(entity)}</div>
                ${tags}
            </header>
        `;
    }
    /** The mono facts block at the top of the rail. */
    renderFacts(entity) {
      const fm = entity.frontmatter;
      const facts = [];
      if (entity.sector_classification) facts.push(["sector", entity.sector_classification]);
      if (entity.market_cap) facts.push(["market cap", entity.market_cap]);
      const normalized = fmString(fm, "normalized_name");
      if (normalized) facts.push(["normalized", normalized]);
      const permalink = fmString(fm, "permalink");
      if (permalink) facts.push(["permalink", permalink]);
      if (entity.file_path) facts.push(["file", entity.file_path]);
      if (!facts.length) {
        getEl("rail-facts").style.display = "none";
        return;
      }
      getEl("facts-grid").innerHTML = facts.map(([k, v]) => `<dt>${escapeHtml(k)}</dt><dd>${escapeHtml(v)}</dd>`).join("");
    }
    /** TOC into the rail; hidden when the note has fewer than two headings. */
    renderToc(headings) {
      if (headings.length < 2) return;
      getEl("toc-content").innerHTML = headings.map(
        (h) => `<li class="toc-${h.level}"><a href="#${encodeURIComponent(h.id)}">${escapeHtml(h.text)}</a></li>`
      ).join("");
      getEl("toc-block").style.display = "block";
    }
    // --- rail intel ---------------------------------------------------------- //
    /** Vertical events timeline (dated oldest→newest, undated last). */
    async loadEvents(name) {
      try {
        const data = await fetchJson(
          `/api/events/${encodeURIComponent(name)}`,
          isEventsResponse
        );
        if (!data.events.length) return;
        getEl("events-tl").innerHTML = data.events.map((ev) => {
          const date = this.eventDateLabel(ev.event_date, ev.date_precision);
          const body = [
            ev.counterparty ? escapeHtml(ev.counterparty) : "",
            ev.magnitude ? `<span class="ev-mag">${escapeHtml(ev.magnitude)}</span>` : ""
          ].filter(Boolean).join(" \xB7 ");
          const quote = ev.source_quote ? ` title="${escapeAttr(ev.source_quote).replace(/"/g, "&quot;")}"` : "";
          return `
                    <li class="ev-item"${quote}>
                        <span class="ev-date">${escapeHtml(date)}</span>
                        <span class="ev-type">${escapeHtml(ev.event_type)}</span>
                        <span class="ev-body">${body}</span>
                    </li>
                `;
        }).join("");
        getEl("rail-events").style.display = "block";
      } catch {
      }
    }
    /** Semantic peers as chips (company embeddings only — quiet otherwise). */
    async loadSemanticPeers(name) {
      try {
        const data = await fetchJson(
          `/api/graph/semantic/${encodeURIComponent(name)}?k=8`,
          isSemanticResponse
        );
        if (!data.neighbors.length) return;
        getEl("peers-chips").innerHTML = data.neighbors.map((n) => {
          const pct = Math.round(n.similarity * 100);
          const href = this.wikilinks?.get(n.name);
          const inner = `${escapeHtml(n.name.replace(/_/g, " "))} <b>${pct}%</b>`;
          return href ? `<a class="peer-chip" href="/entity/${encodeURIComponent(href)}" title="${escapeAttr(n.sector || "")}">${inner}</a>` : `<span class="peer-chip" title="${escapeAttr(n.sector || "")}">${inner}</span>`;
        }).join("");
        getEl("rail-peers").style.display = "block";
      } catch {
      }
    }
    /** Embedding-similar notes as clickable rows. */
    async loadSimilarNotes(filePath) {
      try {
        const data = await fetchJson(
          `/api/graph/similar/${encodeURIComponent(filePath)}?k=6`,
          isSimilarNotesResponse
        );
        if (!data.neighbors.length) return;
        getEl("similar-list").innerHTML = data.neighbors.map((n) => {
          const pct = Math.round(n.similarity * 100);
          return `
                    <a class="related-row" href="/entity/${encodeURIComponent(n.file_path)}"
                       title="${escapeAttr(n.file_path)}">
                        <span class="related-title">${escapeHtml(n.title.replace(/_/g, " "))}</span>
                        <span class="related-sim"><span class="related-bar"><span
                            class="bar-fill" style="width:${pct}%"></span></span>${pct}%</span>
                    </a>
                `;
        }).join("");
        getEl("rail-similar").style.display = "block";
      } catch {
      }
    }
    // --- wikilinks ------------------------------------------------------------- //
    async ensureWikilinkIndex() {
      if (this.wikilinks) return this.wikilinks;
      try {
        const data = await fetchJson(
          "/api/entities?limit=5000",
          isEntitiesResponse
        );
        const index = buildWikilinkIndex(data.entities);
        this.wikilinks = index;
        return index;
      } catch {
        return null;
      }
    }
    // --- page chrome -------------------------------------------------------------- //
    collectImages() {
      this.images = Array.from(
        document.querySelectorAll("#entity-content .rich-image")
      ).map((img) => ({ src: img.src, alt: img.alt || "Image" }));
    }
    /** Entry point for the lightbox (delegated via wireRichInteractions). */
    openLightbox(src) {
      const lightbox = getEl("image-lightbox");
      const image = getEl("lightbox-image");
      this.currentImageIndex = Math.max(
        0,
        this.images.findIndex((i) => i.src === src)
      );
      image.src = src;
      document.querySelector(".lightbox-caption").textContent = this.images[this.currentImageIndex]?.alt || "Image";
      lightbox.style.display = "flex";
      getEl("lightbox-prev").style.display = this.images.length > 1 ? "block" : "none";
      getEl("lightbox-next").style.display = this.images.length > 1 ? "block" : "none";
      document.body.style.overflow = "hidden";
    }
    navigateLightbox(direction) {
      if (!this.images.length) return;
      this.currentImageIndex = (this.currentImageIndex + direction + this.images.length) % this.images.length;
      const current = this.images[this.currentImageIndex];
      getEl("lightbox-image").src = current.src;
      document.querySelector(".lightbox-caption").textContent = current.alt;
    }
    toggleFullscreen() {
      if (!document.fullscreenElement) {
        void document.documentElement.requestFullscreen();
      } else {
        void document.exitFullscreen();
      }
    }
    updateFullscreenButton() {
      const btn = getEl("toggle-fullscreen");
      const icon = btn.querySelector("i");
      const text = btn.querySelector("span");
      if (!icon || !text) return;
      if (document.fullscreenElement) {
        icon.className = "fas fa-compress";
        text.textContent = "Exit Fullscreen";
      } else {
        icon.className = "fas fa-expand";
        text.textContent = "Fullscreen";
      }
    }
    exportContent() {
      const entity = this.entity;
      if (!entity) return;
      const facts = getEl("entity-metadata").textContent || "";
      const markdown = `# ${entity.name}

${facts.trim()}

---

${entity.content || ""}`;
      const blob = new Blob([markdown], { type: "text/markdown" });
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = `${entity.name.replace(/[^a-z0-9]/gi, "_")}.md`;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(url);
      showToast("Content exported successfully!", "success");
    }
    showError(message) {
      getEl("loading-state").style.display = "none";
      getEl("main-content").style.display = "none";
      const errorState = getEl("error-state");
      errorState.style.display = "flex";
      const paragraph = errorState.querySelector("p");
      if (paragraph) paragraph.textContent = message;
    }
    eventDateLabel(date, precision) {
      if (!date) return "\u2014";
      if (precision === "year") return date.slice(0, 4);
      if (precision === "month") return date.slice(0, 7);
      return date;
    }
  };
  new EntityPage();
})();
//# sourceMappingURL=entity.bundle.js.map
