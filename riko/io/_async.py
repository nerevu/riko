# vim: sw=4:ts=4:expandtab
"""
Asynchronous file and URL I/O helpers.

Examples:
    Basic usage::

        >>> from riko import async_url_open, get_path, run
        >>>
        >>> async def main():
        ...     async with async_url_open(get_path("spreadsheet.csv")) as f:
        ...         print(f.readline())
        >>>
        >>> run(main)
        Member,Name,...

"""

from __future__ import annotations

from codecs import getincrementaldecoder
from contextlib import asynccontextmanager
from io import BufferedIOBase, BytesIO, StringIO, TextIOBase, TextIOWrapper
from pathlib import Path
from shutil import rmtree
from tempfile import mkdtemp
from typing import TYPE_CHECKING, Literal, overload

from meza.fntools import chunk as _chunk
from typing_extensions import TypeIs

from riko.bado._backend import AsyncClient, NamedTemporaryFile, async_open
from riko.bado._backend import Path as AsyncPath
from riko.bado._util import asyncify
from riko.base._config import ENCODING, settings
from riko.base._logging import get_logger
from riko.base._paths import is_http_url, normalize_url
from riko.base._require_guards import as_timeout, require_timeout
from riko.types._io import resolve_user_agent

from ._sync import ext_from_content_type

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Generator, Iterable, Iterator, Mapping
    from contextlib import AbstractAsyncContextManager
    from logging import Logger

    from _typeshed import OpenBinaryMode, OpenTextMode

    from riko.bado._backend import HTTPXResponse
    from riko.types._enums import UserAgentLike
    from riko.types._io import PathLike
    from riko.types._scalars import AnyStr
    from riko.types._wrappers import AsyncFunc

    from ._filelike import IOFileLike

logger: Logger = get_logger(__name__)

type TextChunk = str | list[str]
type BinaryChunk = bytes | list[int]
type Chunk = TextChunk | BinaryChunk
type WriteContent = AnyStr | IOFileLike | Iterable[str] | Iterable[bytes]

_MODE_KINDS = frozenset("rwxa")
_MODE_DUPLEX = frozenset("bt")
_MODE_CHARS = _MODE_KINDS | _MODE_DUPLEX | {"+"}


def _is_open_mode(mode: str) -> TypeIs[OpenBinaryMode | OpenTextMode]:
    """Validates at runtime whether a string is a well-formed open-file mode."""
    return (
        _MODE_CHARS.issuperset(mode)
        and len(mode) == len(_MODE_CHARS.intersection(mode))
        and len(_MODE_KINDS.intersection(mode)) == 1
        and not _MODE_DUPLEX.issubset(mode)
    )


@overload
def chunk(
    content: str, chunksize: int | None = None, *args: int, **kwargs: int
) -> Iterator[list[str]]: ...
@overload
def chunk(
    content: TextIOBase, chunksize: int | None = None, *args: int, **kwargs: int
) -> Iterator[str]: ...
@overload
def chunk(
    content: bytes, chunksize: int | None = None, *args: int, **kwargs: int
) -> Iterator[list[int]]: ...
@overload
def chunk(
    content: BufferedIOBase, chunksize: int | None = None, *args: int, **kwargs: int
) -> Iterator[bytes]: ...
def chunk(
    content: AnyStr | IOFileLike,
    chunksize: int | None = None,
    *args: int,
    **kwargs: int,
) -> Iterator[Chunk]:
    """
    Splits content into chunks by delegating to :func:`meza.fntools.chunk`.

    A typed wrapper that narrows meza's untyped return for the write path.
    A ``chunksize`` of ``None`` yields the whole content as one chunk.

    Args:
        content: The source data to split.
        args: Extra positional arguments forwarded to meza.

    Keyword Args:
        chunksize: The number of units per chunk, or ``None`` for a single chunk.
        kwargs: Extra keyword arguments forwarded to meza.

    Yields:
        Each chunk; a bare ``str``/``bytes`` for a file-like source (read via
        ``.read``), or a ``list`` of characters or ints for a ``str``/``bytes``
        source.

    Examples:
        >>> list(chunk("abcdef", 3))
        [['a', 'b', 'c'], ['d', 'e', 'f']]
        >>> list(chunk(b"abcdef", 3))
        [[97, 98, 99], [100, 101, 102]]

    """
    return _chunk(content, chunksize, *args, **kwargs)


