"""Script equivalence for configured commands; never rewrites stored messages or URLs."""
from functools import lru_cache
import unicodedata

from opencc import OpenCC


def addressed_command(token, username):
    """Return the slash command, an empty string for prose, or None for another bot."""
    if not token.startswith("/"):
        return ""
    command, suffix, target = token.partition("@")
    if suffix and target.casefold() != (username or "").casefold():
        return None
    return command.lower()


@lru_cache(maxsize=1)
def converter():
    return OpenCC("t2s")


def normalized_command(value):
    return converter().convert(unicodedata.normalize("NFKC", value).strip().casefold())
