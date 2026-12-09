# vim: sw=4:ts=4:expandtab
"""Provides internal tests for module, workflow, and write-target resolution."""

from __future__ import annotations

import json
import re
from functools import partial
from importlib.metadata import EntryPoint
from threading import Barrier, Thread
from types import ModuleType, SimpleNamespace
from typing import TYPE_CHECKING, ClassVar, assert_type, cast
from unittest.mock import Mock

import attrs
import pytest

from riko.base._exceptions import (
    InvalidPipelineError,
    UnsupportedModuleError,
    UnsupportedWorkflowError,
)
from riko.base._guards import is_mapping
from riko.base._paths import TESTS_DIR
from riko.definitions._module_definition import ModuleDefinition
from riko.definitions._targets import FileTarget
from riko.definitions._workflow_definition import Workflow
from riko.execution._prepared import ExecutionPlan
from riko.modules import describe_module
from riko.modules import hash as hash_module
from riko.modules import itembuilder as itembuilder_module
from riko.modules import regex as regex_module
from riko.modules import tokenizer as tokenizer_module
from riko.modules._metadata import get_module_metadata, list_module_metadata
from riko.modules.truncate import pipe as truncate
from riko.runtime._importutils import require_interface
from riko.runtime._module_registry import (
    ModuleRegistry,
    module_registry,
    register_module,
)
from riko.runtime._pipeline import Pipeline
from riko.runtime._registrations import temporary_registrations
from riko.runtime._registry import Registry
from riko.runtime._resolver import ResolverDispatcher, dispatcher
from riko.runtime._target_registry import (
    TargetRegistry,
    register_target,
    target_registry,
)
from riko.runtime._workflow_pipes import build_workflow_pipes, workflow
from riko.runtime._workflow_resolver import (
    WorkflowResolver,
    _build_resolved_workflow,
    register_workflow_store,
    workflow_resolver,
)
from riko.runtime._workflow_stores import (
    CompositeStore,
    DirectoryStore,
    MappingStore,
    PackageStore,
)
from riko.types._enums import Backends, ModuleName
from riko.types._wrappers import SubPipe, is_subpipe
from tests import pyworkflows
from tests._execution import (
    build_pipe_wrapper,
    build_sync_definition,
    module_workflow,
    registered_modules,
)
from tests._workflows import register_documents

if TYPE_CHECKING:
    from pathlib import Path

    from riko.types._wrappers import SyncModuleWrapper

_NAME = "acme.mod"
_MISSING_NAME = "nope"
_ADDED_NAME = "acme.added"
_MARKER = build_pipe_wrapper()
_DOC = "\nShouts each item.\n\nIgnored trailing prose.\n"
MOD_DEFN = build_sync_definition(_MARKER, name=_NAME)


def _document_resolver(directory, **kwargs) -> WorkflowResolver:
    """Builds a resolver whose document modules run through the global dispatcher."""
    resolver = WorkflowResolver(document_store=DirectoryStore(directory), **kwargs)
    resolver.register_dispatcher(dispatcher)
    return resolver


class _FileBackendTarget:
    backend: ClassVar[Backends] = Backends.FILE


@pytest.fixture
def fixed_registry():
    with registered_modules() as registry:
        yield registry


class TestWorkflowDecorator:
    def test_returns_a_tagged_copy(self):
        tagged = workflow(subtype="transformer")(truncate)

        assert tagged is not truncate
        assert truncate.type == "operator"
        assert truncate.name == "truncate"
        assert tagged.type == "pipe"
        metadata = get_module_metadata("truncate")
        assert metadata is not None
        assert metadata.type == "operator"

    def test_is_subpipe_narrows_an_untyped_value(self):
        values: list[object] = [workflow(subtype="transformer")(truncate), truncate]
        narrowed = [value for value in values if is_subpipe(value)]

        assert_type(narrowed, list[SubPipe])
        assert narrowed == values[:1]

    def test_declares_input_schemas_and_dependencies(self):
        tag = workflow(input_schemas={"q": "string"}, dependencies="fetch")
        tagged = tag(truncate)

        assert tagged.input_schemas == {"q": {"type": "string"}}
        assert tagged.dependencies == ("fetch",)

    def test_undeclared_metadata_is_none(self):
        tagged = workflow(subtype="transformer")(truncate)
        assert (tagged.input_schemas, tagged.dependencies) == (None, None)

    def test_rejects_positional_arguments(self):
        with pytest.raises(TypeError, match="Pipeline"):
            workflow(object())  # pyright: ignore[reportCallIssue]


class TestBuildWorkflowPipes:
    def test_an_unseeded_pipe_requires_a_seed(self):
        flow = module_workflow("reverse")
        pipes = build_workflow_pipes(flow, dispatcher)

        with pytest.raises(InvalidPipelineError, match="requires a seed"):
            list(pipes.sync_pipe())

    def test_stored_workflow_pipe_rejects_mode(self):
        flow = module_workflow("reverse")
        pipes = build_workflow_pipes(flow, dispatcher, name="pipe_reverse")

        with pytest.raises(TypeError, match=r"'pipe_reverse' .*describe_module"):
            pipes.sync_pipe(mode="describe")


class _FalsyPipe:
    """A pipe callable whose truthiness is ``False`` but which still has a name."""

    __name__ = "double"

    def __bool__(self) -> bool:
        return False

    def __call__(self, source, **kwargs):
        return source


class _Typo(ModuleName):
    TRUNKATE = "trunkate"