@overload
def _chunk_content(
    content: str | StringIO | Iterable[str], chunksize: int | None = None
) -> Iterator[str]: ...
@overload
def _chunk_content(
    content: bytes | BytesIO | Iterable[bytes], chunksize: int | None = None
) -> Iterator[bytes]: ...
def _chunk_content(
    content: WriteContent, chunksize: int | None = None
) -> Iterator[AnyStr]:
    """
    Splits content into whole ``str`` or ``bytes`` chunks.

    Args:
        content: The source data to split.

    Keyword Args:
        chunksize: The number of units per chunk, or ``None`` for a single chunk.

    Yields:
        Each chunk as a ``str`` for a text source or ``bytes`` for a binary one.

    Examples:
        >>> list(_chunk_content("abcdef", 3))
        ['abc', 'def']
        >>> list(_chunk_content(b"abcdef", 3))
        [b'abc', b'def']
        >>> list(_chunk_content(iter(["ab", "cd"])))
        ['ab', 'cd']

    """
    if isinstance(content, str):
        for raw in chunk(content, chunksize):
            yield "".join(raw)
    elif isinstance(content, TextIOBase):
        yield from chunk(content, chunksize)
    elif isinstance(content, bytes):
        for raw in chunk(content, chunksize):
            yield bytes(raw)
    elif isinstance(content, BufferedIOBase):
        yield from chunk(content, chunksize)
    else:
        yield from content


def _gen_normalized_chunks(
    chunks: Iterable[AnyStr], binary: bool, encoding: str
) -> Iterator[AnyStr]:
    """
    Normalizes chunks into ``str`` or ``bytes`` for writing.

    Examples:
        >>> list(_gen_normalized_chunks([b"h\\xc3", b"\\xa9"], False, "utf-8"))
        ['h', 'é', '']

    """
    decoder = getincrementaldecoder(encoding)()

    for raw in chunks:
        if isinstance(raw, str):
            yield raw.encode(encoding) if binary else raw
        else:
            yield raw if binary else decoder.decode(raw)

    if not binary:
        yield decoder.decode(b"", final=True)


class NamedTextIOWrapper(TextIOWrapper):
    """
    A text stream that carries a settable filename and content type.

    Wraps an in-memory buffer so a URL read presents like an opened file:
    ``name`` is assignable (the base ``TextIOWrapper.name`` is read-only) and
    ``ext`` is derived from the recorded ``content_type``.
    """

    _name: str = ""
    content_type: str | None = None

    @property
    def name(self) -> str:
        """The stream's filename or source URL."""
        return self._name

    @name.setter
    def name(self, value: str) -> None:
        self._name = value

    @property
    def ext(self) -> str | None:
        """The file extension inferred from ``content_type``, if any."""
        return ext_from_content_type(self.content_type)


async def async_get(
    url: str,
    *,
    params: Mapping[str, str] | None = None,
    timeout: float = settings.fetch_timeout,
    user_agent: UserAgentLike | None = None,
) -> HTTPXResponse:
    """
    Fetches ``url`` via httpx and follows redirects.

    Args:
        url: The address to fetch.

    Keyword Args:
        params: Query parameters added to ``url``.

        timeout: Seconds to wait before giving up (default: ``RIKO_FETCH_TIMEOUT``,
            30 seconds). ``inf`` waits forever.

        user_agent: The HTTP ``User-Agent`` to send. A ``UserAgent`` member selects an
            agent of that kind (default: "riko/<version>").

    Returns:
        The final response after any redirects.

    Raises:
        ValueError: If ``timeout`` is 0, negative, or NaN.

        httpx.HTTPStatusError: If the final response reports a client or server error (a
            4xx or 5xx status).

    """
    _timeout = as_timeout(require_timeout(timeout))
    headers = {"User-Agent": resolve_user_agent(user_agent)}

    async with AsyncClient(follow_redirects=True, headers=headers) as client:
        response = await client.get(url, params=params, timeout=_timeout)
        response.raise_for_status()

    return response


