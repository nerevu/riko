Changelog
=========

v0.78.0 (Unreleased)
--------------------

New
~~~

- ``riko``:

  - errors: ``RemovedOptionError``, ``InvalidPipelineError``, ``EmptyPipelineError``,
    ``UnsupportedTargetError``, and ``CancelledCallError``
  - ``async_chain`` (and ``async_chain.from_iterable``), ``alist``, ``materialize``, and
    ``as_async(cooperative=…)``
  - ``list_module_metadata``, ``get_temp_path``, ``async_get_temp_path``, and
    ``Formats.JSONL``
  - ``input_schemas`` and ``dependencies`` via ``describe_module``
  - the ``"riko"`` logger's level and handlers govern every riko module's logging
  - ``Backends``, ``DocumentShape``, ``Executor``, ``ExecutionSettings``,
    ``OneShotResource``, ``ReusableResource``, and ``UserAgent``

- ``riko.Pipeline``, an immutable, runnable workflow:

  - build one with ``Pipeline.from_module``
  - chain modules by attribute (``pipeline.sort``), ``pipeline.pipe(name)``,
    ``pipeline | name``, or ``pipeline.map(fn, identity=…)`` (``riko.IdentityMode``)
  - configure it with ``with_context``, ``with_resource``, ``with_input_schemas``, and
    ``with_execution``
  - share a value, client, or connection across its modules with ``riko.Resource``
  - use ``with_execution(overrides={"branch_buffer": …})`` to cap its runs' ``split``
    branches, or ``with_execution(strict=True)`` to check them
  - call it with items, iterate it, or use ``pipeline.open()`` as a context manager
  - async runs only support asyncio and raise ``RuntimeError`` on Trio
  - fan it out into branches with ``pipeline.split(splits, *, isolate=True)``
  - merge it with other pipelines with ``pipeline.union(*others)``
  - read up to ``with_execution(concurrency=…)`` async ``union`` and ``join`` inputs
    concurrently
  - a run raises before reading when it needs more than ``RIKO_NODE_THREADS``
    threads or more than its caller's open runs leave free

- ``Workflow`` graph (``RikoNode``/``PortEdge``/``Endpoint``) that a ``Pipeline`` runs:

  - Build one from a ``PipeDag``, ``PipeDef``, or workflow document
    (``riko.WorkflowDocument``).
  - ``run-pipe`` can now run a ``WorkflowDocument``.
  - ``PipeDag`` now wires entry ports and ``modules`` entry names.

- ``riko.ext``:

  - the node, edge, and write-target classes (e.g., ``ModuleNode``, ``FileTarget``)
  - ``register_workflow_store``, ``register_target``, and ``temporary_registrations()``
  - ``prepare`` on module pipe callables, returning a ``PreparedCall``
  - the ``workflow`` decorator and ``CompiledInputSchemas``
  - the ``Dispatcher``, ``SupportsRead``, ``SupportsWrite``, and ``SupportsActions``
    protocols, ``WriteCapabilities``, and ``TargetRegistry``
  - ``auto_close``/``aauto_close`` for closing a stream's sources when iteration ends
  - the ``ModuleMetadata.category`` property

- Modules and options:

  - ``ModuleMetadata.provider``, ``list_modules(provider=…)``, and codegen that reads
    a plugin's provider from its dotted module name.
  - ``fetchdata`` optimizes JSON parsing with the ``perf`` extra.
  - Feed discovery finds JSON Feed links and resolves relative links against the page.
  - ``user_agent`` on the HTTP-fetching modules and ``riko.async_url_open``
  - ``link_type`` on ``feedautodiscovery`` with ``riko.FeedType`` defaults
  - ``verbose`` on ``exchangerate``
  - ``nativereplace`` on ``regex`` rules to keep a literal ``$N`` in the replacement
  - ``default`` on ``sort`` rules and ``isolate`` on ``split``.

- ``RIKO_*`` environment variables that override runtime defaults (see FAQ).

Changes
~~~~~~~

- Pipelines and workflows:

  - ``Context`` and its ``inputs`` are now immutable.
  - In a workflow run, the ``input`` module reads each input named in ``input_schemas``
    from ``inputs``, else from the schema's ``default``, instead of prompting.
  - The run raises when neither ``inputs`` nor ``default`` is present.
  - A ``PipeDef`` no longer requires ``wires`` or a wire/endpoint ``id``.
  - ``build-workflow`` emits a ``WorkflowDocument`` instead of a ``PipeDef``, reads
    stdin when no path is given, and takes ``--format`` and ``-c``/``--compact``.
  - ``compile-workflow`` takes a ``WorkflowDocument`` instead of a ``PipeDef`` (convert
    ``PipeDef`` with ``build-workflow`` first).
  - ``run-pipe`` prints a riko error as one line instead of a traceback.
  - ``as_async`` closes a closable sync iterator once it is exhausted, closed, or fails,
    as it already did for a generator.

- riko now raises on invalid input instead of ignoring it or yielding nothing:

  - an unopenable fetch ``url``, e.g., a missing file or a 4xx/5xx response
  - repeated JSON keys (``build-workflow``, ``compile-workflow``)
  - a ``PipeDef`` or ``PipeDag`` with unknown keys, or a ``PipeDef`` with configuration
    on ``_OUTPUT``, non-string configuration keys, or keys that differ only in case
  - a non-source workflow module's ``pipe()`` called without items
  - two plugins declaring the same ``riko.modules`` entry point
  - a writer or converter option with ``export(items, "list")`` or ``"tuple"``
  - ``write`` with an unknown ``fmt``, or a ``dest`` extension that names no format
    when ``fmt`` is omitted
  - an unknown ``@processor``/``@operator``/``@splitter`` option at decoration time
  - a workflow that reads a non-existing output port

- Renamed (old → new):

  - ``convert-dag`` → ``build-workflow``
  - ``compile-pipe``/``riko.compile_pipe`` → ``compile-workflow``/``compile_workflow``
  - ``riko.UnsupportedPipelineError`` → ``UnsupportedWorkflowError``
  - ``riko.async_map``'s ``connections`` → ``limit``
  - ``riko.export``'s ``type_`` → ``typ``
  - ``riko.get_async_temp_file`` → ``async_get_temp_file``
  - ``riko.Targets`` → ``riko.Formats`` (without the ``LIST``/``TUPLE`` members;
    ``export`` still takes ``"list"``/``"tuple"``)
  - ``riko.list_targets`` → ``riko.list_formats``
  - ``riko.ext.register`` → ``register_module``
  - ``ModuleRegistry.catalog_names()`` → ``discovered_names``
  - ``ModuleRegistry.registered_names()`` → the ``registered_names`` property
  - ``ModuleRegistry.resolve(name, interface)`` → ``require(name, is_async=False)``
  - ``ModuleRegistry.definition`` → ``load_definition``
  - ``ModuleRegistry.register(definition)`` → ``register(entry)``
  - ``ModuleDefinition.get_pipe(interface)`` → ``get_pipe(is_async=False)``
  - The ``processor``/``operator``/``splitter`` decorators' ``parse`` method →
    ``normalize_input`` (``operator.aparse`` → ``anormalize_input``)
  - ``urlparse``'s ``parse_key`` option → ``normalize_key`` (``parse_key`` is ignored)
  - ``write``'s ``url``/``target`` options → ``dest``/``fmt``
  - ``riko.isasync``/``issync`` → ``is_async``/``is_sync``
  - The decorators' ``isasync`` option and pipe attribute → ``is_async``