BUILTIN_SHADOWS = [
    pytest.param(
        ModuleRegistry(),
        build_sync_definition(_MARKER, name="count"),
        "module",
        id="module",
    ),
    pytest.param(TargetRegistry(), _FileBackendTarget, "target", id="target"),
]


SUBCLASS_HOOKS = [
    pytest.param("_key", "entry", id="key"),
    pytest.param("_load", SimpleNamespace(name="entry"), id="load"),
]


class TestModuleRegistry:
    def test_builtin_resolves_lazily(self, fixed_registry):
        assert fixed_registry.require("tokenizer").__name__ == "pipe"

    def test_runtime_registration_takes_precedence(self, fixed_registry):
        definition = build_sync_definition(_MARKER, name="tokenizer")
        fixed_registry.register(definition, replace=True)
        assert fixed_registry.require("tokenizer") is _MARKER

    @pytest.mark.parametrize(("registry", "entry", "label"), BUILTIN_SHADOWS)
    def test_register_rejects_builtin_shadow_without_replace(
        self, registry, entry, label
    ):
        with pytest.raises(ValueError, match=f"shadows a built-in {label}"):
            registry.register(entry)

        assert registry.registered_names == ()

    def test_registered_names_are_sorted(self, fixed_registry):
        fixed_registry.register(build_sync_definition(_MARKER, name="zeta"))
        fixed_registry.register(build_sync_definition(_MARKER, name="alpha"))
        assert fixed_registry.registered_names == ("alpha", "zeta")

    def test_falsy_callable_supplies_name(self):
        pipe = cast("SyncModuleWrapper", _FalsyPipe())
        assert ModuleDefinition(sync_pipe=pipe).name == "double"

    def test_module_convention_snapshots_at_construction(self, fixed_registry):
        other = build_pipe_wrapper()
        mod = SimpleNamespace(pipe=_MARKER, __name__="pkg.snap")
        definition = ModuleDefinition.from_module(mod)
        fixed_registry.register(definition)
        mod.pipe = other
        mod.__name__ = "pkg.other"

        assert definition.name == "snap"
        assert attrs.evolve(definition, description="z").name == "snap"
        assert fixed_registry.require("snap") is _MARKER

    def test_module_convention_derives_both_interfaces(self, fixed_registry):
        other = build_pipe_wrapper()
        mod = SimpleNamespace(pipe=_MARKER, async_pipe=other)
        fixed_registry.register(ModuleDefinition.from_module(mod, name=_NAME))

        assert fixed_registry.require(_NAME) is _MARKER
        assert fixed_registry.require(_NAME, True) is other

    def test_module_convention_description_override(self):
        mod = SimpleNamespace(pipe=_MARKER, __doc__="Shouts.")
        definition = ModuleDefinition.from_module(mod, description="Yells.")
        assert definition.description == "Yells."

    def test_explicit_callable_overrides_module(self, fixed_registry):
        other = build_pipe_wrapper()
        mod = SimpleNamespace(pipe=other, async_pipe=other)
        derived = ModuleDefinition.from_module(mod, name=_NAME)
        definition = attrs.evolve(derived, sync_pipe=_MARKER)
        fixed_registry.register(definition)

        assert fixed_registry.require(_NAME) is _MARKER  # explicit wins
        assert fixed_registry.require(_NAME, True) is other  # from module

    @pytest.mark.parametrize(("method", "arg"), SUBCLASS_HOOKS)
    def test_base_registry_requires_subclass_hooks(self, method, arg):
        with pytest.raises(NotImplementedError, match=rf"Registry\.{method} must"):
            getattr(Registry(), method)(arg)

    @pytest.mark.parametrize("name", ["trunkate", _Typo.TRUNKATE])
    @pytest.mark.parametrize("method", ["require", "require_interfaces"])
    def test_missing_module_hints_at_close_matches(self, fixed_registry, method, name):
        with pytest.raises(
            UnsupportedModuleError, match=r"did you mean 'truncate'\?"
        ) as e:
            getattr(fixed_registry, method)(name)

        assert type(e.value.module_name) is str
        assert e.value.module_name == "trunkate"
        assert e.value.matches == ("truncate",)

    def test_missing_module_without_close_match_keeps_the_bare_message(
        self, fixed_registry
    ):
        with pytest.raises(UnsupportedModuleError) as e:
            fixed_registry.require(_MISSING_NAME)

        assert str(e.value) == f"Unsupported riko module: {_MISSING_NAME}"

    def test_missing_dotted_module_raises_unsupported(self, fixed_registry):
        """
        Rejects a dotted name as an unknown module.

        A dotted name is not a built-in, so the registry refuses it before any
        import is attempted.
        """
        with pytest.raises(UnsupportedModuleError):
            fixed_registry.require("acme.nope")

    def test_transitive_import_error_preserved(self, fixed_registry, monkeypatch):
        """Preserve ``ModuleNotFoundError`` for missing internal dependencies."""

        def fake_import(name, *args, **kwargs):
            if name == "riko.modules.tokenizer":
                raise ModuleNotFoundError("No module named 'ghost'", name="ghost")

            return __import__(name, *args, **kwargs)

        monkeypatch.setattr("riko.base._typing.import_module", fake_import)

        with pytest.raises(ModuleNotFoundError) as e:
            fixed_registry.require("tokenizer")

        assert not isinstance(e.value, UnsupportedModuleError)

    def test_register_rejects_duplicate_without_replace(self, fixed_registry):
        fixed_registry.register(MOD_DEFN)

        with pytest.raises(ValueError, match="already registered"):
            fixed_registry.register(MOD_DEFN)

        fixed_registry.register(MOD_DEFN, replace=True)

    def test_registered_module_missing_interface_raises(self, fixed_registry):
        fixed_registry.register(build_sync_definition(_MARKER, name=_MISSING_NAME))

        with pytest.raises(UnsupportedModuleError, match="has no 'async_pipe'"):
            fixed_registry.require(_MISSING_NAME, True)

    def test_runtime_register_requires_name(self, fixed_registry):
        with pytest.raises(ValueError, match="needs a name"):
            fixed_registry.register(ModuleDefinition(sync_pipe=_MARKER))


