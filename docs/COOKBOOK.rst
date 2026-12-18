riko Cookbook
=============

This cookbook presents ``riko`` recipes from basic iterator pipelines through
asynchronous execution, custom modules, testing, and compiling workflow documents.
Examples that read files use data bundled with ``riko`` (via ``get_path``) so
they run offline.

.. contents::
   :local:
   :depth: 2

Beginner recipes
----------------

Build your first pipeline
^^^^^^^^^^^^^^^^^^^^^^^^^

Create one ``item``, tokenize its ``content`` field into three ``items``, and
count them.

.. code-block:: python

    >>> from riko import Pipeline, Sources
    >>>
    >>> conf = {'attrs': {'key': 'content', 'value': 'a,bb,ccc'}}
    >>> pipeline = (
    ...     Pipeline.from_module(Sources.ITEMBUILDER, conf=conf)
    ...     .tokenizer(options={'emit': True})
    ...     .count()
    ... )
    >>> pipeline.first()
    {'count': 3}

``Pipeline`` resolves each chained attribute as a built-in ``module``. A module name
can be either a string or (as shown above) a member of the typed discovery tree
(``Sources``/``Transforms``/``Sinks``). The ``pipeline`` is an immutable definition. It
does no work until it is iterated (e.g., by ``list()`` or a ``for`` loop). A
``pipeline`` that starts from a ``source`` ``module`` runs on its own. Any other
``pipeline`` runs on the items you call it with (``pipeline(items)``).
See `discovering modules`_ in the FAQ for ``list_modules`` and ``describe_module``.

Transform, filter, and order items
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

The next ``pipeline`` keeps scores greater than 10, creates a slug from each title,
and orders the items by score.

.. code-block:: python

    >>> from riko import Pipeline
    >>>
    >>> items = [
    ...     {'title': 'Draft report', 'score': 8},
    ...     {'title': 'Final report', 'score': 21},
    ...     {'title': 'Release notes', 'score': 13},
    ... ]
    >>> rule = {'field': 'score', 'op': 'greater', 'value': 10}
    >>> replace = {'rule': {'find': ' ', 'replace': '-'}}
    >>> pipeline = (
    ...     Pipeline()
    ...         .filter(conf={'rule': rule})
    ...         .strreplace(conf=replace, options={'field': 'title', 'assign': 'slug'})
    ...         .sort(conf={'rule': {'field': 'score'}})
    ... )
    >>> [(item['slug'], item['score']) for item in pipeline(items)]
    [('Release-notes', 13), ('Final-report', 21)]

Call options travel in ``options``. ``field`` selects the input field passed to a
``processor``. ``assign`` names the field receiving the result. Passing
``options={'emit': True}`` instead yields the processed value as a new ``item`` rather than
assigning it to the original.

Combine multiple rules
^^^^^^^^^^^^^^^^^^^^^^

``filter`` accepts one rule or a list of rules. ``combine`` is ``and`` by
default and can be set to ``or``.

.. code-block:: python

    >>> from riko import Pipeline
    >>>
    >>> items = [
    ...     {'title': 'Alpha', 'score': 5, 'published': True},
    ...     {'title': 'Beta', 'score': 15, 'published': False},
    ...     {'title': 'Gamma', 'score': 20, 'published': True},
    ... ]
    >>> rules = [
    ...     {'field': 'score', 'op': 'atleast', 'value': 10},
    ...     {'field': 'published', 'op': 'truthy'},
    ... ]
    >>> pipeline = Pipeline.from_module("filter", conf={'rule': rules})
    >>> [item['title'] for item in pipeline(items)]
    ['Gamma']

Set ``permit=False`` to exclude matches instead of keeping them.

Read structured data
^^^^^^^^^^^^^^^^^^^^

``get_path`` resolves files bundled in ``riko/data`` and makes documentation
examples deterministic.

.. code-block:: python

    >>> from riko import Pipeline, Sources, get_path
    >>>
    >>> pipeline = Pipeline.from_module(Sources.FETCHDATA, conf={'url': get_path('quote.json')})
    >>> pipeline.first()['base']
    'USD'

Use ``fetchdata`` for JSON or XML records, ``csv`` for CSV parsing, and
``fetchtable`` for supported tabular formats. See the `FAQ`_ for the full format
matrix and each ``module`` configuration.

Read feeds
^^^^^^^^^^

``fetch`` normalizes RSS or Atom entries into dictionary-like ``items``.

.. code-block:: python

    >>> from riko import Pipeline, Sources, get_path
    >>>
    >>> pipeline = Pipeline.from_module(Sources.FETCH, conf={'url': get_path('gawker.xml')})
    >>> item = pipeline.first()
    >>> sorted(item)[:3]
    ['author', 'author_detail', 'authors']
    >>> item['pubDate'][:3]
    (2014, 8, 27)

Use ``fetchsitefeed`` to fetch the first feed discovered on a page or
``feedautodiscovery`` to return feed links for separate processing.

Read unstructured web content
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

``fetchpage`` returns page content and can select text between delimiters and
strip markup. This example uses an offline HTML fixture and keeps the text of the
page's ``<body>``.

.. code-block:: python

    >>> from riko import Pipeline, Sources, get_path
    >>>
    >>> conf = {
    ...     'url': get_path('users.jyu.fi.html'),
    ...     'start': '<body>',
    ...     'end': '</body>',
    ...     'detag': True,
    ... }
    >>> pipeline = Pipeline.from_module(Sources.FETCHPAGE, conf=conf)
    >>> pipeline.first()[:14]
    'Tidy your HTML'

Use ``fetchtext`` for plain text files and ``xpathfetchpage`` when XPath-based
selection is required and its optional XML parser (``lxml``) is installed.

User input
^^^^^^^^^^

The ``input`` module reads a value and casts it to its ``type``. Supply the value in the
``Context``'s ``inputs``, keyed by the module's ``input_key``. Otherwise ``input``
prompts on the console. It uses its ``default`` when ``inputs`` lacks the key, the
prompt receives an empty answer, or in test mode.

.. code-block:: python

    >>> from riko import Context, Pipeline, Sources
    >>>
    >>> conf = {'prompt': 'How old are you?', 'type': 'int', 'input_key': 'age'}
    >>> pipeline = Pipeline.from_module(Sources.INPUT, conf=conf)
    >>> answered = pipeline.with_context(Context(inputs={'age': '42'}))
    >>> answered.first()
    42
    >>> test_conf = {**conf, 'default': '30', 'test': True}
    >>> Pipeline.from_module(Sources.INPUT, conf=test_conf).first()
    30

