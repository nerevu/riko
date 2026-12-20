riko FAQ
========

This FAQ answers some commonly asked questions. For a progressive tutorial,
view the `README`_ and `Cookbook`_.

Index
-----

- `What is riko's data model`_
- `Which Python versions are supported`_
- `Which imports are public`_
- `What modules are available`_
- `How do I discover installed modules`_
- `What do processor, operator, and splitter mean`_
- `How does a processor map over items`_
- `What file types are supported`_
- `How does fetchdata locate records`_
- `What protocols are supported`_
- `Which optional dependencies are available`_
- `How do synchronous and asynchronous pipelines differ`_
- `How do I run a pipeline in parallel`_
- `Is riko distributed`_
- `Which environment variables tune riko`_
- `Why does a pipeline see no items the second time`_
- `Which operations materialize or retain input`_
- `How do I send one stream to multiple consumers`_
- `Can I store a workflow as JSON`_
- `How do I see a workflow's inputs and dependencies without running it`_
- `Can I create custom modules`_
- `How should I handle errors and resource cleanup`_
- `How do I change how much riko logs`_
- `Where should I report problems or contribute`_

What is riko's data model?
--------------------------

An ``item`` is a dictionary-like record. A ``stream`` is an iterator of
``item``. A ``module`` is a named unit, such as ``fetch`` or ``filter``, that creates,
transforms, combines, or consumes a ``stream``. A ``node`` is a ``module`` with its
configuration, and a ``pipeline`` is a chain of ``nodes``.

.. code-block:: python

    >>> from riko import Pipeline
    >>>
    >>> items = [{'title': 'alpha'}, {'title': 'beta'}]
    >>> pipeline = Pipeline.from_module(
    ...     'hash', options={'field': 'title', 'assign': 'title_hash'}
    ... )
    >>> pipeline.first(items)
    {'title': 'alpha', 'title_hash': 786896514}
    >>> len(list(pipeline(items)))
    2

``riko`` is designed around ordinary Python iteration. It is not a dataframe
engine, distributed runner, durable scheduler, or reactive event system.

Which Python versions are supported?
------------------------------------

``riko`` requires Python 3.12 or newer and is tested on CPython 3.12, 3.13, and
3.14.

The published PyPI release may lag the ``features`` branch. Check
``riko.__version__`` and ``riko.__file__`` when an installed package does not
match repository examples:

.. code-block:: bash

    python -c "import riko; print(riko.__version__, riko.__file__)"

See the `installation guide`_ for release and branch installation commands.

Which imports are public?
-------------------------

``riko`` organizes its public interface into three import tiers:

- **Stable**: the top-level ``riko`` package holds the SemVer-guaranteed API:

  - the ``Pipeline`` and ``Workflow`` classes and ``Context``
  - ``compile_workflow`` and ``export``
  - module discovery: ``list_modules``, ``list_module_metadata``, ``describe_module``,
    ``get_module_metadata``, and ``list_formats``
  - the typed discovery surface (``Modules``/``Sources``/``Transforms``/``Sinks``/
    ``Formats`` bucket enums)
  - the async backend: ``backend``, ``is_async``, ``is_sync``, and ``run``
  - ``get_path``
  - the pipeline exceptions

- **Extension**: ``riko.ext`` holds the symbols for authoring custom ``modules``:

  - the ``processor``/``operator``/``splitter`` decorators
  - the module-metadata types
  - the registration functions for modules, workflow stores, and write targets
  - the ``Dispatcher`` protocol that finds a module's or stored workflow's pipe by name

- **Private**: all import paths outside ``riko``, ``riko.bado``, and ``riko.ext``,
  including individual ``riko.modules.*`` implementations and other implementation
  modules.

Application code should import from ``riko``.

.. code-block:: python

    >>> from riko import (
    ...     Context,
    ...     Formats,
    ...     Modules,
    ...     Pipeline,
    ...     Sinks,
    ...     Sources,
    ...     Transforms,
    ...     Workflow,
    ...     describe_module,
    ...     export,
    ...     get_path,
    ...     list_formats,
    ...     list_modules,
    ... )

Extension authors should import decorators and protocols from ``riko.ext``:

.. code-block:: python

    >>> from riko.ext import operator, processor, splitter

Underscore-prefixed modules are private. Individual built-in implementations
under ``riko.modules`` remain useful for direct functional composition, but they
are not the stable application import layer.

.. _what-pipes-are-available:

What modules are available?
---------------------------

Overview
^^^^^^^^

