"""Keys that always fit the column they are stored in.

Fingerprints are stored in VARCHAR(64) columns - `seen.fingerprint` is even a
primary key - and are built by gluing a workspace namespace onto something
else. Gluing is how the YC workspace stopped receiving alerts on 17 September
2026: a promotion's key was the namespace, "promo:", and an entity key that
already carried the namespace, 65 characters for a company called Perit. The
insert failed, the sweep for that workspace died on it, and every sweep after
retried the same row and died in the same place.

`fit` is the one place a key is made safe. A key that already fits is returned
untouched, so every existing fingerprint - the whole duplicate guard - keeps
meaning what it meant. A key that does not fit keeps a readable prefix and ends
in a digest of the whole thing, so it is still stable and still unique.
"""

from __future__ import annotations

import hashlib

LIMIT = 64
_DIGEST = 16


def fit(key: str, limit: int = LIMIT) -> str:
    """Return `key` unchanged if it fits in `limit` characters, else a stable,
    unique shortening of it that does."""
    if len(key) <= limit:
        return key
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:_DIGEST]
    return f"{key[: limit - _DIGEST - 1]}~{digest}"