IMPORT_ERRORS = [
    pytest.param(
        ModuleNotFoundError("No module named 'phantom_dep'", name="phantom_dep"),
        "phantom_dep",
        id="nested-dependency",
    ),
    pytest.param(
        ModuleNotFoundError("broken import with no module name"),
        "no module name",
        id="unnamed",
    ),
]


class TestDescribeModule:
    def test_describes_a_pipe_from_its_stamped_metadata(self):
        definition = describe_module(truncate)
        described = (definition.name, definition.input_schemas, definition.dependencies)
        assert described == ("truncate", {}, ())

    def test_undeclared_stored_workflow_reports_none(self):
        definition = describe_module("pipe_shout")
        assert definition is not None
        assert (definition.input_schemas, definition.dependencies) == (None, None)

    def test_unknown_stored_workflow_is_none(self):
        assert describe_module("pipe_missing") is None

    @pytest.mark.parametrize(("error", "match"), IMPORT_ERRORS)
    def test_describe_module_reraises_import_error(
        self, monkeypatch, error: ModuleNotFoundError, match: str
    ):
        def boom(target):
            raise error

        monkeypatch.setattr("riko.base._typing.import_module", boom)

        with pytest.raises(ModuleNotFoundError, match=match):
            describe_module("hash")

    def test_malformed_stored_document_raises(self, tmp_path):
        (tmp_path / "pipe_bad.json").write_text("{bad")
        register_workflow_store(directory=tmp_path, replace=True)

        with pytest.raises(InvalidPipelineError, match="malformed"):
            describe_module("pipe_bad")


class TestRegisterModule:
    """Exercise ``register_module`` against the process-global registry."""

    def test_register_resolves_via_global_registry(self, fixed_registry):
        register_module(MOD_DEFN)
        assert dispatcher.require(_NAME) is _MARKER
        assert module_registry.require(_NAME) is _MARKER

    def test_register_runs_end_to_end(self, fixed_registry):
        """A registered alias of a built-in resolves and runs through a pipeline."""
        register_module(ModuleDefinition.from_module(tokenizer_module, name=_NAME))
        pipeline = Pipeline.from_module(_NAME, conf={"delimiter": " "})
        stream = pipeline([{"content": "a b c"}])
        expected = ["a", "b", "c"]
        assert [item.get("content") for item in stream if is_mapping(item)] == expected

    def test_registered_module_metadata_matches_the_catalog(self, fixed_registry):
        register_module(ModuleDefinition.from_module(tokenizer_module, name=_NAME))
        metadata = get_module_metadata(_NAME)
        catalog = {entry.name: entry for entry in list_module_metadata()}
        assert metadata is not None
        assert metadata.name == _NAME
        assert metadata == catalog[_NAME]


class TestTemporaryRegistrations:
    def test_replaced_module_comes_back(self, fixed_registry):
        """A replaced module comes back and a module added in the scope is gone."""
        register_module(MOD_DEFN)

        with temporary_registrations():
            replacement = build_sync_definition(build_pipe_wrapper(), name=_NAME)
            register_module(replacement, replace=True)
            register_module(build_sync_definition(_MARKER, name=_ADDED_NAME))
            assert module_registry.load_definition(_NAME) is replacement

        assert module_registry.load_definition(_NAME) is MOD_DEFN

        with pytest.raises(UnsupportedModuleError):
            dispatcher.require(_ADDED_NAME)

    def test_replaced_target_comes_back(self):
        with temporary_registrations():
            register_target(_FileBackendTarget, replace=True)
            assert target_registry.resolve(Backends.FILE) is _FileBackendTarget

        assert target_registry.resolve(Backends.FILE) is FileTarget

    def test_replaced_workflow_store_comes_back(self, tmp_path: Path):
        source = TESTS_DIR / "workflows" / "pipe_2de0e4517ed76082dcddf66f7b218057.json"
        (tmp_path / "pipe_gigs.json").write_bytes(source.read_bytes())
        before = workflow_resolver.load_workflow("pipe_gigs")

        with temporary_registrations():
            register_workflow_store(directory=tmp_path, replace=True)
            inside = workflow_resolver.load_workflow("pipe_gigs")

        after = workflow_resolver.load_workflow("pipe_gigs")
        assert inside != before
        assert after == before