A workflow run never prompts. Each input named in the workflow's input schemas comes
from ``inputs``, else from its schema's ``default``. The run raises when neither is
present (see "Workflow inputs" in the `DAG format doc`_).

Intermediate recipes
--------------------

Fetching data and feeds
^^^^^^^^^^^^^^^^^^^^^^^

`Read structured data`_ and `Read feeds`_ cover single sources. ``feedautodiscovery``
finds every feed linked from a page, and a ``union`` node fetches them all into one
``stream`` (wires, ports, and ``Workflow.parse`` are explained under
`Fetch several sources`_). Regardless of how a feed is fetched, its ``items`` have the
same structure.

.. code-block:: python

    >>> from riko import Pipeline, Sources, Workflow, get_path
    >>>
    >>> discovery = Pipeline.from_module(Sources.FEEDAUTODISCOVERY, conf={'url': get_path('bbc.html')})
    >>> urls = [entry['link'] for entry in discovery]
    >>> urls
    ['file://riko/data/bbci.co.uk.xml']
    >>> modules = [
    ...     {'id': f'feed-{n}', 'name': 'fetch', 'conf': {'url': url}}
    ...     for n, url in enumerate(urls)
    ... ]
    >>> wires = [
    ...     [f'feed-{n}', 'merged', f'in:{n}' if n else 'in']
    ...     for n in range(len(urls))
    ... ]
    >>> union = {'id': 'merged', 'name': 'union', 'conf': {}}
    >>> dag = {'modules': [*modules, union], 'wires': wires}
    >>> merged = Pipeline(Workflow.parse(dag))
    >>> merged.first()['title']
    "EU sets out 'phased' Brexit strategy"

Alternate ``conf`` value entry
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

A ``conf`` value doesn't have to be a literal. A ``subkey`` reference reads a field of
the current ``item``, and a terminal reference (below) reads the next item from another
node's stream.

.. code-block:: python

    >>> from riko import Pipeline, Sources, get_path
    >>>
    >>> conf = {'url': {'subkey': 'url'}}
    >>> items = [{'url': get_path('feed.xml')}]
    >>> pipeline = Pipeline.from_module(Sources.FETCH, conf=conf)
    >>> item = pipeline.first(items)
    >>> {'author', 'content', 'id', 'link', 'published', 'summary', 'title'} <= set(item)
    True

A ``conf`` value can also come from another node in a workflow. Declare the value
as a terminal reference, and wire the producing node into a port with the same name as
the terminal with an ``in:`` prefix (a name starting with a digit gets a leading underscore,
so ``1_URL`` becomes ``in:_1_URL``).

Here ``urlbuilder`` produces the URL that ``fetch`` reads. `Fetch several sources`_
introduces wires and ports, and `Compiling workflow documents`_ covers
``Workflow.parse``. The `DAG format doc`_ has the full rules for conf values filled from
another node.

.. code-block:: python

    >>> from riko import Pipeline, Workflow, get_path
    >>>
    >>> base = get_path('feed.xml')
    >>> fetch_conf = {'url': {'terminal': '1_URL', 'type': 'url'}}
    >>>
    >>> dag = {
    ...     'modules': [
    ...         {'id': 'url', 'name': 'urlbuilder', 'conf': {'base': base}},
    ...         {'id': 'feed', 'name': 'fetch', 'conf': fetch_conf},
    ...     ],
    ...     'wires': [['url', 'feed', 'in:_1_URL']],
    ... }
    >>> Pipeline(Workflow.parse(dag)).first()['title']
    'Donations'

Alternate pipeline creation
^^^^^^^^^^^^^^^^^^^^^^^^^^^

