r"""Read and write TOML text (``config.toml``) with a spec-compliant encoder.

The ``toml`` package's encoder loses backslashes in strings such as ``D:\xunlei``: the file it writes cannot be read
back. Writing goes through ``tomli_w``; reading through ``tomllib``, with two fallbacks for files written earlier:
the ``toml`` package's own reader, then a repair of the strings that encoder damaged.
"""

import datetime
import logging
import tomllib
from collections.abc import Mapping
from typing import Any

import toml
import tomli_w

logger = logging.getLogger(__name__)

# the escapes TOML 1.0 allows in basic strings
_ESCAPES = frozenset('btnfr"\\uU')
_SCALARS = (str, bool, int, float, datetime.date, datetime.time, datetime.datetime)


def _plain(value: Any) -> Any:
    """Turn a value into one tomli_w writes: None dropped, tuples as lists, other types as text."""
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items() if item is not None}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value if item is not None]
    if isinstance(value, _SCALARS):
        return value
    return str(value)


def dumps(data: Mapping[str, Any]) -> str:
    """Write a document as TOML text.

    Keys whose value is None are left out, at any depth; tuples become arrays, and values TOML has no type for
    (``pathlib.Path`` and the like) are written as their text.

    Args:
        data: The document's tables and keys.

    Returns:
        The TOML text; ``loads`` reads it back to the same values.
    """
    return tomli_w.dumps(_plain(data))


def _repair(text: str) -> str:
    """Escape the backslashes in basic strings that start no valid escape, as the ``toml`` encoder left them.

    Literal strings and comments are copied as they are.
    """
    out: list[str] = []
    i, size = 0, len(text)
    while i < size:
        char = text[i]
        if char == "#":
            end = text.find("\n", i)
            end = size if end < 0 else end
            out.append(text[i:end])
            i = end
        elif char == "'":
            quote = "'''" if text.startswith("'''", i) else "'"
            end = text.find(quote, i + len(quote))
            end = size if end < 0 else end + len(quote)
            out.append(text[i:end])
            i = end
        elif char == '"':
            quote = '"""' if text.startswith('"""', i) else '"'
            out.append(quote)
            i += len(quote)
            while i < size and not text.startswith(quote, i):
                char = text[i]
                if char == "\\":
                    following = text[i + 1] if i + 1 < size else ""
                    if following in _ESCAPES or (len(quote) == 3 and following.isspace()):
                        out.append(text[i : i + 2])
                        i += 2
                        continue
                    out.append("\\\\")
                elif char == "\n" and len(quote) == 1:
                    break
                else:
                    out.append(char)
                i += 1
            if text.startswith(quote, i):
                out.append(quote)
                i += len(quote)
        else:
            out.append(char)
            i += 1
    return "".join(out)


def loads(text: str) -> dict[str, Any]:
    """Read TOML text.

    Text ``tomllib`` rejects is read by the ``toml`` package's reader, then, failing that, once more by ``tomllib``
    after the repair of backslashes the ``toml`` encoder lost.

    Args:
        text: The TOML text.

    Returns:
        The document's tables and keys.

    Raises:
        tomllib.TOMLDecodeError: The text cannot be read, repaired or not (a ``ValueError``).
    """
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        original = error
    try:
        return toml.loads(text)
    except Exception:  # whatever the lenient reader raises on text it cannot read
        pass
    try:
        data = tomllib.loads(_repair(text))
    except tomllib.TOMLDecodeError:
        raise original from None
    logger.warning("Read TOML text with unescaped backslashes in strings by escaping them")
    return data