``riko`` ships 52 built-in ``modules``, outlined below [#]_. Runtime discovery is
the authoritative source for a ``module``'s type, subtype, sync/async
availability, and loopability.

+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| Module               | Module type | Primary subtype  | Description                                                                                  |
+======================+=============+==================+==============================================================================================+
| `aggregate`_         | operator    | composer         | performs an arbitrary (user-defined) function on a stream                                    |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `count`_             | operator    | aggregator       | counts the number of items in a stream                                                       |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `csv`_               | processor   | source           | parses a CSV file to yield items                                                             |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `currencyformat`_    | processor   | transformer      | formats a number to a given currency string                                                  |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `datebuilder`_       | processor   | transformer      | converts a text string into a date dict                                                      |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `dateformat`_        | processor   | transformer      | formats a date                                                                               |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `exchangerate`_      | processor   | transformer      | retrieves the current exchange rate for a given currency pair                                |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `feedautodiscovery`_ | processor   | source           | discovers RSS/Atom feed links on a page                                                      |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `fetch`_             | processor   | source           | fetches and parses an RSS feed to return its entries                                         |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `fetchdata`_         | processor   | source           | fetches and parses an XML or JSON file to return its records                                 |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `fetchpage`_         | processor   | source           | fetches the content of a given web site as a string                                          |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `fetchsitefeed`_     | processor   | source           | fetches and parses the first RSS/Atom feed found on a site                                   |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `fetchtable`_        | processor   | source           | fetches and parses tabular data (CSV, XLS, JSON, etc.) to yield items                        |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `fetchtext`_         | processor   | source           | fetches and parses a text file                                                               |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `filter`_            | operator    | composer         | extracts items matching the given rules                                                      |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `forever`_           | processor   | source           | yields an endless stream of empty items (mocks an input source)                              |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `geolocate`_         | processor   | transformer      | obtains the geo location of an IP or street address                                          |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `hash`_              | processor   | transformer      | hashes the field of an item                                                                  |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `input`_             | processor   | source           | prompts for text and parses it into a variety of different types, e.g., int, bool, date, etc |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `itembuilder`_       | processor   | source           | builds an item                                                                               |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `join`_              | operator    | composer         | perform a SQL like join on two streams                                                       |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `loop`_              | operator    | composer         | runs an embedded module once per stream item                                                 |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `receive`_           | operator    | composer         | receives stream items from a named channel (pub/sub)                                         |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `refind`_            | processor   | transformer      | finds text located before, after, or between substrings using regular expressions            |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `regex`_             | processor   | transformer      | replaces text in fields of an item using regexes                                             |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `rename`_            | processor   | transformer      | renames or copies fields in an item                                                          |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `reverse`_           | operator    | composer         | reverses the order of items in a stream                                                      |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `rssitembuilder`_    | processor   | source           | builds an rss item                                                                           |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `send`_              | operator    | composer         | pushes a copy of each stream item to named channels (pub/sub)                                |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `simplemath`_        | processor   | transformer      | performs basic arithmetic, such as addition and subtraction                                  |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `slugify`_           | processor   | transformer      | slugifies text                                                                               |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `sort`_              | operator    | composer         | sorts a stream according to specified fields                                                 |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `split`_             | splitter    | splitter         | splits a stream into identical copies                                                        |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `strconcat`_         | processor   | transformer      | concatenates strings                                                                         |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `strfind`_           | processor   | transformer      | finds text located before, after, or between substrings                                      |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `strreplace`_        | processor   | transformer      | replaces the text of a field of an item                                                      |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `strtransform`_      | processor   | transformer      | performs string transformations on the field of an item                                      |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `subelement`_        | processor   | transformer      | extracts sub-elements of an item                                                             |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `substr`_            | processor   | transformer      | returns a substring of a field of an item                                                    |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `sum`_               | operator    | aggregator       | sums a field of items in a stream                                                            |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `tail`_              | operator    | composer         | truncates a stream to the last N items                                                       |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `timeout`_           | operator    | composer         | returns items from a stream until a certain amount of time has passed                        |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `tokenizer`_         | processor   | transformer      | splits a string by a delimiter                                                               |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `truncate`_          | operator    | composer         | returns a specified number of items from a stream                                            |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `typecast`_          | processor   | transformer      | casts a field into a specific type                                                           |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `udf`_               | processor   | transformer      | performs an arbitrary (user-defined) function on an item                                     |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `union`_             | operator    | composer         | merges multiple streams together                                                             |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `uniq`_              | operator    | composer         | filters out non-unique items according to a specified field                                  |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `urlbuilder`_        | processor   | source           | builds a URL                                                                                 |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `urlparse`_          | processor   | transformer      | parses a URL into its six components                                                         |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `write`_             | operator    | composer         | writes the stream to a file; passes items through unchanged (in-pipeline sink)               |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+
| `xpathfetchpage`_    | processor   | source           | fetches the content of a given website as DOM nodes or a string                              |
+----------------------+-------------+------------------+----------------------------------------------------------------------------------------------+

Args
^^^^

``riko`` ``modules`` come in three module types: ``processor``, ``operator``, and
``splitter`` [#]_. An ``operator`` operates on a ``stream``. Examples include
``count``, ``filter``, and ``reverse``.

.. code-block:: python

    >>> from riko import Pipeline
    >>>
    >>> items = [{'title': 'riko pt. 1'}, {'title': 'riko pt. 2'}]
    >>> Pipeline.from_module('count').first(items)
    {'count': 2}

A ``processor`` processes individual ``items``. Examples include ``fetchsitefeed``,
``itembuilder``, ``regex``, and ``slugify``. Call options such as ``field`` are passed
as the ``options`` mapping.

.. code-block:: python

    >>> from riko import Pipeline
    >>>
    >>> items = [{'title': 'riko pt. 1'}]
    >>> pipeline = Pipeline.from_module('slugify', options={'field': 'title'})
    >>> pipeline.first(items)
    {'title': 'riko pt. 1', 'slugify': 'riko-pt-1'}

A ``splitter`` returns multiple ``streams`` from one ``stream``. The built-in example is
``split``.

Keyword arguments
^^^^^^^^^^^^^^^^^

A module's ``pipe`` accepts the following keyword arguments. ``field``, ``assign``,
``emit``, and ``count`` are its *call options*: in a ``Pipeline`` they go in the
``options`` mapping beside ``conf``.

=======  ====  ================================================  =======
keyword  type  description                                       default
=======  ====  ================================================  =======
conf     dict  The module configuration                          varies
field    str   The field whose value the module reads            None
assign   str   Field the result is assigned to                   varies
emit     bool  Yield the result as is (don't assign it)          varies
count    str   How many results to keep                          all
inputs   dict  Values to be used in place of prompting the user  None
=======  ====  ================================================  =======

A module author fixes its *decoration options* once, when decorating the module.
A decoration option may also give a call option's default (``rename`` emits by
default), and a call option passed for the same key overrides it.

=========  ====  ==================================================  =======
option     type  description                                         default
=========  ====  ==================================================  =======
extract    str   The ``conf`` key whose value the module reads       None
listize    bool  Ensure that an ``extract`` value is list-like       False
objectify  bool  Convert ``conf`` to an Objectify instance           varies
ptype      str   Used to convert ``conf`` items to a specific type.  "pass"
ftype      str   Converts the input ``item`` to a specific type      "pass"
skip_if    func  Determines if processing should be skipped          None
=========  ====  ==================================================  =======

Notes

.. [#] See `Design Principles`_ for explanation on module types and sub-types
.. [#] See `Alternate pipeline creation`_ for module composition examples

How do I discover installed modules?
------------------------------------

Use ``list_modules()`` for names, or ``list_module_metadata()`` (same filters) for
metadata. The catalog is derived from the modules installed in ``riko.modules``.

.. code-block:: python

    >>> from riko import list_formats, list_module_metadata, list_modules, Modules
    >>>
    >>> list_modules()[0]
    'aggregate'
    >>> len(list_modules())
    52

    # filter by decorator type (`operator`, `processor`, `splitter`)
    >>> list_modules(type='operator')[0]
    'aggregate'
    >>> len(list_modules(type='operator'))
    16

    # filter by ``loopable``
    >>> list_modules(loopable=True)[0]
    'csv'
    >>> len(list_modules(loopable=True))
    34

    # filter by ``subtype``
    >>> list_modules(subtype='aggregator')[0]
    'count'
    >>> len(list_modules(subtype='aggregator'))
    2

    # filter by modules whose default behavior
    >>> list_modules(subtype='composer', primary=True)[0]
    'aggregate'
    >>> len(list_modules(subtype='composer', primary=True))
    14

    # filter by ``category``
    >>> list_modules(category='source')[0]
    'csv'
    >>> len(list_modules(category='source'))
    14

    # Full module metadata
    >>> metadata = list_module_metadata()[0]
    >>> metadata.name, metadata.type, metadata.subtype
    ('aggregate', 'operator', 'composer')

    # Available export formats ('ofx'/'qif' only available once installing the
    # ``finance`` extra.)
    >>> list_formats()[0]
    'csv'
    >>> len(list_formats()) >= 4
    True

``describe_module`` returns a ``ModuleDefinition`` (or ``None`` for an unknown name).
Both accept a plain ``str`` or a ``StrEnum`` member.

.. code-block:: python

    >>> from riko import Sinks, Sources, describe_module
    >>>
    >>> write = describe_module(Sinks.WRITE)
    >>> write.name, write.description
    ('write', 'Writes a stream to a file and passes its items through unchanged.')
    >>> fetch = describe_module(Sources.FETCH)
    >>> describe_module('does-not-exist')

Notes:

- ``type`` accepts ``processor``, ``operator``, or ``splitter``.
- ``subtype`` accepts ``source``, ``transformer``, ``composer``, ``aggregator``, and
  ``splitter``
- ``type`` and ``subtype`` are mutually exclusive: a subtype implies its type.
- Module authors do not declare these metadata attributes. They are derived from the
  decorator type, options, and return annotation (or from the function body when its
  source is available).
- When a pipe is not a generator, has no return annotation, and its source cannot be
  read (e.g., one defined with ``exec`` or in a REPL), a processor warns and an operator
  raises ``TypeError``. Annotate its return (e.g., ``-> Stream``) to make its kind
  independent of where it is defined.
- The catalog overlays registry entries: modules added via ``riko.ext.register_module``
  or a ``[project.entry-points."riko.modules"]`` entry point appear alongside the
  packaged built-ins (see `Can I create custom modules`_).
- ``category`` (``source``/``transform``/``sink``) is a data-flow axis, independent of
  the runtime ``type``/``subtype``.

Typed module discovery
^^^^^^^^^^^^^^^^^^^^^^^

For editor autocompletion and static checks, ``riko`` ships a generated, typed discovery
surface. ``Modules`` is a flat namespace aliasing **every** built-in ``module`` (each
member *is* the corresponding bucket member, so ``Modules.FILTER is Transforms.FILTER``),
while ``Sources``/``Transforms``/``Sinks``/``Formats`` are ``StrEnum`` subclasses that
group by data-flow role. Every bucket member is interchangeable with a module name.

.. code-block:: python

    >>> from riko import Modules, Sources, Transforms, Sinks, Formats
    >>>
    >>> Sources.FETCH.value
    'fetch'
    >>> Sources.FETCH == 'fetch'
    True
    >>> Modules.FETCH is Sources.FETCH
    True
    >>> Modules.FILTER is Transforms.FILTER
    True
    >>> Modules.WRITE is Sinks.WRITE
    True

Notes:

- ``Sinks`` classifies *sink modules*. The one built-in is ``write``. It serializes the
  stream to a file and passes items through the remaining pipeline.

- ``write`` takes a ``fmt`` option which can be a string or ``Formats`` enum and
  defaults to the ``dest`` extension. See `exporting a stream`_ for examples.

- A module's provider (``ModuleMetadata.provider``) is the first dotted segment of its
  name (``"riko"`` for the built-ins). Each plugin provider gets its own discovery
  class, e.g., ``Example.LOOKUP`` for ``example.lookup``. ``Modules`` keeps the prefix,
  e.g., ``Modules.EXAMPLE_LOOKUP``.

What do processor, operator, and splitter mean?
-----------------------------------------------

A ``processor`` works on individual ``items``. A ``processor`` whose input type
is ``"none"`` is a ``source``; other ``processors`` are ``transformers``. Loopable
``processors`` can be mapped over a ``source`` and are the ``modules`` eligible for
local sync pools or bounded async concurrency.

An ``operator`` works on a whole ``stream``. A ``composer`` returns a
``stream``, while an ``aggregator`` reduces a ``stream`` to a non-stream result
that the wrapper emits as one or more ``items``. Some ``operators`` support both
behaviors depending on options, so use ``subtype`` metadata when classification matters.

A ``splitter`` returns multiple ``streams``. The built-in ``split`` module reads its
``source`` once and streams each ``item`` to every branch.

How does a processor map over items?
------------------------------------

A ``processor``'s first argument is normally one ``item``, but it may also be a
``stream`` of items. ``riko`` normalizes at the stream boundary the same way ``listize``
does. It maps over each element of a ``list``, ``tuple``, ``range``, generator, or
iterator. A mapping, primitive, string, or ``None`` is a single ``item``.

Only the outermost argument is interpreted as one-or-many. A list-valued *field* inside
a record stays a single value. A ``Pipeline`` seed follows the same rule: one ``item``,
a list, or an iterator all seed the same ``stream``.

.. code-block:: python

    >>> from riko import Pipeline
    >>>
    >>> items = [{"x": 0}, {"x": 1}]
    >>> options = {"field": "x"}
    >>> pipeline = Pipeline.from_module('hash', options=options)
    >>> pipeline.first(iter(items))
    {'x': 0, 'hash': 1711317344}
    >>> pipeline.first(items)
    {'x': 0, 'hash': 1711317344}
    >>> pipeline.first(items[0])
    {'x': 0, 'hash': 1711317344}

``udf`` is not reachable this way, because a ``Pipeline``'s ``options`` must be
JSON-native. A callable is not. ``map`` chains a callable as its own node instead. The
callable receives each ``item`` as is, and sets its output as the next ``item``.

.. code-block:: python

    >>> from riko import Pipeline
    >>>
    >>> items = [{"x": 0}, {"x": 1}]
    >>> list(Pipeline().map(lambda item: {"y": item["x"] + 3})(items))
    [{'y': 3}, {'y': 4}]

What file types are supported?
------------------------------

File types that ``riko`` supports are outlined below. Reader capabilities can
depend on the installed ``meza`` version and the underlying format, so test
representative files before relying on a format in production.

===================  =======================  ===========================================
File type            Recognized extension(s)  Supported modules
===================  =======================  ===========================================
HTML                 html                     feedautodiscovery, fetchpage, fetchsitefeed
XML                  xml                      fetch, fetchdata
JSON                 json, geojson            fetchdata, fetchtable
Comma/tab separated  csv, tsv                 csv, fetchtable
Excel                xls, xlsx                fetchtable
MS Access            mdb                      fetchtable
dBASE                dbf                      fetchtable
YAML                 yml, yaml                fetchtable
SQLite               sqlite                   fetchtable
Fixed width          fixed                    fetchtable
===================  =======================  ===========================================

How does ``fetchdata`` locate records?
--------------------------------------

The ``fetchdata`` module's ``path`` is a dotted path into the fetched document's
records, e.g. ``value.items``. The whole document is returned when ``path`` is empty.
Keys match case-insensitively. With ``ijson`` (the ``perf`` extra), a JSON document is
streamed when it is ``RIKO_STREAMING_THRESHOLD_MIB`` MiB or more, or is an HTTP response
in a sync run. Otherwise it is parsed in memory, faster with ``jiter`` (also in
``perf``). The two agree except on keys that differ only in case: streamed parsing
selects the first and in-memory the last.

What protocols are supported?
-----------------------------

Protocols that ``riko`` supports are outlined below. Remote access is
network-dependent and can fail because of timeouts, authentication, redirects,
rate limits, TLS configuration, or server behavior.

========  =========================================
Protocol  example
========  =========================================
http      http://google.com
https     https://github.com
file      file:///path/to/feed.xml
========  =========================================

Use ``riko.get_path()`` only for package data and repository examples. It is not
a general application data directory.

Which optional dependencies are available?
------------------------------------------

===========  ===================================  ======================================
Extra        Packages                             Capability
===========  ===================================  ======================================
``async``    AnyIO, httpx                         Asynchronous execution and HTTP paths
``perf``     fastfeedparser, ijson, jiter, lxml   Faster; streaming XML, JSON, and feed
                                                  parsing
``finance``  csv2ofx                              OFX and QIF export formats
===========  ===================================  ======================================

From a checkout, install an ``extra`` with a quoted, editable command such as
``python -m pip install -e ".[async]"``. Use ``list_formats()`` to discover the export
formats available in the active environment.

How do synchronous and asynchronous pipelines differ?
-----------------------------------------------------

They are the same definition run two ways. A ``Pipeline`` implements ordinary
iteration (``for item in pipeline``, ``list(pipeline)``) and, with the ``async`` extra, async
iteration (``async for item in pipeline``). Each iteration starts a fresh run in
the style you asked for; nothing about the definition is sync- or async-specific.

Fully consumed sync and async pipelines are tested for equivalent data output.
Scheduling can differ under partial consumption: a loopable ``module``
mapped over its ``source`` may begin work for ``items`` that a downstream consumer
never yields. Keep side effects out of such ``modules`` when consuming partially, or
bound the work per ``item``.

Fetching several configured sources at once is a fan-in graph rather than a separate
class, and it runs under either style. See `Fetch several sources`_ in the cookbook.

The ways to consume one ``Pipeline``:

+---------------------------------------+----------------------------------------+------------------------------------------------+
| API                                   | How it runs                            | Important behavior                             |
+=======================================+========================================+================================================+
| ``for item in pipeline(items)``       | inline iterator pipeline               | fresh run per call; lazy except the            |
|                                       |                                        | operations that retain input (see `Which       |
|                                       |                                        | operations materialize or retain input`_)      |
+---------------------------------------+----------------------------------------+------------------------------------------------+
| ``async for item in pipeline(items)`` | async iteration                        | fresh run per call                             |
|                                       |                                        |                                                |
+---------------------------------------+----------------------------------------+------------------------------------------------+
| ``with pipeline.open(items)``         | context manager; ``async with`` for    | closes the run when the block exits,           |
|                                       | async                                  | including on ``break``                         |
+---------------------------------------+----------------------------------------+------------------------------------------------+
| ``pipeline.with_execution(…)``        | thread/process executor                | ``concurrency`` limit; ordered by default      |
+---------------------------------------+----------------------------------------+------------------------------------------------+
| ``pipeline.split(n)``                 | streaming fan-out                      | one ``pipeline`` per branch                    |
+---------------------------------------+----------------------------------------+------------------------------------------------+
| ``pipeline.publish(…)``               | local subscriptions (pending)          | the main stream continues while a copy flows   |
|                                       |                                        | to each subscription                           |
+---------------------------------------+----------------------------------------+------------------------------------------------+

.. note::

    Pending. The row marked pending describes calls that exist but raise
    ``NotImplementedError`` until local subscriptions and publishing land.

How do I run a pipeline in parallel?
------------------------------------

By default, a pipeline processes one ``item`` at a time. To process several at once,
pass ``concurrency`` to ``with_execution``. It limits how many ``items`` are in flight
across the whole run. Every ``processor`` step shares that limit. ``operators`` such as
``sort`` and ``count`` work on the whole stream, so they aren't affected.

``with_execution`` takes three settings:

- ``concurrency``: how many ``items`` can be in flight at once (default: one).
  ``"auto"`` picks a size for you, and ``math.inf`` sets no limit.
- ``executor``: where each ``item``'s work runs. ``"inline"`` runs it in the calling
  thread without workers, ``"thread"`` uses a thread pool, and ``"process"`` uses
  worker processes. The default, ``"auto"``, picks for you.
- ``ordered``: whether results keep their source order (default: True). Pass
  ``False`` to get results as they finish.

When you iterate with ``for``, the default executor uses a thread pool once
``concurrency`` > 1. A ``concurrency`` setting of ``"auto"`` or ``math.inf`` sizes the
pool based on the machine's number of cores. The pool reads ahead of the ``source`` only
as far as it has free workers.

When you iterate with ``async for``, async work runs on the event loop and synchronous
work runs on worker threads (or on the event loop with ``"inline"``). A ``concurrency``
setting of ``"auto"`` uses ``RIKO_CONCURRENCY_LIMIT``, and ``math.inf`` lifts the cap.
With no cap, an ordered run reads its whole ``source`` before yielding its first result.
Avoid ``math.inf`` for a large or endless ``source``.

An async run also reads the inputs of a fan-in such as ``union`` concurrently, up to the
same ``concurrency``. The ``"process"`` executor works only with ``for``: ``async for``
raises ``InvalidPipelineError``.

.. code-block:: python

    >>> from riko import Pipeline
    >>>
    >>> items = [{'title': f'riko pt. {n}'} for n in (2, 1, 3)]
    >>> pipeline = (
    ...     Pipeline.from_module('slugify', options={'field': 'title'})
    ...     .with_execution(executor='thread', concurrency=4, ordered=False)
    ... )
    >>> sorted(item['slugify'] for item in pipeline(items))
    ['riko-pt-1', 'riko-pt-2', 'riko-pt-3']

Parallel execution is not automatically faster. Pool startup, serialization,
network behavior, ordering, and workload size can outweigh concurrency gains.
Measure the actual pipeline.

Is riko distributed?
--------------------

No. ``riko`` runs in one Python process, with optional local threads, local
worker processes, or async tasks. It does not provide cluster runners,
checkpoints, durable retries, event-time windows, a scheduler, or a workflow UI.

Use an orchestrator around ``riko`` when you need durable task execution, and
use a distributed data engine when one machine is insufficient.

Which environment variables tune riko?
--------------------------------------

``RIKO_*`` environment variables override riko's runtime defaults. A malformed value
logs a warning and keeps the default. Defaults are shown in parentheses. A bound accepts
``inf`` for no limit (``0`` is never an alias for it). The cache sizes take values >= 1
or ``inf``.

- ``RIKO_CONCURRENCY_LIMIT``: the default number of concurrent calls in async mapping
  and async runs (``16``; ``inf`` for no limit). Pass ``limit=inf`` to
  ``riko.async_map`` or ``riko.async_map_stream`` to lift the cap for one call, or
  ``concurrency=math.inf`` to ``with_execution`` to lift it for one pipeline.

  With ``inf`` and ``concurrency="auto"``, or with ``concurrency=math.inf``, a run
  raises before reading if a module calls a stored workflow once per item (e.g., a
  ``loop`` embed). This is because each call can hold threads, and with no limit on
  calls at once, nothing bounds the total.
- ``RIKO_NODE_THREADS``: threads for work that cannot run natively: i.e., a sync-only
  module that reads its whole input in one call in an async run, and the sync inputs of
  an async-only module in a sync run (``40``).
- ``RIKO_ITEM_THREAD_LIMIT``: the most worker threads a sync module or ``.map`` callable
  may use at once while it runs per item in an async run (``40``; ``inf`` for no limit).
  Every run on an event loop shares this limit.
- ``RIKO_STREAMING_THRESHOLD_MIB``: the response size, in MiB, above which fetched
  content is streamed instead of buffered (``8``).
- ``RIKO_ENCODING``: the default text encoding (``utf-8``).
- ``RIKO_FETCH_TIMEOUT``: seconds to wait for a URL fetch; ``inf`` for no limit
  (``30``).
- ``RIKO_DISCOVERY_TIMEOUT``: seconds to wait for a feed discovery fetch (``10``).
- ``RIKO_SHUTDOWN_TIMEOUT``: seconds a run's cleanup, and its stopped worker processes,
  get before being killed (``30``).
- ``RIKO_BRANCH_BUFFER``: the most items one ``split`` branch may fall behind its
  siblings before the run fails (1024; ``inf`` for no limit). To replace a pipeline
  run's cap, call ``with_execution(overrides={"branch_buffer": …})``.
- ``RIKO_YIELD_INTERVAL``: in an async run, how many seconds some modules may run before
  pausing so other tasks, such as a timeout, can run (``0.001``; ``0`` pauses before
  every rule or item). It applies to modules that apply their rules one after another
  (e.g., ``rename``, ``regex``, ``sort``), and to ``timeout`` while it reads a sync
  source.
- ``RIKO_EXCHANGE_API``: the ``exchangerate`` module's rates API URL.
- ``RIKO_PICKLED_CALL_CACHE_SIZE``: how many prepared calls are cached for worker
  processes (``32``).
- ``RIKO_PARSED_DATE_CACHE_SIZE``: how many parsed date strings are cached (``1024``).
- ``RIKO_STRICT_CHECK_CACHE_SIZE``: how many protocol checks are remembered per object
  type, such as whether a stream can be closed (``512``).
- ``RIKO_RETURN_KINDS_CACHE_SIZE``: how many pipe functions' inferred return kinds
  (a stream or a single value) are remembered (``256``).
- ``RIKO_BENCHMARK_DELAY`` and ``RIKO_BENCHMARK_WORKER_CNT``: the ``benchmark`` script's
  per-item delay (``0.1``) and worker count (``0``, one per item).

Why does a pipeline see no items the second time?
-------------------------------------------------

Because its seed was already consumed. A ``Pipeline`` stores no ``items``. Each call
(``pipeline(items)`` or ``items | pipeline``) starts a fresh run. A run reads its seed
to the end. An iterator or generator seed is empty when handed to the next run, so
that run sees no items. Pass it a fresh seed (or a ``list``, which can be iterated
multiple times).

.. code-block:: python

    >>> from riko import Pipeline
    >>>
    >>> pipeline = Pipeline.from_module('count')
    >>> stream = iter([{'content': 'a'}])
    >>> list(pipeline(stream))
    [{'count': 1}]
    >>> list(pipeline(stream))
    [{'count': 0}]
    >>> items = [{'content': 'a'}]
    >>> list(pipeline(items))
    [{'count': 1}]
    >>> list(pipeline(items))
    [{'count': 1}]

A ``pipeline`` that starts from a ``source`` ``module`` such as ``fetch`` or
``itembuilder`` needs no seed, and each run recreates the source. The stream a run
returns is single-use. Like any Python iterator, once it is consumed, iterating it
again yields nothing. Exhausting a run, or leaving its ``with pipeline.open(…)``
block, closes it.

.. code-block:: python

    >>> from riko import Pipeline
    >>>
    >>> pipeline = Pipeline.from_module('count')
    >>> items = [{'content': 'a'}]
    >>> stream = pipeline(items)
    >>> list(stream)
    [{'count': 1}]
    >>> list(stream)
    []

Which operations materialize or retain input?
---------------------------------------------

Don't assume every ``module`` is fully streaming. Some read the whole ``stream`` in
memory, so they cannot be used on an unbounded source. The table below records what each
retains.

===========  ================  =======================================================
module       retains           why
===========  ================  =======================================================
``write``    whole ``stream``  Serializing needs every ``item``, so the source is
                               materialized before the write; the items it passes
                               through are replayed from that list.
``split``    branch lag        Buffers the ``items`` a branch has not read yet while a
                               sibling reads ahead. ``RIKO_BRANCH_BUFFER`` caps it.
``sort``     whole ``stream``  ``sorted()`` cannot rank a partial ``stream``.
``reverse``  whole ``stream``  The last ``item`` must be known before the first is
                               emitted.
``count``    whole ``stream``  Counts the materialized ``stream``, and groups every
                               ``item`` when ``count_key`` is set.
``sum``      group only        Streams in O(1) memory without ``group_key``; retains
                               every ``item`` when grouping.
``join``     the ``other``     The right-hand side is replayed against each left
                               ``item``, so it must be finite. The left side streams and
                               may be unbounded.
``tail``     last N            Bounded by ``conf['count']``.
``uniq``     last N values     Bounded by ``conf['limit']``.
===========  ================  =======================================================

``export()`` and serialized exports materialize by the same reasoning as ``write``.
Conversely, iterating a ``Pipeline`` yields ``items`` as they are produced, under both
``for`` and ``async for``.

Execution-wide settings (``with_execution``) keep in-flight work bounded by
``concurrency``, or to one item at a time when ``concurrency`` is unset (see `How do I
run a pipeline in parallel`_).

See the `Cookbook`_'s performance and memory section for practical guidance.

How do I send one stream to multiple consumers?
-----------------------------------------------

``split(n)`` fans a ``pipeline`` out into ``n`` independently consumable branches. Each
branch yields every ``item``. Unless you pass ``isolate=False``, every reader except the
first gets a deep copy of the ``item``:

.. code-block:: python

    >>> from riko import get_path, Pipeline, Sources
    >>>
    >>> url = get_path("feed.xml")
    >>> left, right = Pipeline.from_module(Sources.FETCH, conf={"url": url}).split(2)
    >>> len(list(left)), len(list(right))
    (7, 7)

Running the branches separately runs the ``pipeline`` once per branch. Inside one run,
``split`` reads its ``source`` once.

A second form is planned. ``subscribe``/``publish`` route a copy of each ``item`` to a
locally declared subscription while the main ``stream`` continues.

.. note::

    Pending. ``Pipeline.subscribe`` and ``Pipeline.publish`` exist but raise
    ``NotImplementedError`` until local subscriptions and publishing land.

.. code-block:: python

    from riko import Pipeline

    items = [{"title": "quiet"}, {"title": "loud"}]

    # local subscription: the main stream continues while a copy flows to it
    alerts = Pipeline.subscribe("alerts")
    pipeline = Pipeline().publish(alerts, isolate=True).filter(conf=...)
    stream = pipeline(items)

This is an in-process coordination mechanism, not an external message broker.

Can I store a workflow as JSON?
-------------------------------

Yes. A workflow stored as a JSON *workflow document* (``WorkflowDocument``) is a
first-class input, and ``riko`` ships three commands for working with these files:

- ``build-workflow`` converts a serialized bare-bones DAG (``PipeDag``), a serialized
  pipe definition (``PipeDef``), or a ``WorkflowDocument`` into a validated
  ``WorkflowDocument``.
- ``compile-workflow`` translates a ``WorkflowDocument`` into a workflow module
  (``WorkflowModule``).
- ``run-pipe -p flow.json`` executes a ``WorkflowDocument`` directly (``-p`` also runs
  a ``WorkflowModule`` such as ``flow.py``, or a pipe script).

The tersest workflow format is a ``PipeDag``: a list of ``modules`` (``name`` plus
optional ``id``/``conf``/``options``) and optional ``[source, target]`` wires. When
``wires`` are omitted, the modules are chained linearly, and a missing ``id`` defaults
to ``sw-{n}``. The terse form is just:

.. code-block:: json

    {
        "modules": [
            {"name": "fetchdata", "conf": {"url": "feed.json", "path": "value.items"}},
            {"name": "truncate", "conf": {"count": 3}}
        ]
    }

A scalar ``conf`` value may be written plainly, as ``count`` is above, or as a
``{"type": …, "value": …}`` mapping (the Yahoo! Pipes form) to have it cast
from a string. E.g., ``{"count": {"type": "int", "value": "3"}}``. A **bare**
``{"value": "3"}`` is neither: it carries no ``type``, so it stays an ordinary
nested mapping rather than being unwrapped to ``3``.

A wire may carry a third entry naming the port it enters, so the secondary input
streams of a fan-in operator such as ``join`` or ``union`` are expressible too — the
first input port is ``in``, the rest are ``in:1``, ``in:2``, and so on. The ``union``
example under `How do synchronous and asynchronous pipelines differ`_ wires its second
input stream with
``["f2", "u", "in:1"]``.

``build-workflow`` detects which form it was handed—a serialized ``PipeDag``, a
serialized ``PipeDef`` (the older ``{"src": …, "tgt": …}`` wire format), or a
``WorkflowDocument``—and always emits a ``WorkflowDocument``. So it is also how a
stored ``PipeDef`` is brought forward. Pass ``--format {dag,v1,v2}`` to pin the reading,
and ``-c``/``--compact`` for the byte-stable condensed single-line form.
``compile-workflow`` takes ``WorkflowDocument``\s only.

Both commands write to stdout, or to a file via ``-o``. Since ``compile-workflow`` reads
stdin when given ``-`` (or no path at all), the two compose directly and turn a
serialized ``PipeDag`` straight into runnable Python. Add ``-v`` to report the modules
used and bytes written to stderr:

.. code-block:: bash

    build-workflow dag.json | compile-workflow - -o flow.py -v

The `Cookbook`_ shows the same commands run one step at a time.

See the `DAG format`_ doc and the `Cookbook`_ for the full format/expansion rules and
examples.

How do I see a workflow's inputs and dependencies without running it?
---------------------------------------------------------------------

Read them from the workflow definition or via ``describe_module``. ``describe_module``
takes a module name or a pipe and returns its ``ModuleDefinition``. ``input_schemas``
holds the inputs' schemas, and ``dependencies`` lists the modules and stored workflows.
A built-in module reports no inputs and no dependencies.

.. code-block:: python

    >>> from riko import Pipeline, Sources, describe_module
    >>> from riko.ext import register_workflow_store, temporary_registrations
    >>> fetch = Pipeline.from_module(Sources.FETCH)
    >>> fetch.workflow.dependencies
    ('fetch',)
    >>> fetch.workflow.input_schemas
    FrozenDict({})
    >>>
    >>> with temporary_registrations():
    ...     register_workflow_store(package="examples.pyworkflows", replace=True)
    ...     describe_module("pipe:timezone").dependencies
    ...     describe_module("pipe:timezone").input_schemas
    ('dateformat', 'itembuilder')
    FrozenDict({})
    >>> describe_module(Sources.FETCH).dependencies
    ()

A ``Pipeline`` reports its own through ``pipeline.workflow``. A stored workflow's
``pipe:<id>`` reports its workflow's. A compiled workflow module's pipe reports the
same. See `Inspecting a pipeline`_ in the cookbook.

Can I create custom modules?
----------------------------

Yes. ``riko.ext`` exposes ``processor``, ``operator``, and ``splitter``
decorators plus supported protocols and metadata types. Decorated functions can
be called directly and composed with ordinary Python.

To make a module resolvable by name (so ``Pipeline.from_module('your.module', …)``,
``.pipe('your.module')``, and the ``|`` operator can find it), package it so it
exposes ``pipe`` and/or ``async_pipe`` functions, then either register it with the
module registry at runtime or declare an entry point.

For entry point discovery, point it straight at the module. riko reads ``pipe``/
``async_pipe`` off it and uses its docstring summary as the discovery ``description``:

.. code-block:: toml

    # pyproject.toml
    [project.entry-points."riko.modules"]
    "example.shout" = "your_ext.shout"  # a module exposing pipe/async_pipe

For finer control (explicit callables, a custom description), name a
``ModuleDefinition`` or a zero-arg factory returning one instead:

.. code-block:: python

    # your_ext/modules.py
    from riko.ext import ModuleDefinition
    from your_ext import shout

    shout_definition = ModuleDefinition.from_module(
        shout, name="example.shout", description="Uppercase 'content'."
    )

.. code-block:: toml

    # pyproject.toml
    [project.entry-points."riko.modules"]
    "example.shout" = "your_ext.modules:shout_definition"

For runtime registration, call ``register_module`` instead:

.. code-block:: python

    # your_ext/__init__.py
    from riko.ext import ModuleDefinition, register_module
    from your_ext import shout

    register_module(ModuleDefinition.from_module(shout, name="example.shout"))

``from_module`` takes an object exposing ``pipe``/``async_pipe`` and registers what it
finds there. You can alternatively pass ``sync_pipe``/``async_pipe`` to ``ModuleDefinition``
directly for bare callables. Registered and entry-point names surface in
``list_modules()`` alongside the packaged built-ins. See ``examples/riko-example-ext``
for a complete example, the `Cookbook`_ for custom ``processor`` and ``operator``
examples, and the `contributing guide`_ for the additional work required for a built-in
module.

How should I handle errors and resource cleanup?
------------------------------------------------

Normal module exceptions propagate out of the iteration that triggered them. An unknown
module name raises ``UnsupportedModuleError`` before anything runs. A ``Pipeline``
carries no state of its own, so there is nothing to inspect or reset afterwards. Run it
again, with a fresh seed if it takes one.

Each run closes its resources when it is exhausted or closed. Otherwise it issues a
``ResourceWarning`` if a resource was left open for garbage collection. If you intend to
stop early, use the context manager ``with pipeline.open(items) as stream:``
(``async with`` for async iteration). Leaving the block closes the run.

Closing a run never waits on a read. With ``concurrency`` > 1, an async generator
``seed`` may be in the middle of a read when the run closes. In that case it cancels the
read and runs its ``finally`` block while cancelled. It cuts an ``await`` there short.

To let that cleanup finish, shield it with a time limit below the run's
``shutdown_timeout`` (default 30 seconds):

.. code-block:: python

    >>> import anyio
    >>> from riko import Pipeline, run
    >>>
    >>> class Connection:
    ...     closed = False
    ...
    ...     async def rows(self):
    ...         yield {'id': 1}
    ...         await anyio.sleep_forever()
    ...
    ...     async def aclose(self):
    ...         await anyio.sleep(0.01)
    ...         self.closed = True

    # A seed whose cleanup finishes even when its read is cancelled
    >>> async def gen_rows(connection):
    ...     try:
    ...         async for row in connection.rows():
    ...             yield row
    ...     finally:
    ...         with anyio.move_on_after(5, shield=True):
    ...             await connection.aclose()
    >>>
    >>> async def main(connection):
    ...     pipeline = Pipeline().map(dict).with_execution(concurrency=2, ordered=False)
    ...
    ...     async with pipeline.open(gen_rows(connection)) as stream:
    ...         print(await anext(stream))
    ...
    ...     print(connection.closed)
    >>>
    >>> connection = Connection()
    >>> run(main, connection)
    {'id': 1}
    True

An unlimited shield (``anyio.CancelScope(shield=True)``) could keep the run from
closing on time, so give the shield a time limit.

If a run fails and a cleanup also fails, you still get the run's error. Each cleanup
failure is logged and added to it as a note (see its ``__notes__``). If the run
succeeded, a single cleanup failure is raised as is, and several are raised together as
an ``ExceptionGroup``.

How do I change how much riko logs?
-----------------------------------

riko logs warnings and errors to stderr. Every riko logger is a child of the ``"riko"``
logger. One call sets the level for all of them: ``logging.DEBUG`` shows debug messages,
and ``logging.ERROR`` hides warnings, e.g.,
``logging.getLogger("riko").setLevel(logging.DEBUG)``.

Where should I report problems or contribute?
---------------------------------------------

Use the `issue tracker`_ for reproducible bugs and focused proposals. See the
`contributing guide`_ for the current uv setup, test, lint, type-check, tox, and
documentation workflow.

.. _What is riko's data model: #what-is-rikos-data-model
.. _Which Python versions are supported: #which-python-versions-are-supported
.. _Which imports are public: #which-imports-are-public
.. _What modules are available: #what-modules-are-available
.. _How do I discover installed modules: #how-do-i-discover-installed-modules
.. _What do processor, operator, and splitter mean: #what-do-processor-operator-and-splitter-mean
.. _How does a processor map over items: #how-does-a-processor-map-over-items
.. _What file types are supported: #what-file-types-are-supported
.. _What protocols are supported: #what-protocols-are-supported
.. _Which optional dependencies are available: #which-optional-dependencies-are-available
.. _How do synchronous and asynchronous pipelines differ: #how-do-synchronous-and-asynchronous-pipelines-differ
.. _How do I run a pipeline in parallel: #how-do-i-run-a-pipeline-in-parallel
.. _Is riko distributed: #is-riko-distributed
.. _Why does a pipeline see no items the second time: #why-does-a-pipeline-see-no-items-the-second-time
.. _Which operations materialize or retain input: #which-operations-materialize-or-retain-input
.. _How do I send one stream to multiple consumers: #how-do-i-send-one-stream-to-multiple-consumers
.. _Can I store a workflow as JSON: #can-i-store-a-workflow-as-json
.. _How do I see a workflow's inputs and dependencies without running it: #how-do-i-see-a-workflows-inputs-and-dependencies-without-running-it
.. _Can I create custom modules: #can-i-create-custom-modules
.. _How should I handle errors and resource cleanup: #how-should-i-handle-errors-and-resource-cleanup
.. _Where should I report problems or contribute: #where-should-i-report-problems-or-contribute
.. _Inspecting a pipeline: COOKBOOK.rst#inspecting-a-pipeline
.. _Fetch several sources: COOKBOOK.rst#fetch-several-sources

.. _README: ../README.rst
.. _Cookbook: COOKBOOK.rst
.. _exporting a stream: COOKBOOK.rst#exporting-a-stream
.. _installation guide: INSTALLATION.rst
.. _contributing guide: ../CONTRIBUTING.rst
.. _issue tracker: https://github.com/nerevu/riko/issues
.. _DAG format: DAG_FORMAT.rst
.. _Design Principles: ../README.rst#design-principles
.. _Alternate pipeline creation: COOKBOOK.rst#alternate-pipeline-creation

.. _aggregate: ../riko/modules/aggregate.py
.. _count: ../riko/modules/count.py
.. _csv: ../riko/modules/csv.py
.. _currencyformat: ../riko/modules/currencyformat.py
.. _datebuilder: ../riko/modules/datebuilder.py
.. _dateformat: ../riko/modules/dateformat.py
.. _exchangerate: ../riko/modules/exchangerate.py
.. _feedautodiscovery: ../riko/modules/feedautodiscovery.py
.. _fetch: ../riko/modules/fetch.py
.. _fetchdata: ../riko/modules/fetchdata.py
.. _fetchpage: ../riko/modules/fetchpage.py
.. _fetchsitefeed: ../riko/modules/fetchsitefeed.py
.. _fetchtable: ../riko/modules/fetchtable.py
.. _fetchtext: ../riko/modules/fetchtext.py
.. _filter: ../riko/modules/filter.py
.. _forever: ../riko/modules/forever.py
.. _geolocate: ../riko/modules/geolocate.py
.. _hash: ../riko/modules/hash.py
.. _input: ../riko/modules/input.py
.. _itembuilder: ../riko/modules/itembuilder.py
.. _join: ../riko/modules/join.py
.. _loop: ../riko/modules/loop.py
.. _receive: ../riko/modules/receive.py
.. _refind: ../riko/modules/refind.py
.. _regex: ../riko/modules/regex.py
.. _rename: ../riko/modules/rename.py
.. _reverse: ../riko/modules/reverse.py
.. _rssitembuilder: ../riko/modules/rssitembuilder.py
.. _send: ../riko/modules/send.py
.. _simplemath: ../riko/modules/simplemath.py
.. _slugify: ../riko/modules/slugify.py
.. _sort: ../riko/modules/sort.py
.. _split: ../riko/modules/split.py
.. _strconcat: ../riko/modules/strconcat.py
.. _strfind: ../riko/modules/strfind.py
.. _strreplace: ../riko/modules/strreplace.py
.. _strtransform: ../riko/modules/strtransform.py
.. _subelement: ../riko/modules/subelement.py
.. _substr: ../riko/modules/substr.py
.. _sum: ../riko/modules/sum.py
.. _tail: ../riko/modules/tail.py
.. _timeout: ../riko/modules/timeout.py
.. _tokenizer: ../riko/modules/tokenizer.py
.. _truncate: ../riko/modules/truncate.py
.. _typecast: ../riko/modules/typecast.py
.. _udf: ../riko/modules/udf.py
.. _union: ../riko/modules/union.py
.. _uniq: ../riko/modules/uniq.py
.. _urlbuilder: ../riko/modules/urlbuilder.py
.. _urlparse: ../riko/modules/urlparse.py
.. _write: ../riko/modules/write.py
.. _xpathfetchpage: ../riko/modules/xpathfetchpage.py