class TestResolverDispatcher:
    def test_non_stored_workflow_name_routes_to_module_registry(self, fixed_registry):
        # A plain (non ``pipe_*``) name resolves through the module registry, so a
        # miss surfaces as UnsupportedModuleError, not UnsupportedWorkflowError.
        with pytest.raises(UnsupportedModuleError):
            dispatcher.require(_MISSING_NAME)

    def test_missing_stored_workflow_raises(self):
        with pytest.raises(UnsupportedWorkflowError, match="no store supplies") as err:
            dispatcher.require("pipe_missing")

        assert err.value.pipe_id == "pipe_missing"

    def test_name_no_resolver_accepts_raises_with_the_plain_name(self):
        local = ResolverDispatcher(WorkflowResolver())

        with pytest.raises(UnsupportedModuleError, match="no resolver accepts") as err:
            local.require(_Typo.TRUNKATE)

        assert type(err.value.module_name) is str

    def test_stored_workflow_without_interfaces_fails_validation_as_a_workflow(self):
        store = MappingStore({"pipe_empty": ModuleType("pipe_empty")})
        resolver = WorkflowResolver(module_store=store)
        local = ResolverDispatcher(module_registry, resolver)

        with pytest.raises(UnsupportedWorkflowError, match="no interfaces"):
            local.validate("pipe_empty")

    @pytest.mark.xfail(
        strict=True,
        raises=UnsupportedWorkflowError,
        reason="a runtime-registered pipe_* module is routed to the workflow "
        "resolver by name prefix and raises UnsupportedWorkflowError.",
    )
    def test_runtime_registered_pipe_prefixed_module_resolves(self, fixed_registry):
        """
        Prefer runtime registrations whose names start with ``pipe_``.

        These registrations must resolve to the registered callable rather than
        stored-workflow (``pipe_<id>``) name routing.
        """
        name = "pipe_transform"
        fixed_registry.register(build_sync_definition(_MARKER, name=name))
        assert dispatcher.require(name) is _MARKER


class TestRequireInterface:
    """A missing interface names the right kind of thing and keeps the bare name."""

    def test_missing_builtin_module_is_a_module_error(self):
        with pytest.raises(UnsupportedModuleError) as err:
            require_interface("nope")

        assert err.value.module_name == "nope"

    def test_builtin_module_without_interface_is_a_module_error(self):
        with pytest.raises(UnsupportedModuleError, match="has no 'async_pipe'") as err:
            require_interface("bare", is_async=True, loader=ModuleType)

        assert err.value.module_name == "bare"

    def test_stored_workflow_without_interface_is_a_workflow_error(self):
        with pytest.raises(UnsupportedWorkflowError, match="has no 'pipe'") as err:
            require_interface("pipe_bare", builtin=False, loader=ModuleType)

        assert err.value.pipe_id == "pipe_bare"


def _patch_entry_points(monkeypatch, *eps):
    ep_func = lambda group: list(eps) if group == "riko.modules" else []
    monkeypatch.setattr("riko.runtime._registry.entry_points", ep_func)
    # invalidate the cache memoized by the fixture's pre-test reset
    module_registry.reset()


class _FakeEntryPoint:
    """
    Mimics ``EntryPoint``: equal when name and value agree, whatever the dist.

    Entry points built from one definition share a value, as two distributions
    declaring the same target would.
    """

    def __init__(self, name, definition, dist=None):
        self.name = name
        self.value = f"fake:{id(definition)}"
        self.dist = None if dist is None else SimpleNamespace(name=dist)
        self._definition = definition

    def __eq__(self, other):
        return (self.name, self.value) == (other.name, other.value)

    def __hash__(self):
        return hash((self.name, self.value))

    def load(self):
        return self._definition