- Module authoring:

  - Registering a module under a built-in or entry-point name requires ``replace=True``.
  - ``ModuleDefinition`` is now keyword only. Calling positionally raises ``TypeError``.
  - ``ModuleDefinition(module=…)`` → ``ModuleDefinition.from_module(module, name=…)``
  - The ``ModuleDefinition.module`` attribute is gone.
  - ``ModuleDefinition.name`` falls back to the pipe's name
  - Pass ``from_module(name=…)`` when an entry point key differs from its module's name
  - ``get_module_metadata(…)`` returns ``None`` for an unknown module instead of raising
  - ``ModuleMetadata`` is now keyword-only.
  - ``ModuleMetadata.subtypes`` and a pipe's ``subtypes`` are immutable ``frozenset``\s
  - ``@processor``, ``@operator``, and ``@splitter`` work without parentheses
  - All ``pipe``\s must return an iterator and ``async_pipe``\s an async iterator, as
    must each branch a splitter returns. A run otherwise raises.
  - Pipes now parse ``conf`` on every call. Use ``pipe.prepare(conf=…)`` to parse once.

- I/O and async:

  - ``riko.async_map_stream`` is an async context manager, and keeps source order by
    default. Use ``ordered=False`` for completion order.
  - ``riko.async_map`` runs at most ``RIKO_CONCURRENCY_LIMIT`` calls at once by default
  - ``riko.async_url_open`` times out after ``RIKO_FETCH_TIMEOUT`` seconds by default
  - ``riko.async_map``'s ``limit`` is keyword-only
  - ``riko.async_map`` and ``riko.async_map_stream`` raise ``CancelledCallError``
    instead of dropping the result when a mapped call is cancelled
  - ``async_map``'s ``limit`` and ``async_url_open``'s ``timeout`` now take ``inf``, not
    ``0``, for no limit/timeout
  - ``async_map_stream``'s ``limit`` and ``buffer`` take an integer or ``inf``

- Modules:

  - ``sort`` orders strings numerically when every value is a number or numeric string.
  - ``split`` streams instead of materializing its source.
  - ``uniq``'s ``limit`` takes ``inf`` to remember every value. ``0`` or a bool raises.
  - A ``split`` branch may fall up to ``RIKO_BRANCH_BUFFER`` items behind its siblings.
    A run where a sibling falls further behind fails with a ``PipelineError``.
  - ``hash`` now gives the same value in every process, whatever ``PYTHONHASHSEED`` is.
  - ``fetchtext`` drops byte order markers (BOM). Unset ``strip_bom`` to keep them.
  - ``rename`` with an empty ``newval`` renames the field instead of deleting it.
  - Consecutive ``regex`` rules with ``seriesmatch=False`` now run in one pass.
  - ``subelement`` yields a ``None`` token for a path whose value is ``None``.
  - In a dotted field path, e.g., ``author.name``, ``-1`` no longer reads a list's last
    element; and a trailing ``.``, e.g., ``author.``, is no longer ignored.
  - Of overlapping ``itembuilder`` keys (``author``, ``author.name``), the later wins.
  - ``datebuilder`` emits a JSON-friendly date dict instead of ``struct_time``.
  - Ambiguous timezone abbreviations always resolve to one zone, e.g., ``IST`` to
    Europe/Dublin, never Asia/Kolkata.
  - Sync ``udf`` with a ``func`` that returns an awaitable raises instead of yielding.
  - Processors that assign a stream of results (e.g., ``tokenizer`` with ``emit=False``)
    now always assign a list. Pass ``count="first"`` to assign only the first result.
  - A processor result of ``None`` is now assigned as a null field.
  - ``exchangerate`` raises on a response with no ``rates``, a non-finite rate, or
    non-positive rate instead of emitting ``0``, NaN, or a negative value.
  - URL fetchers like ``exchangerate`` time out after ``RIKO_FETCH_TIMEOUT`` seconds.
  - ``fetchdata`` yields nothing for an empty HTML file.
  - An async operator's ``async_pipe`` returns an async iterator: drop the ``await``.
  - Async processor and splitter results also work with ``async for``.
  - An async processor reads a sync iterable lazily, so unbounded inputs don't hang.
  - ``uniq`` now tells ``False``/``True`` from ``0``/``1``, and ``1.0`` from ``1``.

Removed
~~~~~~~

- Pipelines and workflows:

  - ``SyncPipe``, ``AsyncPipe``, ``SyncCollection``, ``AsyncCollection``, ``PipeState``,
    and their ``parallel``/``workers``/``threads``/``pool`` arguments. Use ``Pipeline``.
  - ``subscribe``/``publish`` (``Pipeline`` reserves the names; not available yet).
  - ``build_pipeline``, ``extract_dependencies``, ``convert_dag``, and
    ``parse_pipe_def``. Use ``Workflow.parse`` instead.
  - Execution modes and ``riko.ExecutionMode``. Passing ``mode=`` to a pipe raises.
  - ``Context``'s ``mode``, ``describe_input``, and ``describe_dependencies``: use
    ``describe_module`` or ``flow.input_schemas``/``flow.dependencies``
  - ``Context``'s ``submodule`` and ``verbose`` attributes and keyword arguments: set
    the level on the ``"riko"`` logger instead of ``verbose``

- Old → replacement:

  - ``riko`` submodules: ``autorss``, ``cast``, ``collections``, ``compile``,
    ``context``, ``currencies``, ``dates``, ``dotdict``, ``locations``, ``parsers``,
    ``paths``, ``pprint2``, ``topsort``, ``bado.io``, ``ext.names``, and
    ``types.compile`` → private; except ``CastType`` and ``SortableCastType`` → ``riko``
  - ``riko.ext`` submodules: ``config``, ``decorators``, and ``registry`` → ``riko.ext``;
    except ``reset_registry`` → ``temporary_registrations()``
  - ``processor``, ``operator``, and ``splitter`` from ``riko.modules`` → ``riko.ext``
  - ``riko.modules.list_modules`` → ``riko.list_modules``
  - ``async_url_open``/``async_write``/``async_read``/``get_async_temp_file`` from
    ``riko.bado`` → ``riko`` or ``riko.io``. The last as ``async_get_temp_file``.
  - ``list_modules(show_metadata=True)`` → ``list_module_metadata``
  - ``get_temp_file``'s ``as_path`` → ``with get_temp_path(delete=False) as path``
  - ``riko.ext.derive_category`` → the ``ModuleMetadata.category`` property

- Modules:

  - Passing a decoration option (e.g., ``skip_if``, ``ftype``, ``ptype``) to a module
    call now raises ``TypeError``. Set it in the decorator instead.
  - Passing a ``processor``/``operator``/``splitter`` decorators' ``parse`` option now
    raises ``TypeError``. It never had an effect.
  - ``regex``'s ``offset`` rule key and ``multi`` conf key, both now ignored, and its
    rule ``default`` key, which now raises ``TypeError``. Set ``default`` on the conf
    by field, e.g., ``{"default": {field: value}}``.

Fixes
~~~~~

- Defects that earlier 2026 releases introduced in:

  - riko's errors, async runs and async I/O, compiling, writing, and exporting
  - item fields, field assignment, configuration lookups, and dates
  - module decorators and their options, and required module arguments
  - plugin module loading and registration
  - ``loop``, ``exchangerate``, ``fetchtable``, ``regex``, and ``sort`` modules
  - the ``filter`` module's comparisons
  - JSON and feed parsing, fetching and feed discovery, and URL and path resolution

- Dates:

  - Now parses feed entry dates ``feedparser`` can't, e.g., ``May 1, 2012 9:01:00 EST``.
  - Timezone abbreviations no longer depend on the month riko is imported: daylight
    names (e.g., ``CDT``, ``EDT``) resolve and ``CST`` is always US Central.
  - ``filter``'s ``after``/``before`` rules now warn and ignore out-of-range timestamps.
  - Repeatedly parsing the same unparseable date string no longer leaks memory.

- Fetching:

  - Correctly handles: UTF-16 text and empty text
  - Now closes its response after a failure
  - ``fetchdata`` yields a dict for text-only XML roots
  - ``fetchpage`` returns ``""`` when ``end`` directly follows ``start``, and async
    ``fetchpage`` also when ``start`` isn't found
  - ``csv`` yields nothing for an empty CSV file
  - ``async_url_open`` recognizes file names starting with ``http``
  - ``fetchpage`` with ``detag`` decodes character references, e.g., ``&amp;`` -> ``&``,
    and no longer splits a word containing one

