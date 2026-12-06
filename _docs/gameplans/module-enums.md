# Module registry & enum discoverability gameplan

> **Shipped (P9A.1–P9A.6; targeted for release v0.76.0):** the `ModuleName` base +
> `resolve_module_name`, `derive_category` taxonomy, the `riko.ext.codegen` generator +
> committed `riko/modules/_names.py` (the flat `Modules` namespace +
> `Sources`/`Transforms`/`Sinks` buckets), value-taking `|`/`.pipe()` chaining,
> `list_modules`/`describe_module` introspection, and the `gen-names` CLI + drift guard.
> The discovery tree is re-exported from the **stable `riko`** surface (not
> `riko.modules`, whose `Module` already names the decorator base — the wrapper was
> named **`Modules`** (plural) to sidestep that collision). As-built detail:
> [IMPLEMENTED.md §24](../IMPLEMENTED.md#24-module-discovery); status:
> [PHASE_CHECKLISTS.md § P9A](../PHASE_CHECKLISTS.md).
>
> The `Sinks` bucket above is as-built history, not the end-state taxonomy. Workflow v2
> removes the fake `output` module and R5C removes the `write` module, so final module
> discovery has no sink category.

Design record for the "generated module enums" work, scoped to **core riko only**. The
`riko-microsoft` / Autopilot half is a downstream *consumer* of this work, owned by
[autopilot-provisioning.md](autopilot-provisioning.md) and planned separately
(`extensibility.external-packages`); it appears here only as the fake in-repo example
extension that proves the seam.

## Scope & resolved decisions

- **Scope:** P8 (registry/resolution seam) + **P9A** (enum + taxonomy codegen). No
  Microsoft code in `nerevu/riko`.
- **Strings stay canonical.** Enums are a typed *discovery* layer over string
  identifiers. JSON pipelines, entry points, configs, and the CLI keep using strings.
  Every enum member's `.value` **is** the canonical id; serialization always emits the
  value, never the member name.
- **Taxonomy is derived, not declared.** P9A shipped the user-facing module categories
  `Sources`/`Transforms`/`Sinks` from existing metadata. The final target keeps only
  module `Sources` and `Transforms`; `Sinks`, `ModuleCategory = "sink"`, and
  `SINK_NAMES` disappear when `output`/`write` leave module space. Endpoint/provider and
  data-format discovery are separate typed surfaces, `Backends` and `Formats`, backed by
  their own contracts/registries rather than pretending destinations are modules. The
  runtime execution-role `type` (`operator`/`processor`/`splitter`) remains a separate
  axis.
- **Provider grouping derives from the name prefix.** `ModuleMetadata.provider` is a
  module name's first dotted segment (`"riko"` when unqualified). A provider's modules
  form one class per provider whose members drop the prefix (`Example.LOOKUP`); the flat
  `Modules` alias keeps the full name (`Modules.EXAMPLE_LOOKUP`), and
  `list_modules(provider=)` filters by it. Provider classes ship from the plugin's own
  `riko.ext.codegen` run, not riko's `_names.py` (built-ins only).
- **No `.then()` — decision: Option C + `__or__`.** `.then()` is **rejected** (avoids a
  second chaining idiom and the `then`-means-callable semantic collision with §4
  callable pipes). Instead: (a) **extend the existing `.pipe()`** to accept a positional
  `ModuleNameLike` (`pipe.pipe("filter", conf=...)`), and (b) add a native
  **`__or__`/`__ror__`** so `pipe | "filter"` / `pipe | Transforms.FILTER` /
  `data | pipe` compose. Both are thin sugar over `_chain`, not a new object model. This
  is the literal **`RunnableSequence (a | b)`** equivalent that
  [ai-inference.md](ai-inference.md) (the LangChain-replacement gameplan) maps — and it
  stays on the pipe itself, **not** a forbidden `RikoRunnable` wrapper (that doc's key
  design rule).

## Identifier sanitizing

### One identifier sanitizer (R5)

Two normalizers exist and only one works. `ext/codegen.py`'s `enum_member_name`
collapses every run of non-alphanumerics and guards a leading digit;
`riko/base/_strutils.py`'s `pythonise` replaces four characters (`-`, `:`, `/`, `""`)
and ASCII-`replace`-encodes, so `"class"`, `"my module"`, `"foo.bar"`, `"1st"` and
`"café"` all reach generated source as identifiers — a workflow that runs fine through
`Pipeline` can `compile_workflow` to source that does not parse
([correctness-audit **R5**](correctness-audit.md#8-open-defect-register--features-branch-audit),
the `C6` "weaker duplicate" shape).

- One sanitizer in `ext/codegen.py` — the module that already owns generated-source
  formatting (`ruff_format`) — handling non-alphanumerics, leading digits,
  **`keyword.iskeyword`**, and collisions (suffix, deterministically);
  `enum_member_name` becomes the upper-case caller, `pythonise` the identifier caller.
- `compile_workflow` (`riko/runtime/_compile.py`) emits the sanitized id as the variable
  while the workflow document (`WorkflowDocument`) keeps the original string — ids stay
  canonical (§ Scope), exactly as enum `.value` does.
- Round-trip test over the pathological ids above, plus the
  `tests/internal/test_codegen.py::TestWorkflowModule` parity tests to prove the
  generated modules still match their workflow documents.

This is additive and gates nothing; sequence it with whichever of the two generators is
next touched.

## Slices

<!-- planning-slices: Generated by `manage codegen --planning`. Do not edit manually. -->
| Slice | Lands with | Status |
| --- | --- | --- |
| [fluent-discoverability · Installed-environment names and fluent stubs](#slices) |  | Planned |
| [stored-workflow-listing · Stored workflows in list_modules](#slices) |  | Planned |
| [identifier-sanitizer · One identifier sanitizer](#slices) |  | Planned |
<!-- /planning-slices -->

**fluent-discoverability: Installed-environment names and fluent stubs.** Every module
in the installed environment is discoverable through generated names and fluent stubs.
The built-in names shipped with P9A (§ Scope); this slice holds the
installed-environment aggregate and the stubs:

- aggregate `riko.generated.Modules` covering the *installed* environment incl.
  entry-point extensions (the committed `riko/modules/_names.py` stays built-ins only,
  keeping the drift guard env-stable);
- align generated discovery with the final module set: `Sources` + `Transforms` only; do
  not carry `Sinks`, `write`, or fake `output` forward solely for compatibility;
- `.pyi` fluent stubs.

`Backends` and `Formats` already ship through their own discovery contracts
(`list_formats`), not module taxonomy.

Earlier notes call it P9.

**stored-workflow-listing: Stored workflows in list_modules.** `list_modules` lists
stored workflows (the `pipe_<id>` names the registered workflow stores supply) beside
modules, now that `describe_module` resolves them. Deferred on 2026-11-10 when the
describe modes were retired; scheduled 2026-12-05 ahead of cli.core-commands, so
`riko modules list` lists every name `riko modules describe` accepts.

**identifier-sanitizer: One identifier sanitizer.** One sanitizer in `ext/codegen.py`
turns module names and workflow node ids into valid Python identifiers for both
generators, as § One identifier sanitizer describes; it flips the strict xfail
`tests/internal/test_codegen.py::TestPythonise::test_pythonise_yields_valid_identifiers`.