class TestRegistryEntryPoints:
    """an external package supplies modules via entry points."""

    def test_entry_point_module_resolves(self, monkeypatch, fixed_registry):

        _patch_entry_points(monkeypatch, _FakeEntryPoint(_NAME, MOD_DEFN))
        assert fixed_registry.require(_NAME) is _MARKER

    def test_name_stamped_from_entry_point_key(self, monkeypatch, fixed_registry):
        """Definition omits name so the registry adopts the entry-point key."""
        defn = ModuleDefinition(sync_pipe=_MARKER)
        _patch_entry_points(monkeypatch, _FakeEntryPoint(_NAME, defn))

        assert fixed_registry.require(_NAME) is _MARKER
        assert fixed_registry._load_entry_point(_NAME).name == _NAME

    def test_from_module_definition_must_name_the_entry_point(
        self, monkeypatch, fixed_registry
    ):
        """A module-derived name declares the module tail, so the key must match it."""
        mod = SimpleNamespace(pipe=_MARKER, __name__="pkg.shout")
        defn = ModuleDefinition.from_module(mod)
        _patch_entry_points(monkeypatch, _FakeEntryPoint(_NAME, defn))

        with pytest.raises(ValueError, match="must match"):
            fixed_registry.require(_NAME)

        named = ModuleDefinition.from_module(mod, name=_NAME)
        _patch_entry_points(monkeypatch, _FakeEntryPoint(_NAME, named))
        assert fixed_registry.require(_NAME) is _MARKER

    def test_entry_point_may_name_a_bare_module(self, monkeypatch, fixed_registry):
        """The entry point resolves to a module, not a ModuleDefinition."""
        other = build_pipe_wrapper()
        mod = SimpleNamespace(pipe=_MARKER, async_pipe=other, __doc__=_DOC)
        _patch_entry_points(monkeypatch, _FakeEntryPoint(_NAME, mod))

        assert fixed_registry.require(_NAME) is _MARKER
        assert fixed_registry.require(_NAME, True) is other

    def test_bare_module_description_from_docstring_summary(
        self, monkeypatch, fixed_registry
    ):
        mod = SimpleNamespace(pipe=_MARKER, __doc__=_DOC)
        _patch_entry_points(monkeypatch, _FakeEntryPoint(_NAME, mod))

        definition = fixed_registry.load_definition(_NAME)
        assert definition.name == _NAME
        assert definition.description == "Shouts each item."

    def test_runtime_registration_shadows_entry_point(
        self, monkeypatch, fixed_registry
    ):
        ep_marker = build_pipe_wrapper()
        ep_defn = build_sync_definition(ep_marker, name=_NAME)
        _patch_entry_points(monkeypatch, _FakeEntryPoint(_NAME, ep_defn))
        fixed_registry.register(MOD_DEFN, replace=True)
        pipe = fixed_registry.require(_NAME)
        assert pipe is _MARKER
        assert pipe is not ep_marker

    def test_an_entry_point_listed_twice_resolves(self, monkeypatch, fixed_registry):
        twice = _FakeEntryPoint(_NAME, MOD_DEFN, dist="acme")
        _patch_entry_points(monkeypatch, twice, twice)

        assert fixed_registry.require(_NAME) is _MARKER

    def test_entry_points_discovered_lazily_once(self, monkeypatch, fixed_registry):
        calls = {"n": 0}

        def counting(group):
            calls["n"] += 1
            return []

        monkeypatch.setattr("riko.runtime._registry.entry_points", counting)
        fixed_registry.reset()

        with pytest.raises(UnsupportedModuleError):
            fixed_registry.require(_MISSING_NAME)

        with pytest.raises(UnsupportedModuleError):
            fixed_registry.require(_MISSING_NAME)

        assert calls["n"] == 1

    def test_racing_first_loads_get_one_entry(self, monkeypatch, fixed_registry):
        barrier = Barrier(2)

        def factory():
            barrier.wait(timeout=5)
            return build_sync_definition(build_pipe_wrapper(), name=_NAME)

        _patch_entry_points(monkeypatch, _FakeEntryPoint(_NAME, factory))
        loaded: list[ModuleDefinition | None] = []
        load = partial(fixed_registry.load_definition, _NAME)
        threads = [Thread(target=lambda: loaded.append(load())) for _ in range(2)]

        for thread in threads:
            thread.start()

        for thread in threads:
            thread.join(timeout=5)

        assert len(loaded) == 2
        assert loaded[0] is loaded[1]

    def test_name_key_mismatch_raises(self, monkeypatch, fixed_registry):
        defn = build_sync_definition(_MARKER, name="acme.other")
        _patch_entry_points(monkeypatch, _FakeEntryPoint(_NAME, defn))

        with pytest.raises(ValueError, match="must match"):
            fixed_registry.require(_NAME)

    def test_entry_point_without_interfaces_raises(self, monkeypatch, fixed_registry):
        mod = SimpleNamespace(nope=_MARKER)
        _patch_entry_points(monkeypatch, _FakeEntryPoint(_NAME, mod))

        with pytest.raises(TypeError, match="expected a ModuleDefinition"):
            fixed_registry.require(_NAME)

    def test_register_rejects_entry_point_shadow_without_replace(
        self, monkeypatch, fixed_registry
    ):
        _patch_entry_points(monkeypatch, _FakeEntryPoint(_NAME, MOD_DEFN))

        with pytest.raises(ValueError, match="shadows an entry-point module"):
            fixed_registry.register(MOD_DEFN)

    @pytest.mark.parametrize(
        "same_value", [False, True], ids=["different-values", "same-value"]
    )
    def test_duplicate_entry_point_names_raise(
        self, monkeypatch, fixed_registry, same_value
    ):
        other = MOD_DEFN if same_value else build_sync_definition(_MARKER, name=_NAME)
        acme = _FakeEntryPoint(_NAME, MOD_DEFN, dist="acme")
        globex = _FakeEntryPoint(_NAME, other, dist="globex")
        _patch_entry_points(monkeypatch, acme, globex)

        with pytest.raises(ValueError, match="acme, globex"):
            fixed_registry.require(_NAME)


EMBED_CYCLES = [
    pytest.param({"pipe_a": ["pipe_a"]}, "pipe_a -> pipe_a", id="direct"),
    pytest.param(
        {"pipe_a": ["pipe_b"], "pipe_b": ["pipe_a"]},
        "pipe_a -> pipe_b -> pipe_a",
        id="via",
    ),
    pytest.param({"pipe_a": [{"loop": "pipe_a"}]}, "pipe_a -> pipe_a", id="loop-embed"),
    pytest.param(
        {"pipe_a": ["pipe_b"], "pipe_b": ["pipe_c"], "pipe_c": ["pipe_b"]},
        "pipe_b -> pipe_c -> pipe_b",
        id="tail",
    ),
    pytest.param(
        {"pipe_a": ["pipe_b"], "pipe_b": ["pipe_c"], "pipe_c": ["forever"]},
        None,
        id="chain",
    ),
]


def _stored_resolver(
    documents: dict[str, list[str | dict[str, str]]], directory: Path
) -> WorkflowResolver:
    """Builds a resolver over stored workflows that name ``documents``' values."""

    def node(dependency: str | dict[str, str]) -> dict[str, object]:
        if isinstance(dependency, dict):
            result: dict[str, object] = {
                "name": "loop",
                "embed": {"name": dependency["loop"]},
            }
        else:
            result = {"name": dependency}

        return result

    for name, deps in documents.items():
        document = {"nodes": [node(dep) for dep in deps]}
        (directory / f"{name}.json").write_text(json.dumps(document))

    resolver = WorkflowResolver(document_store=DirectoryStore(directory))
    resolver.register_dispatcher(ResolverDispatcher(module_registry, resolver))
    return resolver


def _declared_resolver(**dependencies: list[str] | None) -> WorkflowResolver:
    """Builds a resolver over stored workflows whose pipes declare ``dependencies``."""
    modules = {}

    for name, declared in dependencies.items():
        module = ModuleType(name)
        tag = workflow(dependencies=declared)
        setattr(module, "pipe", tag(lambda item=None, **_: iter([])))  # noqa: B010
        modules[name] = module

    return WorkflowResolver(module_store=MappingStore(modules))


