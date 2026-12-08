"""Generic registry for runtime, entry-point, and built-in named entries."""

from __future__ import annotations

from contextlib import contextmanager
from functools import cached_property
from importlib.metadata import EntryPoint, entry_points
from itertools import repeat
from typing import TYPE_CHECKING, ClassVar, overload

from riko.base._iterutils import sort_stably

if TYPE_CHECKING:
    from collections.abc import Generator

_UNKNOWN_PLUGIN = "an unknown plugin"


@overload
def _get_dist_name(ep: EntryPoint, default: str) -> str: ...
@overload
def _get_dist_name(ep: EntryPoint, default: None = None) -> str | None: ...
def _get_dist_name(ep: EntryPoint, default: str | None = None) -> str | None:
    """Gets the name of the distribution declaring an entry point."""
    return default if ep.dist is None else ep.dist.name


def _get_declaration(ep: EntryPoint) -> tuple[str, str | None]:
    """Gets the target and distribution that declare an entry point."""
    return ep.value, _get_dist_name(ep)


class Registry[T]:
    """
    A three-tier name registry with a hybrid lifetime.

    Precedence is runtime registration, then entry point, then built-in. Subclasses
    provide the entry-point group, a ``label`` for messages, the built-in names, and how
    to turn a loaded entry point into a concrete entry.

    """

    entry_point_group: ClassVar[str]
    label: ClassVar[str]
    builtin_names: ClassVar[frozenset[str]]

    def __init__(self) -> None:
        self._runtime: dict[str, T] = {}
        self._loaded: dict[str, T] = {}
        self._generation = 0

    def _key(self, entry: T) -> str:
        msg = f"{type(self).__name__}._key must derive a registry key for {entry!r}"
        raise NotImplementedError(msg)

    def _load(self, ep: EntryPoint) -> T:
        msg = f"{type(self).__name__}._load must handle entry point {ep.name!r}"
        raise NotImplementedError(msg)

    @cached_property
    def _scanned(self) -> tuple[EntryPoint, ...]:
        """Loads the group's entry points once per discovery cache."""
        return tuple(entry_points(group=self.entry_point_group))

    @cached_property
    def _entry_points(self) -> dict[str, EntryPoint]:
        """Maps each entry-point name to the first entry point declaring it."""
        found: dict[str, EntryPoint] = {}

        for ep in self._scanned:
            found.setdefault(ep.name, ep)

        return found

    @cached_property
    def _collisions(self) -> dict[str, list[EntryPoint]]:
        """Groups the distinct entry points that share one name."""
        grouped: dict[str, list[EntryPoint]] = {}

        for ep in self._scanned:
            known = self._entry_points[ep.name]

            if _get_declaration(known) != _get_declaration(ep):
                grouped.setdefault(ep.name, [known]).append(ep)

        return grouped

    def _load_entry_point(self, name: str) -> T | None:
        """
        Loads the entry-point tier's entry for ``name``, if one declares it.

        Every caller gets the same entry. Threads racing on a first load may each run
        the entry point, but only the first result is kept. Loading one must not have
        side effects.

        Raises:
            ValueError: If more than one plugin declares ``name``, or the loaded entry
                is keyed by another name.

        """
        ep = self._entry_points.get(name)

        if name not in self._loaded and ep is not None:
            if (collisions := self._collisions.get(name)) is not None:
                dists = set(map(_get_dist_name, collisions, repeat(_UNKNOWN_PLUGIN)))
                msg = f"{self.label} entry point {name!r} is declared by more than one "
                raise ValueError(msg + f"plugin ({', '.join(sorted(dists))}); keep one")

            loaded = self._load(ep)

            if (key := self._key(loaded)) != name:
                msg = f"entry point {name!r} declares a {self.label} named {key!r}; "
                raise ValueError(msg + "the two must match")

            self._loaded.setdefault(name, loaded)

        return self._loaded.get(name)

    def _load_entry(self, name: str) -> T | None:
        """Loads the runtime entry for ``name``, else its entry-point entry."""
        entry = self._runtime.get(name)
        return self._load_entry_point(name) if entry is None else entry

    def register(self, entry: T, *, replace: bool = False) -> None:
        """
        Adds a self-keying entry to the runtime tier without shadowing existing names.

        The registry key is derived from ``entry`` by ``_key``, so an entry carries
        its own identity rather than being registered under a separate name.

        Args:
            entry: The self-keying entry to register.

        Keyword Args:
            replace: Whether the entry may replace an existing runtime registration,
                or shadow an entry-point or built-in entry.

        Raises:
            ValueError: If ``entry`` has no derivable key, or its key is already
                registered or names an entry-point or built-in entry and ``replace``
                is False.

        """
        if not (name := self._key(entry)):
            raise ValueError(f"a runtime-registered {self.label} needs a name")

        if replace:
            tier = None
        elif name in self._runtime:
            raise ValueError(f"{self.label} {name!r} is already registered")
        elif name in self._entry_points:
            tier = "an entry-point"
        elif name in self.builtin_names:
            tier = "a built-in"
        else:
            tier = None

        if tier is not None:
            msg = f"{self.label} {name!r} shadows {tier} {self.label}; "
            raise ValueError(msg + "pass replace=True to override it")

        self._runtime[name] = entry
        self._generation += 1

    @property
    def generation(self) -> int:
        """Counts the changes to the runtime registrations, so caches can tell."""
        return self._generation

    @property
    def registered_names(self) -> tuple[str, ...]:
        """The sorted runtime-registered names."""
        return sort_stably(self._runtime)

    @property
    def discovered_names(self) -> tuple[str, ...]:
        """
        The sorted runtime-registered and entry-point names.

        Excludes built-ins since they are enumerated separately.

        """
        return sort_stably({*self._runtime, *self._entry_points})

    @contextmanager
    def restoring(self) -> Generator[None]:
        """Restores the runtime registrations held on entry when the block exits."""
        saved = dict(self._runtime)

        try:
            yield
        finally:
            self._runtime.clear()
            self._runtime.update(saved)
            self._generation += 1

    def reset(self) -> None:
        """Drops runtime registrations and the entry-point discovery cache."""
        self._runtime.clear()
        self._loaded.clear()
        self._generation += 1

        for cached in ("_scanned", "_entry_points", "_collisions"):
            self.__dict__.pop(cached, None)


__all__ = ["Registry"]