- Modules:

  - Item fields:

    - A field whose name contains a dot (e.g., ``"No. of Journeys"``) stays one field
      instead of splitting into nested fields.
    - A field whose value is a ``{"type": …, "value": …}`` mapping keeps its mapping
      instead of being replaced by its ``value``.
    - A field with an all-digit name (e.g., ``"2020"``) no longer reads as missing.
    - ``rename`` now renames a field named by a dotted path instead of copying it (or,
      with no ``newval``, deleting it)
    - A dotted path (e.g., ``a.b``) now reads as missing when ``a`` holds text or a
      number, instead of returning ``a``'s value.
    - An ``assign`` of ``""`` names the field ``""`` instead of the module's name.
    - A ``field`` of ``""`` reads the field ``""`` instead of the whole item.

  - A pipe with no module is now named after its function instead of crashing.
  - ``strconcat`` now resolves a ``terminal`` reference in a ``part`` list to that
    terminal's next value instead of joining the reference itself as text.
  - ``typecast`` to ``int`` yields its default for ``"inf"`` and out-of-range values.
  - ``filter`` resolves relative dates like ``"today"`` per evaluation, so they advance.
  - A ``sort`` rule without a ``type`` no longer raises when some items lack the field
    and the rest hold dates.
  - A ``bool`` ``sort`` rule over a nested value, e.g., a mapping, now sorts the value
    by truthiness instead of raising ``AttributeError``.
  - ``join`` with ``join_key`` or ``other_join_key`` set to ``""`` matches items on
    their ``""`` field instead of raising ``IndexError``.
  - ``count`` and ``sum`` now honor a ``""`` group field instead of ignoring it.
  - ``subelement`` now honors a ``""`` group field instead of raising ``IndexError``.
  - ``tokenizer`` skips whitespace-only tokens, e.g., ``"a, ,b"`` yields ``a``, ``b``.
  - ``count`` and ``sum`` warn and skip items without a value for their group field
    instead of grouping them with ``""``.
  - ``count`` and ``sum`` by a group field hold one total per group instead of every
    item (async runs still read the whole input first).
  - ``sum`` warns and skips a missing or non-numeric value instead of raising.
  - ``strtransform`` now warns and keeps the value instead of raising when a string
    transform follows ``count`` or ``find``.
  - ``join``'s ``lower`` and ``filter``'s ``contains``/``doesnotcontain`` options are
    now language agnostic: ``"Straße"`` matches ``"STRASSE"``.
  - ``regex`` rules now apply to an empty field, e.g., ``^$`` matches ``""``.
  - ``rssitembuilder`` now supplies a default date instead of ``None`` when an item's
    ``pubDate`` reads a missing field.
  - ``write`` with an append ``mode``, e.g., ``"ab"``, correctly adds CSV/NDJSON rows.
  - ``write`` with an append ``mode`` raises for whole-document formats, e.g., ``json``

Dev
~~~

- Added and changed ``manage`` commands and ``lint`` selectors. See ``manage --help``
  for details. ``manage codegen`` replaces the removed ``gen-config``, ``gen-names``,
  and ``gen-pipelines`` scripts.

v0.77.3 (2026-08-31)
--------------------

Dev
~~~

- Added ``manage lint --yaml``/``--actions`` and ``manage prettify --yaml`` to lint and
  format YAML with ``yamlfmt``, ``actionlint``, and ``shellcheck``; wired into CI/tox.

- Reformatted workflow and config YAML with ``yamlfmt`` and added a
  ``riko/cli/.yamlfmt`` config.

v0.77.2 (2026-08-31)
--------------------

Dev
~~~

- Set CI ``PYTHONHASHSEED`` and ``pytest-timeout`` to match the tox environment.

v0.77.1 (2026-08-31)
--------------------

Dev
~~~

- Fixed the ``manage release-notes`` CI installation.

v0.77.0 (2026-08-31)
--------------------

New
~~~

- Riko's exceptions now share a ``RikoError`` base, grouped under ``ModuleError``,
  ``PipelineError``, and ``PubSubError``.

- Promoted ``RikoError``, ``as_async``, ``async_map``, and ``async_map_stream`` to the
  top-level ``riko`` surface.

- Promoted ``async_url_open`` onto the top-level ``riko`` surface; it works both as an
  awaitable and as an async context manager (``async with``).

- Added ``url`` as a supported cast target so the ``ftype``/``ptype`` decoration options
  can cast a field to a URL.

- The ``processor``, ``operator``, and ``splitter`` decorators now reject decoration
  options owned by a different decorator (e.g., ``embed`` on ``@processor``, ``skip_if``
  on ``@operator``) with a ``TypeError``.

- A ``riko.modules`` entry point may now name a Python module directly. The registry
  reads its ``pipe``/``async_pipe`` and uses the module docstring summary as the
  description.

- Entry point extensions can now directly name a Python module in place of a
  ``ModuleDefinition``.

Fixes
~~~~~

- The async pub/sub and spool examples no longer leak memory.

- The ``csv`` and ``fetchtable`` modules no longer leak the fetched file when
  ``has_header`` is false and the file is buffered for a second read.

Dev
~~~

- Centralized the various ``skipif(issync)`` test marks into a single ``skipif_issync``.

- Added pub/sub sync/async streaming coverage and strict-xfail tripwire.

- Included the ``examples`` directory in the test suite (doctests and the compiled
  ``pypipelines`` examples).

- Added the ``gen-pipelines`` script (and ``manage codegen --mode pipes``) to recompile
  each ``pipelines/pipe_*.json`` into its ``pypipelines/pipe_*.py`` Python module, in
  both ``examples`` and ``tests``.

- Added CI smoke tests, ``perf``/``finance``/``slow`` test markers, and standardized
  the async test helpers.

- ``manage codegen`` now reports the generated files it writes.

- Made pytest warnings fail so future memory leaks no longer slip through.

- Added the ``manage release-notes`` command to draft release-notes from the changelog.

v0.76.1 (2026-08-28)
--------------------

Dev
~~~

- Upgraded and pinned ``ruff`` (with the accompanying lint/format fixups).

- Fixed a false positive in the docs-consistency test's status-banner matching.

v0.76.0 (2026-08-27)
--------------------

New
~~~

- ``LoopModule.embed`` now uses ``LoopableModuleId``, so embedding a non-loopable module
  in a loop is a static type error.

- Added a **typed module-name discovery surface**. ``riko.Modules`` is a flat namespace
  over every built-in module, and ``riko.Sources``/``riko.Transforms``/``riko.Sinks``
  are ``StrEnum`` groupings by data-flow role. E.g., ``SyncPipe(Sources.FETCH)`` behaves
  like ``SyncPipe("fetch")`` and ``pipe | Modules.FILTER`` like ``pipe.filter()``.

- Added ``category`` filtering (``source``, ``transform``, ``sink``) to
  ``riko.list_modules``.

- Added ``describe_module`` to view built-in's fully populated ``ModuleDefinition``.

- Added ``riko.ext.derive_category`` to get a module's discovery category (``source``,
  ``transform``, or ``sink``).

- Added ``processor.parse(…)`` and ``operator.aparse(…)``.

- Added the ``gen-names`` script (and ``manage codegen --mode names``) to regenerate
  ``riko/modules/_names.py`` from the built-in catalog.

- Added the ``write`` module, a sink that serializes a stream to ``conf['url']`` (a
  ``str`` or ``Path``) with a ``Targets`` converter. ``target`` defaults to the url's
  extension when it names a known converter, else ``json``.

- Added ``riko.async_write`` (anyio-native counterpart of ``meza.io.write``) and
  ``riko.get_async_temp_file`` (async analog of ``get_temp_file``).

- Added ``riko.async_read``, which reads a local ``file://`` path as bytes or text.