def _demo_resolver(**interfaces: object) -> WorkflowResolver:
    module = ModuleType("pipe_demo")

    for name, value in interfaces.items():
        setattr(module, name, value)

    return WorkflowResolver(module_store=MappingStore({"pipe_demo": module}))


WORKFLOW_PACKAGES = [
    pytest.param("tests.pyworkflows", id="import-path"),
    pytest.param(pyworkflows, id="package"),
]


class TestWorkflowResolver:
    def test_core_default_has_no_stored_workflows(self):
        """A bare (unconfigured) resolver finds no pipe_* module and no workflow."""
        resolver = WorkflowResolver()
        assert resolver.load("pipe_x") is None

        with pytest.raises(UnsupportedWorkflowError, match="no document store"):
            resolver.load_workflow("pipe_x")

    @pytest.mark.parametrize("package", WORKFLOW_PACKAGES)
    def test_configured_resolver_loads_resolved_workflow(self, package):
        resolver = WorkflowResolver(module_store=PackageStore(package))
        loaded = resolver.load("pipe_kazeeki1")
        assert loaded is not None
        assert loaded.__name__ == "tests.pyworkflows.pipe_kazeeki1"

    def test_interfaces_accept_the_colon_alias(self):
        resolver = _demo_resolver(pipe=tokenizer_module.pipe)
        assert resolver.require_interfaces("pipe:demo") == {"pipe"}

    def test_require_tags_a_copy_and_leaves_the_module_pipe_untouched(self):
        def plain(item=None, **kwargs):
            return iter([{"x": 1}])

        module = ModuleType("pipe_demo")
        setattr(module, "pipe", plain)  # noqa: B010
        resolver = WorkflowResolver(module_store=MappingStore({"pipe_demo": module}))
        first = resolver.require("pipe_demo")
        second = resolver.require("pipe_demo")

        assert module.pipe is plain
        assert not hasattr(plain, "type")
        assert first is not plain
        assert second is not plain
        assert first.type == second.type == "pipe"

    def test_require_returns_an_already_tagged_pipe_by_identity(self):
        tagged = workflow(subtype="transformer")(lambda item=None, **_: iter([]))
        resolver = _demo_resolver(pipe=tagged)
        assert resolver.require("pipe_demo") is tagged

    def test_async_pipe_callable_is_tagged_async_whatever_its_name(self):
        """An async pipe callable not named ``async_pipe`` is still tagged async."""

        async def gen_items(item=None, **kwargs):
            yield {"x": 1}

        resolver = _demo_resolver(
            pipe=lambda item=None, **kwargs: iter([]), async_pipe=gen_items
        )
        assert resolver.require("pipe:demo", is_async=True).is_async
        assert not resolver.require("pipe:demo").is_async

    def test_load_workflow_accepts_the_colon_alias(self):
        directory = TESTS_DIR / "workflows"
        resolver = WorkflowResolver(document_store=DirectoryStore(directory))
        assert resolver.load_workflow("pipe:gigs") == resolver.load_workflow(
            "pipe_gigs"
        )

    def test_rejected_registration_leaves_every_store_unchanged(self, tmp_path):
        document_store = DirectoryStore(tmp_path)
        resolver = WorkflowResolver(document_store=document_store)
        stores = (MappingStore({}), DirectoryStore(tmp_path))

        with pytest.raises(ValueError, match="document store already registered"):
            resolver.register(module_store=stores[0], document_store=stores[1])

        assert resolver._module_store is None
        assert resolver._document_store is document_store

    def test_require_walks_a_dependency_held_in_the_module_store(self, tmp_path):
        """
        A stored document may depend on a stored workflow the module store holds.

        The module store wins, so a malformed document of the same name is never read.
        """
        leaf = Workflow.parse({"nodes": [{"name": "forever"}]})
        modules = MappingStore(
            {"pipe_b": _build_resolved_workflow("pipe_b", leaf, dispatcher)}
        )
        (tmp_path / "pipe_a.json").write_text(
            json.dumps({"nodes": [{"name": "pipe_b"}]})
        )
        (tmp_path / "pipe_b.json").write_text("not a workflow document")
        document_store = DirectoryStore(tmp_path)
        resolver = WorkflowResolver(module_store=modules, document_store=document_store)
        resolver.register_dispatcher(ResolverDispatcher(module_registry, resolver))

        assert resolver.require("pipe_a").type == "pipe"

    @pytest.mark.parametrize(("documents", "cycle"), EMBED_CYCLES)
    def test_require_rejects_a_stored_workflow_that_embeds_itself(
        self, documents, cycle, tmp_path
    ) -> None:
        """A stored workflow that reaches itself is refused instead of recursing."""
        resolver = _stored_resolver(documents, tmp_path)

        if cycle is None:
            assert resolver.require("pipe_a").type == "pipe"
        else:
            match = rf"embeds itself \({re.escape(cycle)}\)\. .* from a 'loop' node"

            with pytest.raises(InvalidPipelineError, match=match):
                resolver.require("pipe_a")

    def test_require_treats_undeclared_dependencies_as_none(self):
        resolver = _declared_resolver(pipe_a=["pipe_b"], pipe_b=None)
        assert resolver.require("pipe_a").type == "pipe"

    def test_require_rejects_a_pipe_that_declares_itself(self):
        resolver = _declared_resolver(pipe_a=["pipe_a"])

        with pytest.raises(InvalidPipelineError, match=r"embeds itself \(pipe_a"):
            resolver.require("pipe_a")

    def test_missing_stored_workflow_interfaces_raise(self):
        with pytest.raises(UnsupportedWorkflowError, match="no store supplies"):
            WorkflowResolver().require_interfaces("pipe_missing")


