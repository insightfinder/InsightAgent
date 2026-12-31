from __future__ import annotations

from functools import lru_cache

import tiktoken

ENCODING_NAME = "o200k_base"


@lru_cache(maxsize=1)
def _encoding() -> tiktoken.Encoding:
    return tiktoken.get_encoding(ENCODING_NAME)


def count_tokens(text: str) -> int:
    """Estimate the tokens of a text. Models from other vendors count differently."""
    return len(_encoding().encode(text, disallowed_special=())) if text else 0