- Added ``BasicCastType.DATETIME``, so the ``ftype``/``ptype`` decoration options
  preserve the time of day rather than truncate to a date.

- Added a typed ``riko.Targets`` ``StrEnum`` for ``export``/``write`` formats (``csv``,
  ``geojson``, ``json``, ``list``, ``tuple``, plus ``ofx``/``qif`` with the ``finance``
  extra).

- ``cast_datetime`` exposes its keyword-only ``try_local_tz``, so a relative date can
  resolve in the local timezone instead of UTC.

- ``compile-pipe`` now reads the ``PipeDef`` (pipe definition) from stdin when the path
  is ``-`` or omitted. It also composes with ``convert-dag`` in a shell pipeline. An
  unreadable or malformed ``PipeDef`` now warns and exits non-zero.

- Added ``-v``/``--verbose`` to ``compile-pipe`` to report the modules used and bytes
  written to stderr.

- Added ``SyncPipe.subscribe`` and ``SyncPipe.publish`` for in-process fan-out.
  ``publish`` both seeds a sender (``SyncPipe.publish(items, "alerts")``) and chains one
  (``pipe.publish("alerts")``).

- The ``udf`` and ``aggregate`` modules now await an async ``func`` in an async run.

- Added ``currencyformat`` conf keys ``locale`` (override the currency's own locale) and
  ``clean`` (render the result's non-breaking space as a plain space).

- ``encoding`` is now a declared conf key for ``fetch``, ``fetchdata``, ``fetchpage``,
  ``exchangerate``, and ``xpathfetchpage``.

Changes
~~~~~~~

- Modules:

  - Now categorized as a ``source`` rather than a ``transformer``. They move to
    ``Sources`` in the discovery tree and their ``assign``  default is now ``"content"``
    instead their module name (observable with ``emit=False``): ``rssitembuilder`` and
    ``urlbuilder``.

  - ``currencyformat`` formats each currency in its own locale rather than ``en_US``.
    E.g., ``EUR`` now renders ``1.000,33 €``. ``CURRENCY_CODES`` entries gained
    ``locale`` and dropped ``decimal_digits``/``rounding``.

  - ``simplemath`` requires ``op`` and ``other``, and ``subelement`` requires ``path``.

- A single-key ``{"value": X}`` mapping is no longer treated as a type/value sentinel,
  so ``DotDict`` leaves it nested instead of unwrapping it to ``X``. Only a mapping
  carrying both ``type`` and ``value`` is unwrapped now.

- Processors now map over **all** non-mapping iterables (e.g., ``list``/``tuple``), not
  just iterators. Previously, processors treated ``list``/``tuple``/etc. as a single
  value. See the "How does a processor map over items?" FAQ.

- ``riko.ext.resolver`` and ``riko.ext.pipelines`` are now explicitly private under
  ``riko.ext._resolver`` and ``riko.ext._pipelines``.

Fixes
~~~~~

- In an async run, operators now accept an async input stream (a ``Feed``) instead of
  raising ``TypeError: 'async_generator' object is not iterable``. The ``send`` module
  also completes its receivers when one of them fails.

- A module called without a required operand (e.g., ``udf`` without ``func``, ``send``
  without ``others``) now raises instead of failing later.

- A module whose ``conf`` lacks a required key now raises instead of degrading:
  ``filter``/``refind``/``regex``/``rename``/``strfind``/``strreplace``/``strtransform``
  need a ``rule``, ``itembuilder`` its ``attrs``, and ``strconcat`` its ``part``.

- A source module called without a ``url`` raises instead of returning an empty stream.

- The ``csv`` and ``fetchtable`` modules no longer crash with ``has_header=False``,
  which buffers to memory or disk; the default ``has_header=True`` still streams.

- The ``hash`` module now hashes the text form of non-string fields.

- The ``strconcat`` module drops only ``None`` parts, so a falsy part (``0``, ``False``,
  ``""``) is concatenated rather than silently skipped.

- The ``refind`` and ``strfind`` modules now slice the source text at the match position
  instead of splitting and re-joining on the pattern. This fixes ``location="at"`` for
  ``strfind`` (returned ``""``), ``location="before"``/``param="last"`` for  ``refind``
  (re-joined on the regex source), and ``location="at"``/``param="last"`` for ``refind``
  (returned a capture group, not the full match).

- The ``strtransform`` module accepts a list of rule ``args`` instead of raising
  ``AttributeError``, and its ``count``/``find`` transforms may return an ``int``.

- Async fetching with the ``fetch`` module now honors ``conf['encoding']``.

- Async fetching with the ``fetchdata`` module infers the parse format from the
  response ``Content-Type`` when the url has no extension.

- ``describe_module`` re-raises a nested ``ModuleNotFoundError`` naming the missing
  dependency, instead of returning ``None`` as if the module did not exist.

- Optional conf keys are no longer required by the typed conf contracts. So omitting one
  (e.g., ``sort``'s ``rule``, ``csv``'s ``encoding``) is no longer a pyright error.

- The ``join`` module no longer materializes its primary stream. It only retains and
  replays ``other`` now. It consumes primary streams lazily. Output order is unchanged.

- Modules that read a ``url`` (e.g., ``fetchdata``) now stream the response instead
  of downloading it first, unless ``memoize`` is set. Reading a text resource without
  ``memoize`` no longer fails with ``StopIteration``.

- The ``rename`` and ``regex`` modules no longer create a field the item lacks. They
  skip rules naming absent fields. A field holding ``None`` is still renamed/rewritten.

- ``rssitembuilder``'s ``pubDate`` default is the time the item is built, not the time
  ``riko`` was imported.

- The ``slugify`` module treats a ``None`` ``separator`` as unset and falls back to
  ``"-"`` instead of raising from ``python-slugify``.

- The ``datebuilder`` module now resolves shorthands at call time rather than at import,
  accepts every offset unit (``"2 weeks"``, ``"-1 month"``, ``"30 minutes"``) plus the
  ``"next week"``/``"last month"`` word forms, and raises one clear ``ValueError`` for
  anything it cannot convert. Sub-day offsets such as ``"1 hour"`` were previously read
  as times of day (``01:00`` today).

- ``cast_datetime`` accepts unsigned counts (``"3 days"``, not just ``"+3 days"``) and
  singular units (``"1 week"``), and no longer misreads a three-word string such as
  ``"3 days ago"`` as a future date.

- ``urlbuilder``'s ``param`` is now genuinely optional, and skips ``param`` without a
  ``key``.

- The ``currencyformat`` module yields ``""`` (instead of ``"$NaN.00"``) when the field
  is missing or not numeric to match the other text-producing modules.

- ``tokenizer``'s ``dedupe`` keeps the first occurrence of each token, so the input
  order survives. It is now ``PYTHONHASHSEED`` independent.

- ``tokenizer``'s ``token_key`` now falls back to ``"content"`` instead of raising
  ``TypeError: argument of type 'NoneType' is not iterable``.

- The ``urlbuilder`` module now raises when ``conf`` has no ``base`` instead of putting
  ``"None"`` in the url.

- The ``sort`` module now orders ``float``/``decimal`` fields when some items are
  missing it or hold an unparseable value. The invalid values are sorted as ``-inf``, so
  they appear first when sorting ``asc``.

- The ``dateformat`` module no longer discards the time of day. Its ``ftype`` was
  ``date``, which truncated the field before formatting. A ``datetime`` of ``20:45``
  rendered as ``00:00:00`` under the default ``"%m/%d/%Y %H:%M:%S"`` format and the
  ``%R``/``%I:%M`` specifiers its own docs advertised could never work.

- The ``regex`` module ignores unrecognized rule keys instead of raising.

- Superseded the long-broken ``bin/compile`` script with ``compile-pipe``.

Removed
~~~~~~~

- Removed the ``delay`` conf key from ``fetch`` and ``exchangerate``, along with the
  ``delay`` parameter on ``riko.bado.io.async_url_read``.

- Removed ``send``'s unused ``name`` conf key.

- Removed ``regex``'s ``convert`` and ``singlematch`` conf keys. Neither was read in any
  release.

- Removed the ``loop`` module's dedicated confs (``LoopRawConf``/``LoopConf``), the
  generated ``LoopObjconf``, and the legacy nested ``Embed`` descriptor. The ``loop``
  module has no ``conf`` of its own because it uses the embedded module's ``conf``. The
  embedded module is now set with the compact top-level ``embed`` keyword argument.

Dev
~~~

- ``manage test`` now correctly parses ``stop`` and ``verbose`` options.

- Threaded ``--where`` through ``manage lint --rst`` and ``manage lint``.

- Ported the ``bin/clean`` and ``bin/check-stage`` shell scripts to the ``manage clean``
  and ``manage check`` subcommands.

v0.75.0 (2026-08-15)
--------------------

New
~~~

- Added chaining to allow adding a ``SyncPipe``/``AsyncPipe`` to a pipeline by
  module name. This includes dynamic and dotted identifier names, e.g.,
  ``"microsoft.autopilot.ensure"``:

  - ``pipe | "tokenizer"``, ``pipe | ("tokenizer", conf)``,
    ``pipe | SyncPipe("sort", conf=…)``, and ``items | SyncPipe(…)``
  - ``pipe.pipe(name, conf=…)`` / ``pipe.async_pipe(name, …)``

- Added a **module registry and entry-point extension seam**. Extension authors can now
  register modules with ``riko.ext.register`` or via entry-points. Registered modules
  resolve like built-ins and appear in ``list_modules(…)``.

- Added ``reset_registry()`` to ``riko.ext.registry``. Added the ``registered_names``
  and ``catalog_names`` methods to ``riko.ext.ModuleRegistry`` for listing registered
  and entry-point names. ``resolve(…)`` returns a module's pipe, ``definition(…)`` its
  ``ModuleDefinition``, and ``ModuleDefinition.get_pipe(…)`` its sync/async pipe.

- Added to ``riko.ext.names`` the ``riko.ext.ModuleName`` ``StrEnum`` for module-name
  discovery, plus ``normalize_module_name`` and the ``ModuleNameLike`` alias. A user-
  defined ``ModuleName`` subclass is now accepted anywhere a module name is.

- The ``processor``, ``operator``, and ``splitter`` decorators now infer ``isasync``.
  An async function won't silently become a sync pipe callable if the author forgets
  ``isasync=True``. An explicit ``isasync=True`` is only needed when an ``async_pipe``
  is defined by a sync callable that isn't named ``async_pipe`` (e.g., a lambda), or for
  a typed API such as ``ModuleDefinition(async_pipe=…)``. A function named ``pipe`` that
  resolves async (an ``async def`` or ``isasync=True``) raises a ``TypeError``.

Changes
~~~~~~~

- Renamed the ``SyncPipe``/``AsyncPipe`` ``pool_scope`` value from ``"stage"`` to
  ``"pipe"`` (contrasting with ``"pipeline"``). A per-``pipe`` pool is released after
  each ``SyncPipe``/``AsyncPipe`` iteration and a ``"pipeline"`` pool is shared across
  the run. The default (``"pipeline"``) is unchanged.

- Module resolution now runs through a single compiler-free façade (``riko.ext``
  registry/resolver); runtime module resolution no longer imports the compiler.

- Python modules generated by ``compile-pipe`` now expose stable ``pipe``/``async_pipe``
  callables (instead of a function named after the ``pipe_<id>``), so a ``pipe_<id>``
  name resolves exactly like a built-in module.

v0.74.2 (2026-08-11)
--------------------

Changes
~~~~~~~

- Hardened the release/publish GitHub workflows: set explicit workflow permissions and
  skip re-uploading existing PyPI artifacts.

- Added ``pygments`` to the dev dependencies (RST linting).

Fixes
~~~~~

- Verified ``xpath`` strips XML namespaces (#20); moved content re-encoding into
  ``riko/_reencode.py`` and simplified the parsers.

v0.74.1 (2026-08-10)
--------------------

New
~~~

- Promoted ``async_return`` and ``async_sleep`` to the stable top-level ``riko`` API, so
  async module code and doctests import their helpers (and ``run``) from ``riko`` rather
  than ``riko.bado``.

Fixes
~~~~~

- ``manage test`` now correctly reads the ``cov`` flag (not ``cover``), so
  ``--cov=riko`` coverage works.

Documentation
~~~~~~~~~~~~~

- Corrected processor module docstrings: import ``run`` from ``riko`` and document the
  accepted ``item`` type as ``dict or Iter[dict]``.

- Converted ``docs/DAG_FORMAT`` to reStructuredText and folded ``API_STABILITY`` into
  the migration guide.

- Relocated internal planning docs (``ROADMAP`` and the gameplans) out of the user-
  facing ``docs/`` tree; streamlined a Cookbook example and backfill the changelog.

v0.74.0 (2026-08-06)
--------------------

New
~~~

- Added ``run-pipe --path`` for executing a pipe script from an arbitrary file.

- Added pipe definition compilation helpers: ``parse_pipe_def``, ``build_pipeline``,
  ``extract_dependencies``, ``compile_pipe``, and ``get_module_metadata``.

Changes
~~~~~~~

- Renamed ``riko.compile.compile`` to ``riko.compile.compile_pipe`` so it no longer
  shadows the builtin ``compile``.

- Added ``manage lint --rst`` to render every RST document and validate its internal
  links; run it under ``tox -e lint`` and in CI.

- ``manage test`` and ``manage lint`` now accept multiple paths.

Documentation
~~~~~~~~~~~~~

- Fixed the Cookbook ``split`` memory note, the README ``tokenizer``/``hash`` examples,
  and malformed tables in the FAQ and migration guide.

- Cleaned up the ``feedautodiscovery`` module description.

v0.73.1 (2026-08-06)
--------------------

Documentation
~~~~~~~~~~~~~

- Corrected and reorganized the README, Cookbook, FAQ, installation, migration,
  contribution, and credits documentation.

v0.73.0 (2026-08-05)
--------------------

Legacy removal: the ``legacy`` branch is the ``v0.72.x`` release; these are the
changes on top of it.

Changes
~~~~~~~

- **Removed the legacy nested-loop JSON shape** (a ``loop`` module carrying its
  submodule under ``conf["embed"]["value"]``) and its input converter. The canonical
  forms are the compact loop (top-level ``embed``) and, for processor loops, a direct
  node. The terminal ``output`` node marker is retained; only its treatment as a
  resolvable virtual module was removed.

- **Removed the legacy** ``Context`` **describe keyword arguments**
  (``describe_input=`` / ``describe_dependencies=`` and the ``_mode_from_kwargs``
  translation). The old keyword arguments now fall through ``**kwargs`` and are silently
  ignored, leaving ``mode=ExecutionMode.RUN``. Instead, pass
  ``mode=ExecutionMode.DESCRIBE_INPUTS`` / ``DESCRIBE_DEPENDENCIES`` / ``DESCRIBE``; the
  derived read-only properties are kept.

- **Removed** ``Objconf`` **entirely** (it was a deprecated factory in ``v0.72.0``).
  Import ``DynamicConf`` from the supported ``riko.ext`` surface.

- Promoted ``get_path`` into the stable surface (``riko.__all__``); cleaned up the
  public API surface.

- Completed async parity: added lazy async streams and structured pool execution; split
  ``helpers.py`` / ``utils.py`` into focused private Python modules.

Removed
~~~~~~~

- Removed legacy top-level compatibility imports that were outside ``riko.__all__``:
  ``Objectify`` / ``objectify`` moved to ``riko._objectify``, ``listize`` moved to
  ``riko._iterutils``, ``get_abspath`` moved to ``riko.paths``, and ``replacer`` moved
  to ``riko._strutils``. These homes are private/non-stable; callers should avoid
  depending on them or keep their own compatibility copy.

Fixes
~~~~~

- Unified the HTTP backend regardless of params.

- Preserved falsy non-``None`` typed-sort defaults instead of ``""``; treated falsy
  values as present rather than missing (only ``None`` becomes ``[]`` in ``listize``).

- Distinguished ``list`` vs ``tuple`` in the repr cache and bypassed it for unhashable
  args; supported true union dataclasses.

- Stopped mutating a compiled Python module's ``__name__``.

v0.72.2 (2026-08-05)
--------------------

Changes
~~~~~~~

- Added a GitHub publishing workflow.

Fixes
~~~~~

- Added missing README links and a lint option.

v0.72.1 (2026-08-05)
--------------------

Fixes
~~~~~

- Stopped masking legitimate module import errors.

- Failed gracefully on filter parse errors; raised on unsupported filter operations.

- Preserved falsy non-``None`` ``DotDict`` values; used an empty string for the URL
  cast default.

- Cast ``"now"`` as a ``datetime``; passed ``_tzinfo`` for zone-less ``struct_time``.

- Gracefully parsed missing indexes; used the correct command help text.

v0.72.0 (2026-08-03)
--------------------

New
~~~

- Added sub-module looping (per-parent loop semantics).

- Added async pub/sub, and ``compile-pipe --async`` to generate an async Python module
  from a pipe definition (``PipeDef``).

- Added split-module compilation support.

Changes
~~~~~~~

- **Replaced Twisted with AnyIO** as the async runtime. Twisted is no longer
  imported or importable; ``riko.bado`` now runs on AnyIO. Install the ``async`` extra
  (AnyIO + httpx) to enable async processing; ``backend`` is ``"anyio"`` when it is
  available and ``"empty"`` in a sync-only install. There is no
  ``RIKO_ASYNC_BACKEND`` selector. Code using the old Twisted/``deferred`` API must move
  to native ``async`` / ``await``.

- Application-facing async runtime helpers are re-exported through top-level ``riko``;
  prefer forms such as ``riko.run``, ``riko.backend``, and ``riko.isasync`` over
  backend-specific imports.

- Made the compact loop form canonical and documented loop behavior.

- Emitted lowercase compilation keyword arguments; used ``int``/``float`` instead of
  ``number``.

- Made ``issync``/``isasync`` public; renamed CLIs.

Fixes
~~~~~

- A ``SyncCollection`` whose iteration raises now ends in a ``FAILED`` state instead of
  ``CLOSED``.

- Awaiting an ``AsyncPipe`` or ``AsyncCollection`` after a partial read (or calling
  ``async_pipe`` on a partly read ``AsyncCollection``) now yields the remaining items
  instead of restarting it. Awaiting it again after exhaustion yields nothing.

v0.71.2 (2026-07-23)
--------------------

Changes
~~~~~~~

- Dropped PyPy support and updated documentation.

Fixes
~~~~~

- Made date parsing deterministic.

- Fixed file resource cleanup.

- Hardened feed entry text fallbacks; handled feed entries without descriptions.

- Fixed py3.12/py3.13 optional/non-optional CI regressions.

v0.71.1 (2026-07-23)
--------------------

Changes
~~~~~~~

- Bumped pyasn1, soupsieve, and cryptography dependencies.

v0.71.0 (2026-07-21)
--------------------

Changes
~~~~~~~

- **Replaced** ``Objconf`` **with** ``DynamicConf``. ``Objconf(…)`` becomes a
  compatibility factory (emits ``DeprecationWarning``). Import ``DynamicConf`` from
  ``riko.ext`` instead (or ``riko.ext.config``, beside ``get_conf_type``).

- Completed the async lifecycle and source parity; achieved sync/async chaining parity.

- Autogenerated ``riko/types/configs.py`` with drift detection.

- Renamed the console script; sorted tests into public/internal/functional.

v0.70.0 (2026-07-21)
--------------------

New
~~~

- Added dynamically generated modules and metadata (``riko.ext.ModuleMetadata``).

- Added ``PipeDag`` (bare-bones DAG) format and the ``convert-dag``/``compile`` CLIs.

- Added ``riko.convert_dag`` as the programmatic API for expanding ``PipeDag``
  into a full pipe definition (``PipeDef``).

- Added ``riko.list_targets`` to list the available ``export`` formats.

- Added ``riko.UnsupportedModuleError`` and ``riko.UnsupportedPipelineError``.

Changes
~~~~~~~

- **Established a three-tier public API boundary** (stable ``riko``/``riko.api``,
  extension ``riko.ext``, private ``_*``). ``riko.ext.decorators`` re-exports the
  ``processor``, ``operator``, and ``splitter`` decorators, and ``riko.ext.protocols``
  re-exports the wrapper protocols (e.g., ``SyncOperatorWrapper``).

- **Added pipe/collection lifecycle** — ``SyncPipe``/``AsyncPipe``/collections are now
  single-execution. Re-iterating an exhausted, closed, or failed pipe yields an empty
  stream rather than re-running it. Chaining is allowed while ``NEW`` / ``RUNNING`` /
  ``EXHAUSTED`` but raises ``PipelineStateError`` on ``CLOSED`` / ``FAILED``. Added the
  ``PipeState`` enum, read-only ``state`` / ``closed`` / ``exhausted`` / ``failed``
  state, sync ``close`` / ``terminate``, async ``aclose``, and context-manager cleanup.

- **Converted the** ``Context`` **describe booleans to an** ``ExecutionMode`` **enum**
  (``RUN`` / ``DESCRIBE_INPUTS`` / ``DESCRIBE_DEPENDENCIES`` / ``DESCRIBE``);
  ``describe_input`` / ``describe_dependencies`` are now read-only properties derived
  from ``mode``.

- Made ``OperatorReturnKind`` an enum; added inference diagnostics.

- Split ``riko/modules/__init__.py`` into leaf submodules; removed shared mutable
  ``Module`` state.

Removed
~~~~~~~

- Removed ``riko.bado.return_value`` entirely; use an ordinary ``return`` from async
  functions. ``coroutine`` is not its replacement: it marks pub/sub generator pipelines
  using ``send`` / ``receive`` and is not an async marker.

Security
~~~~~~~~

- Hardened XML parsing against XXE/entity-expansion (disabled entity resolution, DTD
  loading, and network access under lxml).

Fixes
~~~~~

- Corrected date arithmetic; applied stable sorts in reverse rule order; stopped
  equating both-missing values on joins.

- Handled PEP 604 unions in ``fromdict``; cleaned up worker pools on exit.

- Enforced timeout deadlines on blocking sync reads; treated async ``timeout=0``
  as "no timeout" (consistent with sync).

- Hardened pub/sub ``close``/``send`` against exhausted generators and receive-queue
  overflow; delivered only the keyword arguments a user ``func`` declares.

- Guarded ``fcntl`` for Windows compatibility.

- Made numerous correctness fixes to casting, iteration, and typing.

v0.69.0 (2026-07-14)
--------------------

New
~~~

- Added ``riko.cast.SortableCastType``, the cast types a sort rule can order by.

Changes
~~~~~~~

- Refactored pipe compilation; centralized caching; intelligently generated assignments.

- Replaced ``ItemArg`` with ``Item``.

- The ``operator`` and ``splitter`` decorators gained ``parse(…)`` to wrap each input
  item in a ``DotDict`` (a non-mapping value becomes ``{"content": value}``).

- Added async timeout parsing.

Performance
~~~~~~~~~~~

- Cached filter rules and ``_from_hashable``; optimized conf, date, and file parsing;
  bypassed the cache for dynamic confs.

v0.68.1 (2026-07-13)
--------------------

Fixes
~~~~~

- Fixed remaining lint errors; corrected the ijson version spec.

v0.68.0 (2026-07-13)
--------------------

New
~~~

- Added pub/sub, the ``fetchtable`` and ``aggregate`` modules, stream exporting, and
  async URL encoding/decoding.

- Added ``riko.Context`` to configure a pipeline run.  It specifies ``inputs``,
  ``test``, ``describe_input``, ``describe_dependencies``, ``verbose``, and
  ``submodule`` keyword arguments.

- Added ``riko.compile.parse_pipe_def``, ``build_pipeline``, and
  ``extract_dependencies`` to parse a pipe definition (``PipeDef``), build a runnable
  pipeline from it, and list its dependencies.

- Added ``riko.cast.CastType``, a ``StrEnum`` naming the types ``cast`` converts to.

Changes
~~~~~~~

- Major refactor: enabled pipeline compilation; went all-in on ``uv``; moved
  dependencies to ``pyproject.toml``.

- Migrated the test suite to pytest; deprecated Python 2.

Fixes
~~~~~

- Returned ``unique_everseen`` elements; improved RSS pub/upd and field/value parsing.

Dev
~~~

- Added ``--dry-run`` to ``manage publish`` and ``manage release`` to check that the
  package installs and imports without uploading it.

v0.67.0 (2026-07-13)
--------------------

Changes
~~~~~~~

- Bumped minimum supported version to Python 3.7; added black and a prettify command.

Fixes
~~~~~

- Properly added setup requirements; cleaned up docblocks.

v0.66.0 (2020-08-14)
--------------------

Changes
~~~~~~~

- Made ``skip_if`` searching case insensitive.

Fixes
~~~~~

- Removed an unused import.

v0.65.0 (2020-08-14)
--------------------

New
~~~

- Added a user-defined operator.

Fixes
~~~~~

- Fixed typos.

v0.64.3 (2020-08-13)
--------------------

Fixes
~~~~~

- Actually pass request params through to the fetcher.

v0.64.2 (2020-08-13)
--------------------

Fixes
~~~~~

- Properly resolve keyword arguments.

v0.64.1 (2020-08-13)
--------------------

Changes
~~~~~~~

- Loosen the ``pytz`` requirement.

Fixes
~~~~~

- Properly pass request params.

v0.64.0 (2020-08-11)
--------------------

Changes
~~~~~~~

- Use a ``LocalProxy`` to return the URL opener, return the content type with the
  response, remove the ``r`` attribute, and make ``ext`` a property.

Fixes
~~~~~

- Get ``fetch`` memoization working.

v0.63.0 (2020-08-11)
--------------------

Changes
~~~~~~~

- Allow skips to contain a callable.

Fixes
~~~~~

- Properly compare integers; use the correct pipe names.

v0.62.2 (2020-07-30)
--------------------

Changes
~~~~~~~

- Fixed lint errors.

v0.62.1 (2020-07-30)
--------------------

Fixes
~~~~~

- Update the language identifier.

Documentation
~~~~~~~~~~~~~

- Corrected the ``kazeeki`` pipe example.

v0.62.0 (2020-07-29)
--------------------

Fixes
~~~~~

- Added tests and generalize the cast fix so casting no longer crashes.

- Corrected the ``skip_if`` logic for the text key.

- Account for ``Deferred`` having no ``close`` method, and for ``MemoryReactor``
  (thus ``MemoryReactorClock``) now implementing ``IReactorCore``.

v0.61.4 (2020-07-29)
--------------------

Fixes
~~~~~

- Correctly set the license.

v0.61.3 (2020-07-29)
--------------------

Fixes
~~~~~

- Update requirements; correct lint errors.

v0.61.2 (2020-07-06)
--------------------

Changes
~~~~~~~

- Set the flake8 max line length equal to black; upgrade ``meza`` and twine.

Fixes
~~~~~

- Added a default user agent for ``urlopen`` HTTP requests.

Documentation
~~~~~~~~~~~~~

- Added an XML namespace warning.

v0.61.1 (2020-02-02)
--------------------

Changes
~~~~~~~

- Upgrade ``mezmorize``.

Fixes
~~~~~

- Get the twine upload working.

v0.61.0 (2020-02-01)
--------------------

Changes
~~~~~~~

- Removed Python 2 support and upgrade dependencies.

Fixes
~~~~~

- Catch ``StopIteration`` exceptions.

Documentation
~~~~~~~~~~~~~

- Fixed a broken link to ``reverse``.

v0.60.4 (2018-09-13)
--------------------

Fixes
~~~~~

- Corrected a syntax error.

v0.60.3 (2018-09-12)
--------------------

Fixes
~~~~~

- Use the correct URL params.

v0.60.2 (2018-08-18)
--------------------

Fixes
~~~~~

- Use a new exchange rate data source.

v0.60.1 (2018-08-18)
--------------------

Fixes
~~~~~

- Don't crash on JSON parse errors; fix Python 2 import errors.

v0.59.1 (2018-05-19)
--------------------

Fixes
~~~~~

- Fixed boolean type casting.

v0.59.0 (2018-05-18)
--------------------

New
~~~

- Added a ``name`` attribute to ``async_url_open``.

Fixes
~~~~~

- Upgrade conflicting requirements.

v0.58.0 (2018-05-18)
--------------------

Fixes
~~~~~

- Ignore currency pairs with no price; convert requirements to lists.

v0.57.0 (2017-08-31)
--------------------

Changes
~~~~~~~

- Upgrade ``mezmorize`` to move the memoize logic into it.

Fixes
~~~~~

- Upgrade ``mezmorize`` to fix Heroku detection; fix the manager's test command.

v0.56.3 (2017-08-18)
--------------------

Fixes
~~~~~

- Initialize the ``ext`` property.

v0.56.2 (2017-08-18)
--------------------

Fixes
~~~~~

- Upgrade ``mezmorize``.

v0.56.1 (2017-08-18)
--------------------

Fixes
~~~~~

- Parse URLs without file extensions.

v0.56.0 (2017-08-17)
--------------------

Changes
~~~~~~~

- Update ``mezmorize`` and rename a keyword argument; add a source option to the lint
  command.

v0.55.0 (2017-08-17)
--------------------

New
~~~

- Added cache metadata to ``memoize`` and ``fetch``.

Changes
~~~~~~~

- Simplify ``cache_type`` parsing.

v0.54.1 (2017-08-17)
--------------------

Fixes
~~~~~

- Upgrade ``mezmorize`` and correctly set keyword arguments.

v0.54.0 (2017-08-16)
--------------------

New
~~~

- Pass ``cache_options`` and ``preferred_memcache``.

v0.53.0 (2017-08-16)
--------------------

Changes
~~~~~~~

- Removed Python 3.4 support and upgrade PyPy versions; upgrade ``mezmorize``.

v0.52.3 (2017-08-12)
--------------------

Changes
~~~~~~~

- Upgraded ``chardet``.

v0.52.2 (2017-08-11)
--------------------

Fixes
~~~~~

- Fixed ``pgrep`` to work on Heroku instances.

v0.52.1 (2017-08-09)
--------------------

Fixes
~~~~~

- Fixed a lint error.

v0.52.0 (2017-08-09)
--------------------

New
~~~

- Added more cache types.

Fixes
~~~~~

- Fixed a bug when the new month isn't in 1..12; use ``Clock`` to manage ``FakeReactor``
  timing (closes #37).

Documentation
~~~~~~~~~~~~~

- Update the contribution documentation.

v0.51.0 (2017-05-01)
--------------------

New
~~~

- Added ``takewhile`` functionality to the ``filter`` pipe.

Changes
~~~~~~~

- Set a default memcache server.

v0.50.0 (2017-04-12)
--------------------

New
~~~

- Added the ``timeout`` pipe.

- Added options to specify the cache, namespace, and cache backend.

Changes
~~~~~~~

- Default to spread memcache; remove ``DotDict``'s ``feedparser`` dependency.

v0.49.2 (2017-04-12)
--------------------

Fixes
~~~~~

- Don't consume the stream in ``PipeCollections``; prevent a ``UnicodeEncodeError``; fix
  the URL fetcher.

- Persist memoized responses; fix exchange rate memoization and encoding.

v0.49.1 (2017-04-09)
--------------------

Fixes
~~~~~

- Fixed spacing.

v0.49.0 (2017-04-09)
--------------------

New
~~~

- Added RSS caching.

Fixes
~~~~~

- Fixed caching.

v0.48.0 (2017-04-06)
--------------------

Changes
~~~~~~~

- Populate pipe collections with ``conf``; add caching and rename the ``sleep`` config;
  add a URL fetcher and move the cast functions.

Fixes
~~~~~

- Account for empty dates.

v0.47.0 (2017-04-04)
--------------------

New
~~~

- Added currency symbol unicode values.

Fixes
~~~~~

- Catch ``TypeError`` exceptions.

v0.46.1 (2017-04-04)
--------------------

Fixes
~~~~~

- Correctly parse dates.

v0.46.0 (2017-04-04)
--------------------

Changes
~~~~~~~

- Use case-insensitive comparison.

v0.45.1 (2017-04-04)
--------------------

Fixes
~~~~~

- Fixed a syntax error; cast parts to strings before joining; use the correct import;
  don't convert input to text.

Documentation
~~~~~~~~~~~~~

- Update documentation.

v0.45.0 (2017-04-01)
--------------------

New
~~~

- Added the ``typecast`` pipe.

v0.44.0 (2017-04-01)
--------------------

Changes
~~~~~~~

- Moved ``currencies`` and ``locations`` from ``riko.lib`` to ``riko``
- Removed the rest of the ``lib`` directory, and parse timezones.

v0.43.1 (2017-03-24)
--------------------

Fixes
~~~~~

- Fixed Python 2 tests; remove a duplicate key.

v0.43.0 (2017-03-24)
--------------------

New
~~~

- Added the ``geolocate`` pipe.

Changes
~~~~~~~

- Return ``inf`` when dividing by zero; parsers now don't need to return ``skip``.

v0.42.0 (2017-03-23)
--------------------

New
~~~

- Allow items to be type-cast when sorting; add a ``get_skip`` dict ``re.search``
  option; add an option to always return multiple items.

Fixes
~~~~~

- Handle the changed Yahoo API format; catch ``IndexError`` when casting to a date;
  decode the raw stream response.

v0.41.0 (2017-03-18)
--------------------

New
~~~

- Allow ``get_skip`` to take a dict; only check the conversion rate when necessary; find
  text "at" a location.

Changes
~~~~~~~

- Move ``kazeeki`` data and refactor the pipe; cast null numbers to ``NaN``; compress
  the collection module to a single file; use the microdom parser to find RSS links.

Fixes
~~~~~

- Don't block stderr during nosetests; convert decoded values to strings; strip
  whitespace from tokens; don't try to convert args when skipping.

v0.40.1 (2017-03-16)
--------------------

Fixes
~~~~~

- Reduce function complexities; downgrade ``pygogo`` to match ``meza``'s; close
  ``meza`` files when done with CSV; fix xpath in the PyPy environment (no lxml).

v0.40.0 (2017-03-16)
--------------------

Changes
~~~~~~~

- Upgrade ``html5lib``; add a pyup.io config file.

v0.39.0 (2017-03-10)
--------------------

New
~~~

- Added new pipes; add a debugging option.

Changes
~~~~~~~

- Renamed ``stringtokenizer`` to ``tokenizer``; rename functions; move ``invert_dict``
  and move/rename ``entity2text``.

v0.38.0 (2017-03-10)
--------------------

New
~~~

- Added the ``eq`` operator to the ``filter`` pipe; add the ``fetchtext`` pipe.

Changes
~~~~~~~

- Added more logging.

Fixes
~~~~~

- Use ``cElementTree`` when available; initialize ``self.entry`` as an iterator.

v0.37.0 (2016-09-29)
--------------------

New
~~~

- Added a lowercase transformation to the ``join`` pipe.

v0.36.0 (2016-09-29)
--------------------

New
~~~

- Added the ``join`` pipe; add the ``sum`` pipe.

Fixes
~~~~~

- Correctly parse the XML path.

Documentation
~~~~~~~~~~~~~

- Added more links to the documentation.

v0.35.3 (2016-07-26)
--------------------

Fixes
~~~~~

- Install Python 2 requirements under Python 2 (fixes #3).

v0.35.2 (2016-07-25)
--------------------

Fixes
~~~~~

- Update ``meza`` to fix a ``pygogo`` version conflict; store downloaded packages in the
  wheel dir; fix prefix generation.

Documentation
~~~~~~~~~~~~~

- Update the contribution docs.

v0.35.1 (2016-07-22)
--------------------

Fixes
~~~~~

- Fixed makefile lint command. [Reuben Cummings]

- Update pygogo requirement (fixes #2) [Reuben Cummings]

v0.35.0 (2016-07-19)
--------------------

New
~~~

- Limit the number of unique items tracked. [Reuben Cummings]

- Added grouping ability to count pipe. [Reuben Cummings]

Fixes
~~~~~

- Fixed processor metadata. [Reuben Cummings]

v0.34.0 (2016-07-19)
--------------------

New
~~~

- Added list element searching to microdom. [Reuben Cummings]

- Added more operations to filter pipes. [Reuben Cummings]

Changes
~~~~~~~

- Merge async_pmap and async_imap. [Reuben Cummings]

- Change deferToProcess name and arguments. [Reuben Cummings]

- Renamed modules/functions, and update docs. [Reuben Cummings]

Fixes
~~~~~

- Force getElementsByTagName to return child. [Reuben Cummings]

- Only use FakeReactor when actually needed. [Reuben Cummings]

- Fixed async html parsing. [Reuben Cummings]

- Prevent IndexError. [Reuben Cummings]

- Fixed async opening of http files. [Reuben Cummings]

- Be lenient with html parsing. [Reuben Cummings]

- Fixed empty xpath and start value bugs. [Reuben Cummings]

v0.33.0 (2016-07-01)
--------------------

Changes
~~~~~~~

- Major refactor for py3 support: [Reuben Cummings]

  - Fixed py3 and open file errors
  - port missing twisted modules
  - refactor RSS parsing
  - and streaming json support
  - Renamed request function
  - Made benchmarks.py a script and add to tests

Fixes
~~~~~

- Fixed pypy test errors. [Reuben Cummings]

v0.32.0 (2016-06-16)
--------------------

Changes
~~~~~~~

- Refactored to remove Twisted dependency. [Reuben Cummings]

v0.31.0 (2016-06-16)
--------------------

New
~~~

- Added parallel testing. [Reuben Cummings]

v0.30.2 (2016-06-16)
--------------------

Fixes
~~~~~

- Added missing optional dependency. [Reuben Cummings]

v0.30.1 (2016-06-16)
--------------------

Fixes
~~~~~

- Fixed failed test runner. [Reuben Cummings]

- Fixed lxml dependency errors. [Reuben Cummings]

v0.30.0 (2016-06-15)
--------------------

New
~~~

- Try loading workflow from curdir first. [Reuben Cummings]

Fixes
~~~~~

- Fixed remaining pypy errors. [Reuben Cummings]

- Fixed “newdict instance” error for pypy. [Reuben Cummings]

- Added detagging to `fetchpage` async parser. [Reuben Cummings]

v0.28.0 (2016-03-25)
--------------------

New
~~~

- Added option to specify value if no regex match found. [Reuben Cummings]

Changes
~~~~~~~

- Made default exchange rate field ‘content’ [Reuben Cummings]

- Split now returns tier of feeds. [Reuben Cummings]

Fixes
~~~~~

- Fixed test mode for input pipe. [Reuben Cummings]

- Fixed terminal parsing. [Reuben Cummings]

- Fixed input pipe if no inputs given. [Reuben Cummings]

- Fixed sleep config. [Reuben Cummings]

- Fixed json bool parsing. [Reuben Cummings]