class TestPackageStore:
    def test_a_hyphenated_name_finds_its_compiled_module(self):
        store = PackageStore("tests.pyworkflows")
        assert store.load("pipe_kazeeki-full") is not None
        assert (
            WorkflowResolver(module_store=store).load("pipe:kazeeki-full") is not None
        )

    def test_a_dotted_name_is_a_miss(self):
        store = PackageStore("tests.pyworkflows")
        assert store.load("pipe_kazeeki.full") is None

        with pytest.raises(UnsupportedWorkflowError, match="no store supplies"):
            WorkflowResolver(module_store=store).require("pipe_kazeeki.full")

    def test_a_plain_module_is_not_a_package(self):
        with pytest.raises(ValueError, match="is a module, not a package"):
            PackageStore(tokenizer_module)

    def test_mistyped_package_path_raises_when_built(self):
        with pytest.raises(ModuleNotFoundError, match="no_such_package"):
            PackageStore("tests.no_such_package")


# Each row: a stored document's bytes (``None`` makes it a directory), the error it
# raises, and the error's message.
UNREADABLE_DOCUMENTS = [
    pytest.param(None, OSError, r"pipe_bad\.json", id="directory"),
    pytest.param(b"\xff{}", InvalidPipelineError, "malformed JSON", id="undecodable"),
]

# Each row: a name containing a path separator, so the store never reads its path.
UNSAFE_DOCUMENT_NAMES = [
    pytest.param("pipe_a/../x", id="parent-in-path"),
    pytest.param("../x", id="outside-directory"),
    pytest.param("pipe_a/x", id="subdirectory"),
]


class TestDirectoryStore:
    def test_directory_store_parses_workflow(self):
        directory = TESTS_DIR / "workflows"
        resolver = WorkflowResolver(document_store=DirectoryStore(directory))
        assert isinstance(resolver.load_workflow("pipe_gigs"), Workflow)

        with pytest.raises(
            UnsupportedWorkflowError, match="no WorkflowDocument"
        ) as err:
            resolver.load_workflow("pipe_missing")

        assert err.value.pipe_id == "pipe_missing"

    @pytest.mark.parametrize(("document", "error", "match"), UNREADABLE_DOCUMENTS)
    def test_directory_store_surfaces_unreadable_documents(
        self, tmp_path, document, error, match
    ):
        """Only a missing document is a miss; an unreadable one is an error."""
        path = tmp_path / "pipe_bad.json"

        if document is None:
            path.mkdir()
        else:
            path.write_bytes(document)

        store = DirectoryStore(tmp_path)
        assert store.load("pipe_absent") is None

        with pytest.raises(error, match=match):
            store.load("pipe_bad")

    def test_directory_store_reads_ids_as_written(self, tmp_path):
        """Ids are not rewritten, so a hyphen resolves and café and cafè differ."""
        names = ["pipe_my-flow", "pipe_café", "pipe_cafè"]

        for position, name in enumerate(names):
            document = {"nodes": [{"id": f"n{position}", "name": "forever"}]}
            (tmp_path / f"{name}.json").write_text(json.dumps(document), "utf-8")

        resolver = _document_resolver(tmp_path)
        lookups = ["pipe:my-flow", "pipe_café", "pipe_cafè"]
        flows = [resolver.load_workflow(name) for name in lookups]
        assert [next(iter(flow.module_nodes)) for flow in flows] == ["n0", "n1", "n2"]
        assert next(iter(resolver.require("pipe:my-flow")())) == {"forever": True}

    @pytest.mark.parametrize("name", UNSAFE_DOCUMENT_NAMES)
    def test_a_name_that_is_not_a_file_name_is_a_miss(self, tmp_path, name):
        directory = tmp_path / "store"
        (directory / "pipe_a").mkdir(parents=True)
        document = json.dumps({"nodes": [{"name": "forever"}]})

        for path in [tmp_path, directory, directory / "pipe_a"]:
            (path / "x.json").write_text(document, "utf-8")

        assert DirectoryStore(directory).load(name) is None

        with pytest.raises(UnsupportedWorkflowError, match="no store supplies"):
            _document_resolver(directory).require(name)


class TestCompositeStore:
    def test_first_hit_wins(self):
        store = CompositeStore(
            MappingStore({"pipe_x": tokenizer_module}),
            MappingStore({"pipe_x": regex_module}),
            PackageStore("tests.pyworkflows"),
        )
        assert store.load("pipe_x") is tokenizer_module
        assert store.load("pipe_x") is not regex_module
        assert store.load("absent") is None


_LEAF_SWAPS = [
    pytest.param(hash_module, itembuilder_module, [{"x": 1}], id="becomes-a-source"),
    pytest.param(itembuilder_module, hash_module, None, id="becomes-a-transformer"),
]