In addition to `Pipeline chaining`_ ``riko`` supports a pure functional
style [#]_. Every built-in module's ``pipe`` can also be called directly, which is useful
when control flow is easier to express explicitly.

.. warning::

   Direct module imports are implementation-level APIs and are not covered by
   the stable API guarantee. Application code that needs the stable public surface
   should prefer ``Pipeline``.

.. code-block:: python

    >>> from riko import get_path
    >>> from riko.modules.fetchpage import pipe as fetchpage
    >>> from riko.modules.strreplace import pipe as strreplace
    >>> from riko.modules.tokenizer import pipe as tokenizer
    >>> from riko.modules.count import pipe as count

    ### Set the module configurations ###
    #
    # Notes:
    #   - `get_path` just looks up files in the `data` directory to simplify
    #      testing
    #   - the `detag` option will strip all html tags from the result
    >>> url = get_path('users.jyu.fi.html')
    >>> fetch_conf = {'url': url, 'start': '<body>', 'end': '</body>', 'detag': True}
    >>> replace_conf = {'rule': {'find': '\n', 'replace': ' '}}

    ### Create a pipeline ###
    #
    # The following pipeline will:
    #   1. fetch the URL and return the content between the body tags
    #   2. replace newlines with spaces
    #   3. tokenize (split) the content by spaces, i.e., yield words
    #   4. count the words
    #
    >>> pages = fetchpage(conf=fetch_conf)
    >>> replaced = strreplace(pages, conf=replace_conf, assign='content')
    >>> words = tokenizer(replaced, conf={'delimiter': ' '}, emit=True)
    >>> counts = count(words)
    >>> next(counts)
    {'count': 70}

Notes

.. [#] See `Design Principles`_ for explanation on module types and sub-types

Chaining with the ``|`` operator or ``pipe`` method
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

Alongside attribute chaining (``pipeline.tokenizer(...)``), you can add a ``node`` to
a ``pipeline`` with the ``|`` operator or the ``pipe`` method. These take the module
name as either a string or a typed ``Sources``/``Transforms``/``Sinks`` member. They
also accept dynamic or dotted name modules, e.g., ``"microsoft.autopilot.ensure"``.

.. code-block:: python

    >>> from riko import Pipeline, Transforms
    >>>
    >>> items = [{"content": "a,b,c,a"}]
    >>> pipeline = Pipeline.from_module(Transforms.TOKENIZER)

    # chain a module by name
    >>> (pipeline | Transforms.HASH).first(items)
    {'content': 'a', 'hash': 393565300}

A ``pipeline`` holds no ``items`` of its own. Every run takes a ``seed`` as its first
argument, whether you call it (``pipeline(items)``), pipe it (``items | pipeline``),
open it (``pipeline.open(items)``), or read one ``item`` (``pipeline.first(items)``). A
chained ``pipeline`` is no different, so compose first and seed last.

.. code-block:: python

    >>> from riko import Pipeline, Transforms
    >>>
    >>> items = [{"content": "a,b,c,a"}]
    >>> pipeline = Pipeline.from_module(Transforms.TOKENIZER)

    # seed a pipeline with items
    >>> list(items | pipeline)
    [{'content': 'a'}, {'content': 'b'}, {'content': 'c'}, {'content': 'a'}]

    # seed a chained pipeline with items
    >>> list(items | pipeline.pipe(Transforms.TRUNCATE, conf={"count": 2}))
    [{'content': 'a'}, {'content': 'b'}]

``|`` also takes another ``Pipeline``, and reusable steps compose: ``(a | b) | c`` and
``a | (b | c)`` build the same ``pipeline``.

.. code-block:: python

    >>> from riko import Pipeline, Transforms
    >>>
    >>> items = [{"content": "a,b,c,a"}]
    >>> pipeline = Pipeline.from_module(Transforms.TOKENIZER)

    # compose reusable steps
    >>> chained = Pipeline.from_module(Transforms.UNIQ) | Transforms.COUNT
    >>> (pipeline | chained).first(items)
    {'count': 3}
    >>> (pipeline | Transforms.UNIQ | Transforms.COUNT).first(items)
    {'count': 3}

Fetch several sources
^^^^^^^^^^^^^^^^^^^^^

A ``union`` node merges ``items`` from multiple ``source`` nodes. Build the fan-in with
``Workflow.parse``. Each wire names the ``union`` port it enters, so the first source
goes to ``in`` and the rest to ``in:1``, ``in:2``, and so on (see the `DAG format
doc`_).

Concurrency is an execution-wide setting rather than a property of a node. It is
declared on the ``Pipeline`` with ``with_execution``. It applies to the item-wise
``processor`` steps, such as ``fetch``.

.. code-block:: python

    >>> from riko import Pipeline, Workflow, get_path
    >>>
    >>> dag = {
    ...     'modules': [
    ...         {'id': 'first', 'name': 'fetch', 'conf': {'url': get_path('feed.xml')}},
    ...         {'id': 'second', 'name': 'fetch', 'conf': {'url': get_path('gawker.xml')}},
    ...         {'id': 'merged', 'name': 'union', 'conf': {}},
    ...     ],
    ...     'wires': [['first', 'merged'], ['second', 'merged', 'in:1']],
    ... }
    >>> feeds = Pipeline(Workflow.parse(dag))
    >>> len(list(feeds))
    32
    >>> concurrent = feeds.with_execution(executor="thread", concurrency=4)
    >>> len(list(concurrent))
    32

.. note::

   Pending. The branches feeding a fan-in such as ``union`` are still pulled one at
   a time. Pulling them concurrently is not available yet.

Managing pipeline lifecycle
^^^^^^^^^^^^^^^^^^^^^^^^^^^

A ``Pipeline`` is an immutable *definition*, not a stream. Each call starts a fresh one-
shot run. Calling it twice runs the ``pipeline`` twice.

.. code-block:: python

    >>> from riko import Pipeline
    >>>
    >>> items = [{'content': 'a'}, {'content': 'b'}]
    >>> pipeline = Pipeline.from_module('truncate', conf={'count': 1})
    >>> list(pipeline(items))                  # one run
    [{'content': 'a'}]
    >>> list(pipeline(items))                  # a fresh run, same result
    [{'content': 'a'}]

``pipeline.open(items)`` returns a context manager instead. Leaving its ``with`` block
closes that run and its acquired resources.

.. code-block:: python

    >>> from riko import Pipeline
    >>>
    >>> items = [{'content': 'a'}, {'content': 'b'}]
    >>> pipeline = Pipeline.from_module('truncate', conf={'count': 1})
    >>>
    >>> with pipeline.open(items) as stream:
    ...     next(stream)
    {'content': 'a'}

Chaining derives a *new* definition and leaves the original untouched. A ``pipeline``
can serve as the prefix of several ``pipelines``.

.. code-block:: python

    >>> from riko import Pipeline
    >>>
    >>> attrs = {'key': 'content', 'value': "Let's talk about riko!"}
    >>> pipeline = Pipeline.from_module('itembuilder', conf={'attrs': attrs})
    >>> sorted(pipeline.workflow.nodes)
    ['itembuilder-1']
    >>> list(pipeline.count())
    [{'count': 1}]
    >>> list(pipeline.hash())
    [{'content': "Let's talk about riko!", 'hash': 456903819}]
    >>> sorted(pipeline.workflow.nodes)
    ['itembuilder-1']

Exporting a stream
^^^^^^^^^^^^^^^^^^

Iterating a ``pipeline`` yields ``items`` one at a time. ``export()`` materializes
them into a concrete list you can index, measure, and reuse.

.. code-block:: python

    >>> from riko import Pipeline, export
    >>>
    >>> pipeline = Pipeline.from_module("hash")
    >>> items = export(pipeline([{'content': 'a'}, {'content': 'b'}]))
    >>> len(items), items[0]['hash']      # unlike the pipeline, indexable & measurable
    (2, 393565300)

You can pass an export type as the second argument ``list`` (the default) and ``tuple``
return the items, and a format serializes them. A format may be a plain string or a
member of the typed ``Formats`` enum (recommended, for editor autocompletion).
``list_formats()`` lists the formats available at runtime (``ofx``/``qif`` require the
optional ``csv2ofx`` dependency). A format returns a ``StringIO`` buffer.

.. code-block:: python

    >>> from riko import Formats, Pipeline, export, list_formats
    >>>
    >>> items = [{"title": "a"}, {"title": "b"}]
    >>> pipeline = Pipeline.from_module("hash", options={"field": "title"})
    >>> {"csv", "geojson", "json", "jsonl"}.issubset(list_formats())
    True
    >>> export(pipeline(items), "tuple")
    ({'title': 'a', 'hash': 393565300}, {'title': 'b', 'hash': 1183997491})
    >>> export(pipeline(items), Formats.JSON).getvalue()
    '[{"hash": 393565300, "title": "a"}, {"hash": 1183997491, "title": "b"}]'


For serialized output, you can pass a file path or file like object as the third
argument.

``export()`` consumes the whole stream. To write **inside** a pipeline uninterrupted,
chain the ``write`` module: it serializes the stream to file with a ``Formats``
converter (``fmt`` defaults to the ``dest`` extension) and passes every item through
unchanged. This allows you to persist an intermediate result and continue processing.

.. code-block:: python

    >>> from riko import Pipeline, Sources, get_temp_file
    >>>
    >>> conf = {"attrs": {"key": "content", "value": "a,bb,ccc"}}
    >>> with get_temp_file() as fp:
    ...     pipeline = (
    ...         Pipeline.from_module(Sources.ITEMBUILDER, conf=conf)
    ...         .tokenizer()
    ...         .write(conf={"dest": fp.name})
    ...         .count()
    ...     )
    ...     pipeline.first()
    ...     fp.read()
    {'count': 3}
    b'[{"content": "a"}, {"content": "bb"}, {"content": "ccc"}]'

Given a destination directly, ``write`` instead appends a *write node* that declares
where the items go, how they are serialized, and how they reconcile with what is
already there.

.. code-block:: python

    from riko import Pipeline, Sources

    conf = {"attrs": {"key": "content", "value": "a,bb,ccc"}}
    pipeline = (
        Pipeline.from_module(Sources.ITEMBUILDER, conf=conf)
        .tokenizer()
        .write("report.csv", mode="replace")
        .count()
    )

.. note::

   Pending. ``pipeline.write(path, mode=, fmt=, keys=)`` already appends the write node
   to the definition, but iterating the pipeline raises ``InvalidPipelineError``
   until write-node execution lands. Use ``write(conf={"dest": ...})`` to write
   from inside a pipeline today.

Note that ``export`` is **eager**: it serializes the complete input stream into
memory, so don't use it on an unbounded ``stream``. The ``write`` module is likewise
eager: it serializes the whole ``stream`` before writing it.

Asynchronous pipelines
----------------------

The ``async`` extra (``python -m pip install "riko[async]"``) lets the same ``Pipeline``
run asynchronously. Build a ``pipeline`` as normal, then consume it with ``async for``,
or run it as a context manager with ``async with pipeline.open()``. A ``dag`` needs no
changes either: the ``union`` fan-in from `Fetch several sources`_ runs unchanged under
``async for``.

Each async ``source`` fetch reads its body fully into memory before parsing (a single
``await``). So ``stream`` here means ``Iterator[item]``, not an incremental network
read.

Lazy async iteration
^^^^^^^^^^^^^^^^^^^^

.. code-block:: python

    >>> from riko import Pipeline, Sources, get_path, run
    >>>
    >>> fetch_conf = {'url': get_path('feed.xml')}
    >>> filter_rule = {'field': 'title', 'op': 'contains', 'value': 'a'}

    ### Consume a Pipeline item-by-item with `async for` ###
    >>> async def main():
    ...     pipeline = (
    ...         Pipeline.from_module(Sources.FETCH, conf=fetch_conf)
    ...         .filter(conf={'rule': filter_rule})
    ...     )
    ...     titles = [item['title'] async for item in pipeline]
    ...     print(titles[0], '/', len(titles))
    >>>
    >>> run(main)
    Donations / 5

To read one item without a loop, ``await pipeline.afirst(items)``. To stop early, use
the context manager ``async with pipeline.open(items) as stream:``. Leaving the block
closes the run.

.. code-block:: python

    >>> from riko import Pipeline, run
    >>>
    >>> items = [{'content': 'riko,pipes,async'}]
    >>> pipeline = Pipeline.from_module('tokenizer', conf={'delimiter': ','}, options={'emit': True})
    >>>
    >>> async def first():
    ...     async with pipeline.open(items) as stream:
    ...         item = await anext(stream)
    ...
    ...     print(item['content'])
    >>>
    >>> run(first)
    riko

Bounded parallelism
^^^^^^^^^^^^^^^^^^^

Bounded ``concurrency`` with backpressure is an execution-wide setting declared with
``with_execution``. It caps the number of in-flight ``items`` across the whole run,
and ``ordered`` determines whether items keep source order. By default, they do.
``ordered=False`` yields items as they complete. Here ``hash`` processes each token the
``tokenizer`` emits, at most two at a time, in source order.

.. code-block:: python

    >>> from riko import Pipeline, Sources, alist, run
    >>>
    >>> conf = {'attrs': {'key': 'content', 'value': 'a,bb,ccc'}}
    >>> pipeline = (
    ...     Pipeline.from_module(Sources.ITEMBUILDER, conf=conf)
    ...     .tokenizer(options={'emit': True})
    ...     .hash()
    ...     .with_execution(concurrency=2, ordered=True)
    ... )
    >>> [item['content'] for item in run(alist, pipeline)]
    ['a', 'bb', 'ccc']

Under ``async for`` native async work runs inline and synchronous work runs on worker
threads (or on the event-loop thread with the inline executor). The ``source`` is
pulled only as workers free up. Under ``for`` a thread or process pool likewise pulls
the ``source`` no further ahead than it has workers.

``with_execution`` also takes ``shutdown_timeout``: the number of seconds a run's
cleanup may take (and, under ``for``, how long stopped worker processes get before
being killed). Settings a ``pipeline`` carries are readable as ``pipeline.settings``
(an ``ExecutionSettings``).

.. code-block:: python

    >>> from riko import Pipeline
    >>>
    >>> pipeline = Pipeline.from_module('hash').with_execution(
    ...     concurrency=2, shutdown_timeout=5.0
    ... )
    >>> pipeline.settings.concurrency, pipeline.settings.shutdown_timeout
    (2, 5.0)

Advanced recipes
----------------

Handling errors
^^^^^^^^^^^^^^^

Module and ``source`` exceptions propagate to the caller of the iteration that
hit them. Because a ``Pipeline`` is a definition rather than a running stream,
there is no failed state left behind: the error belongs to that one execution.

.. code-block:: python

    >>> from riko import Pipeline
    >>>
    >>> def broken_source():
    ...     yield {'content': 'first'}
    ...     raise RuntimeError('broken input')
    >>>
    >>> pipeline = Pipeline.from_module("hash")
    >>> try:
    ...     list(pipeline(broken_source()))
    ... except RuntimeError as exc:
    ...     print(exc)
    broken input

``riko`` doesn't provide a general retry policy or durable recovery layer. Put
retryable I/O behind a function or module with an explicit policy, or run
``riko`` inside an orchestrator when task-level retries and persistence are
required.

Using a one-off function
^^^^^^^^^^^^^^^^^^^^^^^^

``map`` applies a Python callable to each ``item``. It is the simplest option when a
transformation is local to one application. Inside a ``Pipeline`` chain, ``map``
appends the callable as its own node. It passes keyword arguments to the callable, and
``resources=`` passes resources the ``Context`` provides to it (see
`Providing resources`_).

.. code-block:: python

    >>> from riko import Pipeline
    >>>
    >>> def set_offset_length(item, *, offset):
    ...     return {**item, "length": len(item["content"]) + offset}
    >>>
    >>> items = [{"content": "a"}, {"content": "abcd"}]
    >>> pipeline = Pipeline().map(set_offset_length, offset=10)
    >>> [item["length"] for item in pipeline(items)]
    [11, 14]

``map`` considers each result the same item that ``fn`` received, even when ``fn``
returns a changed copy (as above). If ``fn`` instead builds a new item, pass
``riko.IdentityMode.DERIVE`` to ``identity``.

.. code-block:: python

    >>> from riko import Pipeline, IdentityMode
    >>>
    >>> def get_length(item):
    ...     return {"length": len(item["content"])}
    >>>
    >>> items = [{"content": "a"}, {"content": "abcd"}]
    >>> lengths = Pipeline().map(get_length, identity=IdentityMode.DERIVE)
    >>> list(lengths(items))
    [{'length': 1}, {'length': 4}]

Use the extension decorators when the transformation should have normal ``riko``
configuration, assignment, metadata, and sync/async wrappers.

Creating a custom processor
^^^^^^^^^^^^^^^^^^^^^^^^^^^

``processor`` wraps a function that handles one ``item`` at a time. A decorated
callable can be invoked functionally, or registered so ``Pipeline`` resolves it
by name (see `Registering a custom module`_ below).

.. code-block:: python

    >>> from riko.ext import processor
    >>>
    >>> @processor
    ... def uppercase(item, extraction, objconf, **kwargs) -> str:
    ...     return str(item['content']).upper()
    >>>
    >>> next(uppercase({'content': 'hello'}, assign='content'))
    {'content': 'HELLO'}

A ``processor`` can return one value, an ``item``, or an iterator. Use ``field``
and ``assign`` at the call site to control extraction and assignment.

A ``Pipeline`` considers a processor's results new items derived from the ``item`` they
came from. If your processor instead yields ``item`` as it is received, set ``identity``
to ``riko.IdentityMode.PRESERVE`` on the decorated function, and on its async version
too if the module has one.

.. code-block:: python

    >>> from riko import IdentityMode
    >>> from riko.ext import processor
    >>>
    >>> @processor
    ... def uppercase(item, extraction, objconf, **kwargs) -> str:
    ...     return str(item['content']).upper()
    >>>
    >>> uppercase.identity = IdentityMode.PRESERVE
    >>> uppercase.identity
    <IdentityMode.PRESERVE: 'preserve'>

The wrapped function can be a plain ``def`` that returns a synchronous result (as built-in
``count``/``reverse``/``sort`` do) *or* an ``async def`` that awaits real I/O (as
``strreplace``/``timeout`` and `register_module.py`_ do). Pass ``is_async=True`` to the
decorator to wrap a sync function that should be used for async runs. At runtime this is
only required when the function isn't named ``async_pipe``. A type checker needs it
whenever you assign the result to a typed ``async_pipe`` slot (as `register_module.py`_
does).

Creating a custom operator
^^^^^^^^^^^^^^^^^^^^^^^^^^

``operator`` receives the whole ``stream``. Use it for selection, aggregation,
or composition that cannot be expressed as an item-level ``processor``.

.. code-block:: python

    >>> from riko.ext import operator
    >>>
    >>> @operator(emit=True)
    ... def every_other(stream, extraction, tuples, **kwargs):
    ...     return (item for index, item in enumerate(stream) if index % 2 == 0)
    >>>
    >>> items = [{'value': value} for value in range(5)]
    >>> [item['value'] for item in every_other(items)]
    [0, 2, 4]

``operator`` functions should preserve iterator behavior unless the operation requires
materialization. Add both sync and async wrappers when users need both execution APIs.
An async operator's ``async_pipe`` returns an async iterator. Closing it before it is
exhausted also closes the streams it reads.

Registering a custom module
^^^^^^^^^^^^^^^^^^^^^^^^^^^

To make a custom module resolvable by name, i.e., so
``Pipeline.from_module('your.module', ...)`` and the ``|`` operator find it, register it
with ``riko.ext.register_module`` or declare a ``[project.entry-points."riko.modules"]``
entry point.

Build a ``ModuleDefinition`` from a module exposing ``pipe``/``async_pipe`` with
``ModuleDefinition.from_module``, or pass those callables explicitly. See
`riko-example-ext`_ (installable plugin), `register_module.py`_ (runtime
``register_module`` with explicit callables), and `register_alias.py`_ (runtime
``register_module`` aliasing a built-in), plus the `FAQ`_ entry
`Can I create custom modules`_ for the mechanics.

Providing resources
^^^^^^^^^^^^^^^^^^^

A module can access ``resources`` (e.g., a database connection or HTTP session) from its
``Context``. Add one using ``pipeline.with_resource``. If you already have a ``Context``
with resources (from a ``context.with_resource``), pass it to the ``Pipeline`` with
``pipeline.with_context``.

.. code-block:: python

    >>> from riko import Context, Pipeline
    >>>
    >>> def open_db():
    ...     yield {'owner': 'ops'}
    >>>
    >>> def enrich(item, *, db):
    ...     return {**item, 'db_owner': db['owner']}
    >>>
    >>> items = [{'content': 'a'}]
    >>> resources = {'db': 'db'}
    >>> pipeline = (
    ...     Pipeline()
    ...     .with_resource('db', open_db)
    ...     .map(enrich, resources=resources)
    ... )
    >>> list(pipeline(items))
    [{'content': 'a', 'db_owner': 'ops'}]
    >>> context = Context(inputs={'limit': 5}).with_resource('db', open_db)
    >>> shared = Pipeline().with_context(context).map(enrich, resources=resources)
    >>> list(shared(items))
    [{'content': 'a', 'db_owner': 'ops'}]
    >>> shared.context.inputs['limit']
    5

A generator function like ``open_db`` is a lifecycle that riko enters before the run and
closes after it. To share a client you already manage, wrap it with
``Resource.from_external``. Modules receive it, and riko never closes it.

.. code-block:: python

    >>> from riko import Pipeline, Resource
    >>>
    >>> def tag(item, *, client):
    ...     return {**item, 'tagged_session': client['session']}
    >>>
    >>> shared = Resource.from_external({'session': 'open'})
    >>> pipeline = (
    ...     Pipeline()
    ...     .with_resource('client', shared)
    ...     .map(tag, resources={'client': 'client'})
    ... )
    >>> list(pipeline([{'content': 'a'}]))
    [{'content': 'a', 'tagged_session': 'open'}]

A plain callable that returns the value should instead use ``Resource.from_factory``
with an explicit ``cleanup``.

Under ``for``, rejects a resource value that can only be closed asynchronously (an
``aclose`` with no ``close``). It logs an error message naming the fix. Create it with
an async factory or lifecycle (riko runs the async cleanup) or iterate with
``async for``.

Fanning out a stream
^^^^^^^^^^^^^^^^^^^^

Sometimes you need to consume the same ``stream`` from multiple independent pipelines.
For example, archiving every item while also sending urgent items to an alert queue.
Consuming the iterator twice would exhaust it, and materialising it into a list defeats
lazy evaluation. ``split`` fans a ``stream`` out today. ``publish`` and ``subscribe``
are planned for branches that run independently of the main ``pipeline``.

Splitting into branches
'''''''''''''''''''''''

``split`` returns one ``Pipeline`` per branch, each an identical copy of the ``stream``.
Each returned ``Pipeline`` is independent. Reading ``left`` and then ``right`` runs the
upstream ``stream`` twice.

.. code-block:: python

    >>> from riko import get_path, Pipeline, Sources
    >>>
    >>> url = get_path('feed.xml')
    >>> pipeline = Pipeline.from_module(Sources.FETCH, conf={'url': url})
    >>> left, right = pipeline.split(2)
    >>> left.first()['title']
    'Donations'
    >>> right.first()['title']
    'Donations'

The first branch to read an ``item`` gets it, and every other branch gets a copy. Pass
``isolate=False`` to share each ``item`` across the branches instead. ``Pipeline.union``
merges multiple ``streams`` into one ``Pipeline`` that yields every ``item`` of each
branch in turn.

.. code-block:: python

    >>> from riko import get_path, Pipeline, Sources
    >>>
    >>> url = get_path('feed.xml')
    >>> pipeline = Pipeline.from_module(Sources.FETCH, conf={'url': url})
    >>> left, right = pipeline.split(2)
    >>> merged = Pipeline.union(left, right)
    >>> merged.first()['title']
    'Donations'
    >>> len(list(merged)) == len(list(left)) + len(list(right))
    True

A ``split`` branch that reads behind its siblings buffers ``items`` it hasn't yet read.
Up to ``RIKO_BRANCH_BUFFER`` (1024 by default), or a pipeline's
``with_execution(overrides={"branch_buffer": …})`` for its runs.

Since a ``union`` reads its branches in turn, later ``split`` branches hold their entire
``stream`` until their turn comes. Therefore, a ``union`` run of ``split`` branches
whose ``stream`` holds more items than the buffer fails with ``PipelineError``.

By default, a read fails as soon as a sibling branch is a full buffer behind, even when
the ``stream`` has ended. ``with_execution(strict=True)`` with a full branch first
checks the ``source`` for another item and fails only if one remains. A run also fails
when a branch yields a different number of ``items`` than the ``split`` read.

Publishing to subscribers
'''''''''''''''''''''''''

A subscription will be a ``Pipeline`` declared with ``Pipeline.subscribe``, and
``publish`` will send a copy of each ``item`` into it while the main ``pipeline``
continues. The subscription's ``func`` will see each ``item`` as it is published.

.. code-block:: python

    from riko import Pipeline

    items = [{'title': 'Gravity paper'}, {'title': 'Breaking: riko 4.0'}]
    received = []
    subscriber = Pipeline.subscribe('subscriber', func=received.append)
    publisher = Pipeline().publish(subscriber)

    ### Consuming the publisher drives the push ###
    _ = list(publisher(items))

    ### The subscriber saw every item as it was published ###
    [item['title'] for item in received]

.. note::

   Pending. ``Pipeline.subscribe`` and ``publish`` exist but raise
   ``NotImplementedError`` until local subscriptions and publishing land.

``publish`` is designed to compose in a ``Pipeline`` chain via ``.publish(…)``. The
``stream`` will continue down the main ``pipeline`` while a copy flows to each
subscription. A subscription's ``func`` will run as each ``item`` is received. Its
return value is discarded and the ``item`` passes through unchanged. ``isolate`` will
keep a subscriber's failures out of the main ``pipeline``:

.. code-block:: python

    from riko import Pipeline

    ### `archived` and `alerted` stand in for your real side effects ###
    archived, alerted = [], []
    everything = Pipeline.subscribe('everything', func=archived.append)
    breaking = Pipeline.subscribe('breaking', func=alerted.append)

    items = [
        {'title': 'quiet', 'score': 42},
        {'title': 'breaking: riko 4.0', 'score': 980},
        {'title': 'also big', 'score': 750}
    ]

    ### Send ALL items to 'everything', filter, then send matches to 'breaking' ###
    pipeline = (
        Pipeline()
            .publish(everything)
            .filter(conf={'rule': [{'field': 'score', 'value': 500, 'op': 'greater'}]})
            .publish(breaking, isolate=True)
            .sort(conf={'rule': [{'field': 'score'}]})
    )

    ### Consume the main pipeline (this also drives the pushes) ###
    [item['title'] for item in pipeline(items)]  # sorted high score items

.. note::

   Pending. The chained form raises ``NotImplementedError`` like the standalone
   one until local subscriptions and publishing land.

A subscription is not a replay buffer. It sees ``items`` only while a publisher runs.
Iterating a subscription on its own afterwards starts a fresh, empty run. Observe
published ``items`` through ``func`` (or a write inside the subscription), not by
draining the subscription later.

Choosing between them
'''''''''''''''''''''

``split`` returns every branch at once, and each branch is an identical copy of the
``stream``. ``publish``/``subscribe`` will name each branch up front, let it carry its
own per-item callback, and let the main ``pipeline`` keep flowing while each subscriber
handles the ``items`` published to it.

+-------------------------------+---------------------------+----------------------------+
| Dimension                     | ``split``                 | ``publish`` / ``subscribe``|
+===============================+===========================+============================+
| API                           | Returns N pipelines       | Subscribers handle items   |
|                               | in one call               | as they are published      |
+-------------------------------+---------------------------+----------------------------+
| Callback per branch           | No. Identical copies.     | Yes. ``func=`` in each     |
|                               |                           | ``subscribe``; its return  |
|                               |                           | value is discarded         |
+-------------------------------+---------------------------+----------------------------+
| ``Pipeline`` chain            | ``split(2)`` ends the     | ``.publish(…)`` stays in   |
|                               | chain with N branches     | the chain                  |
+-------------------------------+---------------------------+----------------------------+

``split`` suits branches that all need the same ``items`` through the simplest possible
API. Once they land, ``publish``/``subscribe`` will suit branches that should run
independently. They will also suit a main ``pipeline`` that must stay in the chain
(e.g., inside a ``timeout`` or ``truncate`` composer). ``subscribe`` will also let each
branch run its own side effect (``func``) on every ``item`` without touching the main
``pipeline``.

Compiling workflow documents
^^^^^^^^^^^^^^^^^^^^^^^^^^^^

In addition to running Python pipe scripts and workflow modules, ``riko`` can run
JSON workflow documents (``WorkflowDocument``\s). The simplest way to author a
``Workflow`` is a *bare-bones DAG* (``PipeDag``), which ``Workflow.parse`` expands. It
is a list of ``modules`` plus optional wires. When ``wires`` are omitted the modules are
chained linearly and blank ``id``\s default to ``sw-{n}``. Each wire is a
``[source, target]`` pair, optionally followed by the port it enters. This makes fan-in
operators such as ``union``/``join`` expressible too.

.. code-block:: python

    >>> from riko import Pipeline, Workflow

    ### Author a terse, linear DAG (no wires, no ids) ###
    >>> itembuilder_conf = {'attrs': {'key': 'greeting', 'value': 'hello'}}
    >>> rename_conf = {'rule': {'field': 'greeting', 'newval': 'salutation'}}
    >>> dag = {
    ...     'modules': [
    ...         {'name': 'itembuilder', 'conf': itembuilder_conf},
    ...         {'name': 'rename', 'conf': rename_conf},
    ...     ]
    ... }

    ### Expand it into a validated Workflow and run it ###
    >>> flow = Workflow.parse(dag)
    >>> list(Pipeline(flow))
    [{'salutation': 'hello'}]

Other ways in and out of a ``Workflow``:

- ``Workflow.parse`` also reads a workflow document (``WorkflowDocument``) or a pipe
  definition (``PipeDef``)
- ``Workflow.load(path)`` reads any of them from a file
- ``Workflow.from_raw`` builds one from a ``WorkflowLike`` mapping
- ``flow.serialize()`` writes a ``WorkflowDocument``
- ``flow.input_schemas`` lists the JSON Schema input schemas ``Workflow.parse``
  creates, ``flow.validate_input_schemas()`` checks them, and
  ``pipeline.with_input_schemas(…)`` overrides them for a run

A ``Workflow`` composes like a ``Pipeline``: ``flow.with_nodes(node)`` appends a node
after the default output, and ``flow.with_workflow(other)`` appends a whole workflow.

.. code-block:: python

    >>> from riko import Pipeline, Workflow
    >>> from riko.ext import ModuleNode
    >>>
    >>> conf = {'attrs': {'key': 'greeting', 'value': 'hello'}}
    >>> flow = Workflow.parse({'modules': [{'name': 'itembuilder', 'conf': conf}]})
    >>> counted = flow.with_nodes(ModuleNode(id='count', name='count'))
    >>> list(Pipeline(counted))
    [{'count': 1}]
    >>> hashed = flow.with_workflow(Pipeline.from_module('hash').workflow)
    >>> hashed.dependencies
    ('hash', 'itembuilder')

``compile_workflow`` turns the same ``Workflow`` into a workflow module
(``WorkflowModule``): the Python source of a module that rebuilds it. The module
declares the graph with typed configuration classes. E.g., a ``sort`` node's ``conf``
becomes a ``SortRawConf``, so a type checker catches a bad option.

The module also exposes a single ``pipe`` (or, with ``is_async=True``, an
``async_pipe``) callable that runs the workflow through riko's execution with the
``Context`` you hand it. It is ordinary importable Python that you can edit or save
as ``pipe_<id>.py`` in a package. Register the package with
``riko.ext.register_workflow_store`` so a ``loop`` can embed it by the saved name.

.. code-block:: python

    >>> from riko import Workflow, compile_workflow
    >>>
    >>> itembuilder_conf = {'attrs': {'key': 'greeting', 'value': 'hello'}}
    >>> rename_conf = {'rule': {'field': 'greeting', 'newval': 'salutation'}}
    >>> dag = {
    ...     'modules': [
    ...         {'name': 'itembuilder', 'conf': itembuilder_conf},
    ...         {'name': 'rename', 'conf': rename_conf},
    ...     ]
    ... }
    >>> flow = Workflow.parse(dag)
    >>> source = compile_workflow(flow, 'pipe_demo')
    >>> print(next(l for l in source.splitlines() if l.startswith('pipe')))
    pipe = build_workflow_pipes(flow, dispatcher, name="pipe_demo").sync_pipe

The ``build-workflow``, ``compile-workflow``, and ``run-pipe`` commands work on the same
forms stored as files: ``build-workflow`` expands a serialized ``PipeDag`` into a
``WorkflowDocument``, ``run-pipe -p flow.json`` executes one, and ``compile-workflow`` emits
the ``WorkflowModule`` above.

.. code-block:: bash

    build-workflow dag.json -o flow.json
    compile-workflow flow.json -o flow.py
    run-pipe -p flow.json

``build-workflow`` also converts a serialized pipe definition (``PipeDef``, the older
``{"src": …, "tgt": …}`` wire format). ``compile-workflow`` takes ``WorkflowDocument``\s
only. ``run-pipe -p`` runs a ``WorkflowDocument``, a ``WorkflowModule`` such as
``flow.py``, or a pipe script (a Python file that defines ``pipe(test=False)``).

See the `DAG format doc`_ for the complete schema and expansion rules, and the FAQ's
`Can I store a workflow as JSON`_ for chaining ``build-workflow`` into
``compile-workflow`` through stdin.

Running stored workflows
^^^^^^^^^^^^^^^^^^^^^^^^

A stored workflow is one that ``riko`` finds by its ``pipe_<id>`` name. Tell ``riko``
where to look with ``riko.ext.register_workflow_store``. ``package=`` imports a
package's ``pipe_<id>.py`` files, i.e., saved workflow modules (``WorkflowModule``\s).
``directory=`` reads a directory's ``pipe_<id>.json`` workflow documents
(``WorkflowDocument``\s).

Run a stored workflow by name with ``Pipeline.from_module``, or embed it in a ``loop``.
You can also use ``pipe:<id>`` as an alias for ``pipe_<id>``.

.. code-block:: python

    >>> from riko import Pipeline, get_temp_path
    >>> from riko.ext import register_workflow_store, temporary_registrations
    >>>
    >>> conf = {'attrs': {'key': 'greeting', 'value': 'hello'}}
    >>> greet = Pipeline.from_module('itembuilder', conf=conf)
    >>>
    >>> with get_temp_path('pipe_greet.json') as document, temporary_registrations():
    ...     _ = document.write_bytes(greet.workflow.serialize())
    ...     register_workflow_store(directory=document.parent, replace=True)
    ...     list(Pipeline.from_module('pipe:greet'))
    [{'greeting': 'hello'}]

Notes:

- If the package has ``pipe_greet.py`` and the directory has ``pipe_greet.json``, the
  package's file wins.

- Registering a second package or directory raises ``ValueError`` unless you pass
  ``replace=True``.

- ``riko.ext.temporary_registrations()`` scopes registrations to a ``with`` block. On
  exit it restores any previously registered modules, targets, and workflow stores.

- Running a ``pipe_<id>`` that neither has raises ``UnsupportedWorkflowError``.

- ``get_temp_path(name)`` (``async_get_temp_path`` in an async run) gives a temporary
  path named ``name`` (default ``"tmp"``) in a fresh temporary directory. The
  directory is removed on exit unless you pass ``delete=False``.

Inspecting a pipeline
^^^^^^^^^^^^^^^^^^^^^

The FAQ's `How do I see a workflow's inputs and dependencies without running it`_
covers inspecting a ``Pipeline`` or a stored workflow. A compiled workflow module (see
`Compiling workflow documents`_) reports the same without running: its ``pipe`` carries
the ``dependencies`` and ``input_schemas`` of the ``Workflow`` it was compiled from.

.. code-block:: python

    >>> from riko import Workflow, compile_workflow
    >>>
    >>> itembuilder_conf = {'attrs': {'key': 'greeting', 'value': 'hi'}}
    >>> rename_conf = {'rule': {'field': 'greeting', 'newval': 'salutation'}}
    >>> dag = {
    ...     'modules': [
    ...         {'name': 'itembuilder', 'conf': itembuilder_conf},
    ...         {'name': 'rename', 'conf': rename_conf},
    ...     ]
    ... }
    >>> flow = Workflow.parse(dag)
    >>> flow.dependencies
    ('itembuilder', 'rename')
    >>> namespace = {}
    >>> exec(compile_workflow(flow, 'pipe_demo'), namespace)
    >>> pipe = namespace['pipe']
    >>> pipe.dependencies
    ('itembuilder', 'rename')
    >>> pipe.input_schemas
    FrozenDict({})

Performance and memory
----------------------

Keep the following execution behaviors in mind:

- A ``Pipeline`` is a definition. Every call starts a fresh run, so running it
  twice does the work twice. Materialize with ``export`` or ``list`` when you need to
  reuse a result.
- Most modules are lazy, but ``write``, ``sort``, ``reverse``, ``count``, and ``sum``
  with a ``group_key`` hold the whole ``stream`` in memory. None of these can run on an
  unbounded source. See the `FAQ`_ for the full table of what each retains.
- By default, ``processors`` process one ``item`` at a time, whether
  iterated sync or async. Use ``with_execution`` to set ``concurrency``. This does not affect
  ``operators`` such as ``sort``/``count``.
- Parallel execution keeps source order by default. Ordering can reduce throughput
  since slow items can block the entire stream. Pass ``ordered=False`` to yield items as
  they complete. See `Bounded parallelism`_ for how far ahead the ``source`` is pulled.
- ``split`` reads the upstream ``stream`` once. A branch may read up to
  ``RIKO_BRANCH_BUFFER`` items (1024 by default) behind its siblings. A run that falls
  further behind fails (see `Splitting into branches`_). To replace a pipeline run's
  cap, call ``with_execution(overrides={"branch_buffer": …})``.
- In an async run, a module that applies its rules one after another (e.g., ``rename``,
  ``regex``, ``sort``) lets other tasks, such as a ``timeout``, run once
  ``RIKO_YIELD_INTERVAL`` seconds pass (``0.001`` by default). Raising it to ``0.005``
  speeds up a multi-rule ``sort`` of a large ``stream`` by a few percent, but a
  ``timeout`` may then fire up to 5 ms late.
- ``publish``/``subscribe`` raise ``NotImplementedError`` until local subscriptions land
  (see `Fanning out a stream`_).
- Don't infer that parallel execution is faster. Measure the actual workload;
  pool startup, serialization, ordering, and I/O behavior can dominate small
  pipelines.

For dataframe-scale columnar analytics, a dataframe engine such as Pandas or
Polars may be a better fit. For distributed execution or durable orchestration,
run ``riko`` inside the relevant worker or task rather than treating ``riko`` as
the scheduler.

.. _FAQ: FAQ.rst
.. _discovering modules: FAQ.rst#how-do-i-discover-installed-modules
.. _Can I create custom modules: FAQ.rst#can-i-create-custom-modules
.. _Can I store a workflow as JSON: FAQ.rst#can-i-store-a-workflow-as-json
.. _riko-example-ext: ../examples/riko-example-ext
.. _register_module.py: ../examples/register_module.py
.. _register_alias.py: ../examples/register_alias.py
.. _Design Principles: ../README.rst#design-principles
.. _Pipeline chaining: ../README.rst#synchronous-processing
.. _DAG format doc: DAG_FORMAT.rst
.. _How do I see a workflow's inputs and dependencies without running it: FAQ.rst#how-do-i-see-a-workflows-inputs-and-dependencies-without-running-it
