"""Keeps finished and running calls on this computer, one small file per call."""

import json
import logging
import os
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .calls import Call, Outcome

log = logging.getLogger(__name__)
_CALL_ID = re.compile(r"[0-9a-f]{32}")


class Archive:
    """Call files are plain JSON, so the owner can read, copy or delete them without SafeRing."""

    def __init__(self, folder: Path, keep_days: int) -> None:
        self.folder = folder
        self.keep_days = keep_days
        folder.mkdir(parents=True, exist_ok=True)

    def save(self, call: Call) -> None:
        path = self._path(call.id)
        unfinished = path.with_suffix(".tmp")
        try:
            unfinished.write_text(json.dumps(call.to_record(), ensure_ascii=False), "utf8")
            # A crash while writing must not damage the last good copy.
            os.replace(unfinished, path)
        except OSError as error:
            # A full disk must never end a live call.
            log.error("Could not save a call: %s", type(error).__name__)

    def load(self) -> list[Call]:
        """Return the saved calls, oldest first, and delete the ones that are too old."""
        oldest = datetime.now(UTC) - timedelta(days=self.keep_days)
        calls = []
        for path in self.folder.glob("*.json"):
            if not _CALL_ID.fullmatch(path.stem):
                continue
            try:
                call = Call.from_record(json.loads(path.read_text("utf8")))
            except (OSError, ValueError, KeyError, TypeError) as error:
                log.warning("Skipped a call file that can't be read: %s", type(error).__name__)
                continue
            if call.started_at < oldest:
                self.delete(call.id)
                continue
            if call.outcome is None:
                # SafeRing stopped in the middle of this call.
                call.outcome = Outcome.FAILED
                call.ended_at = call.turns[-1].at if call.turns else call.started_at
                self.save(call)
            calls.append(call)
        return sorted(calls, key=lambda call: call.started_at)

    def delete(self, call_id: str) -> None:
        self._path(call_id).unlink(missing_ok=True)

    def _path(self, call_id: str) -> Path:
        if not _CALL_ID.fullmatch(call_id):
            raise ValueError("Not a call id")
        return self.folder / f"{call_id}.json"
