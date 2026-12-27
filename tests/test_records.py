import json
from datetime import UTC, datetime, timedelta

import pytest

from safering.calls import Call, CallStore, Outcome
from safering.records import Archive
from safering.risk import find_signals


def finished(caller="+910000000002", days_ago=0):
    call = Call(caller=caller, source="phone")
    call.started_at = datetime.now(UTC) - timedelta(days=days_ago)
    call.add_turn("caller", "Read me the OTP.")
    call.add_signals(find_signals("Read me the OTP."))
    call.finish(Outcome.SCAM_BLOCKED)
    return call


def test_a_saved_call_comes_back_the_same(tmp_path):
    call = finished()
    Archive(tmp_path, 30).save(call)
    [again] = Archive(tmp_path, 30).load()
    assert again.to_dict() == call.to_dict()


def test_secret_tokens_are_never_written(tmp_path):
    call = finished()
    Archive(tmp_path, 30).save(call)
    [path] = tmp_path.glob("*.json")
    assert call.token not in path.read_text("utf8")


def test_old_calls_are_deleted_and_damaged_files_are_skipped(tmp_path):
    archive = Archive(tmp_path, 30)
    archive.save(finished(days_ago=31))
    archive.save(kept := finished(days_ago=29))
    (tmp_path / ("a" * 32 + ".json")).write_text("{not json", "utf8")
    (tmp_path / "notes.json").write_text(json.dumps({"mine": True}), "utf8")
    assert [call.id for call in archive.load()] == [kept.id]
    # Files SafeRing can't read, or didn't make, are left alone.
    assert len(list(tmp_path.iterdir())) == 3


def test_a_full_disk_does_not_end_a_call(tmp_path, monkeypatch):
    monkeypatch.setattr("os.replace", lambda *_: (_ for _ in ()).throw(OSError("full")))
    store = CallStore(Archive(tmp_path, 30))
    call = store.add(Call(caller="+910000000002", source="phone"))
    call.add_turn("caller", "Hello")
    assert call.outcome is None


def test_only_call_ids_become_file_names(tmp_path):
    with pytest.raises(ValueError):
        Archive(tmp_path, 30).delete("../../secrets")