@overload
async def async_read(
    url: str, binary: Literal[True], encoding: str | None = ...
) -> bytes: ...
@overload
async def async_read(
    url: str, binary: Literal[False] = ..., encoding: str | None = ...
) -> str: ...
async def async_read(
    url: str, binary: bool = False, encoding: str | None = None
) -> bytes | str:
    """Reads a local ``file://`` path as bytes or text."""
    path = AsyncPath(url.replace("file://", ""))
    return await (path.read_bytes() if binary else path.read_text(encoding))


async def async_json(response: HTTPXResponse) -> dict[str, object]:  # noqa: RUF029 (async by contract)
    """Parses the JSON body of ``response``."""
    return response.json()


async def _read_bytes(
    url: str, timeout: float, user_agent: UserAgentLike | None = None
) -> tuple[bytes, str, str | None]:
    """
    Reads a resource as raw bytes over HTTP or from the local filesystem.

    Args:
        url: An ``http(s)`` URL or a local path, optionally ``file://``-prefixed.
        timeout: The HTTP request timeout in seconds (ignored for local reads).

    Keyword Args:
        user_agent: The HTTP ``User-Agent`` to send (ignored for local reads).

    Returns:
        The content bytes, a name (the URL for HTTP, the ``file://``-stripped
        path locally), and the content type (populated only for HTTP).

    """
    if is_http_url(url):
        response = await async_get(url, timeout=timeout, user_agent=user_agent)
        content_type = response.headers.get("content-type")
        result = (response.content, url, content_type)
    else:
        response = await async_read(url, binary=True)
        result = (response, url.replace("file://", ""), None)

    return result


class _AsyncURLStream[T: BytesIO | NamedTextIOWrapper]:
    """
    An awaitable, async-context-manager handle over a lazily opened buffer.

    ``await``-ing it returns the opened buffer (the caller then closes it), while
    ``async with`` yields the buffer and closes it on exit. Both paths open a fresh
    buffer. The handle is reusable, but not reentrant: entering it before the previous
    ``async with`` exits raises ``RuntimeError``.
    """

    def __init__(self, opener: AsyncFunc[T]) -> None:
        self._open = opener
        self._stream: BytesIO | NamedTextIOWrapper | None = None
        self._entered = False

    def __await__(self) -> Generator[object, None, T]:
        return self._open().__await__()

    async def __aenter__(self) -> T:
        if self._entered:
            raise RuntimeError("an async_url_open handle is not reentrant")

        self._entered = True

        try:
            opened = await self._open()
        except BaseException:
            self._entered = False
            raise

        self._stream = opened
        return opened

    async def __aexit__(self, *_: object) -> bool:
        if self._stream is not None:
            self._stream.close()
            self._stream = None

        self._entered = False
        return False