class TestResolvedWorkflow:
    workflows = TESTS_DIR / "workflows"

    @pytest.mark.parametrize(("first", "then", "expected"), _LEAF_SWAPS)
    def test_a_warm_stored_workflow_follows_its_replaced_module(
        self, tmp_path, monkeypatch, first, then, expected
    ):
        conf = {"attrs": [{"key": "x", "value": 1}]}
        document = {"nodes": [{"id": "a", "name": "leaf", "conf": conf}]}
        (tmp_path / "pipe_demo.json").write_text(json.dumps(document), "utf-8")

        with temporary_registrations():
            register_module(ModuleDefinition(name="leaf", sync_pipe=first.pipe))
            register_workflow_store(directory=tmp_path, replace=True)
            describe_module("pipe:demo")
            definition = ModuleDefinition(name="leaf", sync_pipe=then.pipe)
            register_module(definition, replace=True)

            if expected is None:
                with pytest.raises(InvalidPipelineError, match="seed"):
                    list(Pipeline.from_module("pipe:demo"))
            else:
                assert list(Pipeline.from_module("pipe:demo")) == expected

            subtype = "transformer" if expected is None else "source"
            loaded = workflow_resolver.load("pipe_demo")
            described = describe_module("pipe:demo")
            assert loaded is not None
            assert described is not None
            described_pipe = described.get_pipe()
            assert described_pipe is not None
            assert loaded.pipe.subtype == subtype
            assert described_pipe.subtype == subtype
            warm = dispatcher.require("pipe_demo")
            planned = Mock(wraps=ExecutionPlan.from_workflow)
            monkeypatch.setattr(ExecutionPlan, "from_workflow", planned)
            assert dispatcher.require("pipe_demo") is warm
            planned.assert_not_called()

    def test_document_loads_once_with_both_interfaces(self, monkeypatch):
        """A second lookup reuses the resolved workflow without rereading its file."""
        resolver = _document_resolver(self.workflows)
        read, loads = DirectoryStore.load, []

        def counting(self, name):
            loads.append(name)
            return read(self, name)

        monkeypatch.setattr(DirectoryStore, "load", counting)
        module = resolver.load("pipe_gigs")

        assert module is not None
        assert callable(module.pipe)
        assert callable(module.async_pipe)
        assert resolver.load("pipe_gigs") is module
        assert resolver.require_interfaces("pipe_gigs") == {"pipe", "async_pipe"}
        assert loads == ["pipe_gigs"]

    def test_a_warm_plan_build_rereads_no_stored_document(self, monkeypatch, tmp_path):
        """A planned dependency's own dependencies come from its resolved workflow."""
        documents: dict[str, list[str | dict[str, str]]] = {
            "pipe_a": ["pipe_b"],
            "pipe_b": ["hash"],
        }
        resolver = _stored_resolver(documents, tmp_path)
        resolver_dispatcher = ResolverDispatcher(module_registry, resolver)
        flow = module_workflow("pipe_a")
        build_workflow_pipes(flow, resolver_dispatcher)
        read, loads = DirectoryStore.load, []

        def counting(self, name):
            loads.append(name)
            return read(self, name)

        monkeypatch.setattr(DirectoryStore, "load", counting)
        build_workflow_pipes(flow, resolver_dispatcher)

        assert loads == []

    def test_reset_forgets_resolved_documents(self):
        resolver = _document_resolver(self.workflows)
        assert resolver.load("pipe_gigs") is not None

        resolver.reset()
        assert resolver.load("pipe_gigs") is None

    def test_replacing_documents_reloads_them(self, tmp_path):
        source = self.workflows / "pipe_gigs.json"
        (tmp_path / "pipe_gigs.json").write_bytes(source.read_bytes())
        resolver = _document_resolver(self.workflows)
        first = resolver.load("pipe_gigs")

        resolver.register(document_store=DirectoryStore(tmp_path), replace=True)
        second = resolver.load("pipe_gigs")

        assert second is not None
        assert second is not first

    def test_document_exposes_both_interfaces(self, tmp_path):
        register_documents(tmp_path)
        interfaces = dispatcher.require_interfaces("pipe_exclaim")
        assert interfaces == frozenset({"pipe", "async_pipe"})

    def test_document_describes_dependencies(self, tmp_path):
        register_documents(tmp_path)
        definition = describe_module("pipe_exclaim")
        assert definition is not None
        assert definition.dependencies == ("strconcat",)

    def test_registering_a_dispatcher_rebuilds_documents(self):
        resolver = _document_resolver(self.workflows)
        first = resolver.load("pipe_gigs")

        resolver.register_dispatcher(dispatcher)
        second = resolver.load("pipe_gigs")

        assert second is not None
        assert second is not first

    def test_malformed_document_raises_invalid_pipeline(self, tmp_path):
        (tmp_path / "pipe_bad.json").write_text("{bad")
        resolver = _document_resolver(tmp_path)

        with pytest.raises(InvalidPipelineError, match="malformed"):
            resolver.require("pipe_bad")

    def test_document_without_dispatcher_raises(self):
        resolver = WorkflowResolver(document_store=DirectoryStore(self.workflows))

        with pytest.raises(UnsupportedWorkflowError, match="no dispatcher"):
            resolver.load("pipe_gigs")


class TestTargetRegistry:
    def test_entry_point_loads_a_target_class(self) -> None:
        ep = EntryPoint("file", "riko.definitions._targets:FileTarget", "riko.targets")
        assert TargetRegistry()._load(ep) is FileTarget

    def test_entry_point_must_load_a_target_class(self) -> None:
        ep = EntryPoint("bogus", "builtins:len", "riko.targets")

        with pytest.raises(TypeError, match="must load a target class"):
            TargetRegistry()._load(ep)

    def test_entry_point_key_must_match_the_backend(self, monkeypatch) -> None:
        ep = EntryPoint("s3", "riko.definitions._targets:FileTarget", "riko.targets")
        monkeypatch.setattr("riko.runtime._registry.entry_points", lambda group: [ep])

        with pytest.raises(ValueError, match="'s3' declares a target named 'file'"):
            TargetRegistry()._load_entry_point("s3")
