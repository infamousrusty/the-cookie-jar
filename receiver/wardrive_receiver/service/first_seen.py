"""First-seen device events, for the bridge to publish to Home Assistant.

Off unless the owner turns it on (``[events] first_seen``). When on, each
accepted upload asks the index which of its devices it has not seen before
(the indexed lookup of review finding S2) and turns each into a small,
pseudonymous event:

- **No identifier, network name or position.** The device is named by an
  HMAC of its address under a key that never leaves this data directory
  (``events.derive_device_key``, review finding S4), so the same device has
  the same key on this install and an unrelated one anywhere else. The node
  that uploaded is not named either.
- **Bounded.** At most ``max_per_upload`` events per upload and
  :data:`MAX_PENDING` waiting; the rest are counted, not kept, and the count
  is handed on so Home Assistant can say that more were seen than shown.
- **Held in memory only.** Events wait here until the bridge takes them
  (:meth:`FirstSeenEvents.take`), and a restart drops whatever is waiting.
  Nothing new is written to disk but the key. Home Assistant's recorder keeps
  what it is given for its own retention, which this service does not
  control: that is why the option is off by default and its text says so.

An upload found during archive recovery at start produces no events: it was
received before this run, and announcing it as "new" now would be wrong
about when.
"""

from __future__ import annotations

import logging
import re
import secrets
import threading
from collections import deque
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from ..events import build_device_event_payload
from .state import StateError, read_json, write_json_atomic

_LOGGER = logging.getLogger(__name__)

KEY_FILE = "first_seen_key.json"
_KEY = re.compile(r"[0-9a-f]{64}")
# Events waiting for the bridge. The bridge takes them every poll (a minute at
# most), so this only fills while it is away.
MAX_PENDING = 500
# The most events one take hands over; the bridge asks again while more wait.
TAKE_LIMIT = 50
DEFAULT_MAX_PER_UPLOAD = 20


def load_or_create_key(data_dir: Path) -> bytes:
    """The install's event key: 32 random bytes, created on first use.

    Kept in an owner-only JSON file beside the token registry. A file that
    exists but is not a key is an error, never replaced: a new key would give
    every device a new pseudonym and break any automation that matched one.
    Blocking: call from a worker thread.
    """
    path = data_dir / KEY_FILE
    saved = read_json(path)
    if saved is None:
        key = secrets.token_bytes(32)
        write_json_atomic(path, {"key": key.hex()})
        _LOGGER.info("first-seen events: created this install's device key")
        return key
    value = saved.get("key") if isinstance(saved, dict) else None
    if not isinstance(value, str) or not _KEY.fullmatch(value):
        raise StateError(f"{KEY_FILE} does not hold a key; move it aside to make a new one")
    return bytes.fromhex(value)


class FirstSeenEvents:
    """The events waiting for the bridge. Safe to use from any thread.

    :meth:`add` runs on the receiver's worker thread, inside the accept lock;
    :meth:`take` runs on the event loop.
    """

    def __init__(self, key: bytes, *, max_per_upload: int = DEFAULT_MAX_PER_UPLOAD) -> None:
        if len(key) < 16:
            raise ValueError("the device key must be at least 16 bytes")
        self._key = key
        self._max_per_upload = max_per_upload
        self._pending: deque[dict[str, Any]] = deque()
        self._omitted = 0
        self._lock = threading.Lock()

    @property
    def max_per_upload(self) -> int:
        return self._max_per_upload

    def add(self, devices: Iterable[dict[str, Any]], more: int = 0) -> int:
        """Queue events for one upload's new devices. Return how many were kept.

        ``devices`` is what ``ingest_upload_sync(include_new_devices=True)``
        returns: it carries the address and the network name, which are used
        for the key and then dropped. ``more`` new ones are not among them.
        """
        named = [device for device in devices if device.get("mac")]
        events = [
            build_device_event_payload(device, device_key_secret=self._key)
            for device in named[: self._max_per_upload]
        ]
        with self._lock:
            kept = events[: max(0, MAX_PENDING - len(self._pending))]
            self._pending.extend(kept)
            self._omitted += len(named) + more - len(kept)
        return len(kept)

    def take(self, limit: int = TAKE_LIMIT) -> dict[str, Any]:
        """Hand over and forget up to ``limit`` events, and the omitted count.

        Taking is what delivery means here: the bridge is this socket's only
        client, and an event it has taken is not offered again.
        """
        with self._lock:
            count = min(limit, len(self._pending))
            events = [self._pending.popleft() for _ in range(count)]
            omitted, self._omitted = self._omitted, 0
            pending = len(self._pending)
        return {"events": events, "omitted": omitted, "pending": pending}