@overload
def async_url_open(
    url: str,
    timeout: float = ...,
    encoding: str = ...,
    *,
    binary: Literal[True],
    user_agent: UserAgentLike | None = None,
    **_: object,
) -> _AsyncURLStream[BytesIO]: ...
@overload
def async_url_open(
    url: str,
    timeout: float = ...,
    encoding: str = ...,
    binary: Literal[False] = ...,
    *,
    user_agent: UserAgentLike | None = None,
    **_: object,
) -> _AsyncURLStream[NamedTextIOWrapper]: ...
def async_url_open(
    url: str,
    timeout: float = settings.fetch_timeout,
    encoding: str = ENCODING,
    binary: bool = False,
    *,
    user_agent: UserAgentLike | None = None,
    **_: object,
) -> _AsyncURLStream[BytesIO | NamedTextIOWrapper]:
    """
    Opens a URL or local file as an in-memory, buffered file object.

    The whole body is read into memory up front, in a single ``await``. The returned
    handle wraps a *buffered* copy, not an incremental network read. There is no
    read-time backpressure. Only downstream parsing stays lazy.

    The handle may be ``await``-ed for the buffer (the caller then closes it) or used
    with ``async with`` to auto-close it on exit. Use ``async with`` only when the
    buffer is consumed inside the block. When returning a lazy iterator that outlives
    the block, keep the ``await`` form and release the handle on iteration end with
    :class:`riko.ext.auto_close`. Use its async twin :class:`riko.ext.aauto_close` for
    an async-closable handle (an ``async with`` would close it before the caller ever
    reads it).

    Args:
        url: An ``http(s)`` URL or a local path.

    Keyword Args:
        timeout: The HTTP request timeout in seconds (default: ``RIKO_FETCH_TIMEOUT``,
            30 seconds). ``inf`` waits forever; ``0`` raises ``ValueError``.

        encoding: The text decoding used when ``binary`` is False.

        binary: Whether to return raw bytes rather than decoded text.

        user_agent: The HTTP ``User-Agent`` to send. A ``UserAgent`` member selects an
            agent of that kind (default: "riko/<version>").

    Returns:
        A handle whose buffer is a ``BytesIO`` when ``binary`` is True, else a
        ``NamedTextIOWrapper`` carrying the source name and content type.

    Raises:
        TypeError: If ``url`` is empty.
        RuntimeError: For a handle re-entered before the previous ``async with`` exits.
        FileNotFoundError: If ``url`` is a local path that does not exist.

        httpx.HTTPStatusError: If the response reports a client or server error (4xx or
            5xx status).

    Examples:
        >>> from riko import get_path, run
        >>>
        >>> url = get_path("spreadsheet.csv")
        >>>
        >>> async def main():
        ...     async with async_url_open(url) as f:
        ...         print(f.readline())
        >>>
        >>> run(main)
        Member,Name,...

    """
    if not url:
        raise TypeError("a url is required")

    async def opener() -> BytesIO | NamedTextIOWrapper:
        data, name, content_type = await _read_bytes(url, timeout, user_agent)

        if binary:
            f: BytesIO | NamedTextIOWrapper = BytesIO(data)
        else:
            f = NamedTextIOWrapper(BytesIO(data), encoding=encoding)
            f.name = name
            f.content_type = content_type

        return f

    return _AsyncURLStream(opener)


async def async_url_read(
    url: str,
    timeout: float = settings.fetch_timeout,
    encoding: str = ENCODING,
    *,
    user_agent: UserAgentLike | None = None,
    **_: object,
) -> str:
    """
    Reads a URL or local file in full.

    Args:
        url: An ``http(s)`` URL or a local path; resolved to an absolute path.

    Keyword Args:
        timeout: The HTTP request timeout in seconds (default: ``RIKO_FETCH_TIMEOUT``,
            30 seconds). ``inf`` waits forever; ``0`` raises ``ValueError``.

        encoding: The text decoding used for local reads.

        user_agent: The HTTP ``User-Agent`` to send. A ``UserAgent`` member selects an
            agent of that kind (default: "riko/<version>").

    Returns:
        The full resource contents as text.

    Raises:
        TypeError: If ``url`` is empty.
        FileNotFoundError: If ``url`` is a local path that does not exist.

        httpx.HTTPStatusError: If the response reports a client or server error (4xx or
            5xx status).

    Examples:
        >>> from riko import get_path, run
        >>>
        >>> run(async_url_read, get_path("spreadsheet.csv"))[:6]
        'Member'

    """
    if not url:
        raise TypeError("a url is required")

    url = normalize_url(url, offline=True)

    if is_http_url(url):
        response = await async_get(url, timeout=timeout, user_agent=user_agent)
        content = response.text
    else:
        content = await async_read(url, encoding=encoding)

    return content


async def async_write(
    dest: PathLike,
    content: WriteContent,
    mode: str = "wb+",
    encoding: str = ENCODING,
    chunksize: int | None = None,
    **_: object,
) -> int:
    """
    Asynchronously writes content to a file.

    Args:
        dest: The destination path.
        content: The data to write.

    Keyword Args:
        mode: The file mode; a ``"b"`` in it selects binary I/O.
        encoding: The text encoding used when ``mode`` is not binary.
        chunksize: The units to write per ``content`` chunk, or ``None`` for a single
            chunk (ignored for content that isn't a ``str``, ``bytes``, or file-like
            object).

    Returns:
        The number of units (bytes or characters) written.

    Examples:
        >>> from io import StringIO
        >>> from riko import run
        >>>
        >>> async def main():
        ...     async with async_get_temp_file() as fp:
        ...         await async_write(fp.name, StringIO("Hello World"))
        ...
        ...         with open(fp.name, mode="rb") as f:
        ...             print(f.read())
        >>>
        >>> run(main)
        b'Hello World'

    """
    if not _is_open_mode(mode):
        raise ValueError(f"the file mode {mode!r} is invalid")

    progress = 0
    binary = "b" in mode
    open_encoding = None if binary else encoding
    opener = async_open(dest, mode, encoding=open_encoding)

    async with await opener as f:
        chunks = _chunk_content(content, chunksize)

        for normalized in _gen_normalized_chunks(chunks, binary, encoding):
            await f.write(normalized)  # pyright: ignore[reportArgumentType]
            progress += len(normalized)

    return progress


def async_get_temp_file() -> NamedTemporaryFile[bytes]:
    """
    Creates an auto-deleting named temporary file for async use.

    A plain ``def`` (not a coroutine) returning anyio's async context manager.
    ``async with`` needs no ``await`` on the call itself.

    Returns:
        An anyio ``NamedTemporaryFile`` context manager over a binary temp file
        that is removed when the context exits.

    Examples:
        >>> from riko import run
        >>>
        >>> async def main():
        ...     async with async_get_temp_file() as f:
        ...         await f.write(b"hi")
        ...         print(f.name is not None)
        >>>
        >>> run(main)
        True

    """
    return NamedTemporaryFile(delete=True, delete_on_close=False)


@asynccontextmanager
async def _gen_temp_path(filename: str, delete: bool) -> AsyncGenerator[Path]:
    """Generates an unoccupied path in a fresh directory that is removed on exit."""
    tmpdir = Path(await asyncify(mkdtemp))

    try:
        yield tmpdir / filename
    finally:
        if delete:
            await asyncify(rmtree, tmpdir, ignore_errors=True)


def async_get_temp_path(
    filename: str = "tmp", *, delete: bool = True
) -> AbstractAsyncContextManager[Path]:
    """
    Gets a temporary path in a fresh directory.

    The path and its directory are removed when exiting the async context manager.

    Keyword Args:
        filename: The path's file name, e.g. ``"items.csv"`` (default: "tmp").
        delete: Whether the context's exit removes the path (default: True).

    Returns:
        An async context manager for the unoccupied temporary path.

    Examples:
        >>> from io import StringIO
        >>> from riko import run
        >>>
        >>> async def main():
        ...     async with async_get_temp_path("greeting.txt") as temp_path:
        ...         print(temp_path.exists())
        ...         await async_write(temp_path, StringIO("hi"), mode="w")
        ...         print(temp_path.read_text())
        ...
        ...     print(temp_path.exists())
        >>>
        >>> run(main)
        False
        hi
        False

    """
    return _gen_temp_path(filename, delete)
