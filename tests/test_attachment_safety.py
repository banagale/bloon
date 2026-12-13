"""Attachment safety: dedup verification, GC serialization and --move disposal."""

import json
import os
import sqlite3
from pathlib import Path

import pytest
from click.testing import CliRunner

import bloon.cli.attachments as attachments_module
import bloon.db as db_module
from bloon.cli import main
from bloon.db import (
    ATTACHMENT_COMPRESSION_THRESHOLD,
    ATTACHMENT_THRESHOLD,
    _compress_attachment_content,
    add_attachment_from_bytes,
    compute_bytes_hash,
    create_project,
    create_task,
    gc_attachments,
    get_attachment,
    get_attachment_content,
    get_connection,
    get_files_dir,
    get_task_attachments,
    init_db,
    link_attachment,
)


def _db(tmp_path: Path):
    db_path = tmp_path / "test.db"
    conn = get_connection(db_path)
    init_db(conn)
    create_project(conn, "example", "ex")
    create_task(conn, "ex-1", "First", "example")
    create_task(conn, "ex-2", "Second", "example")
    return conn, db_path


def _cli(tmp_path: Path) -> tuple[CliRunner, Path]:
    runner = CliRunner()
    db_path = tmp_path / "test.db"
    runner.env = {"BLOON_DB_PATH": str(db_path)}
    for args in (["First", "--prefix", "ex"], ["Second"]):
        result = runner.invoke(main, ["add", *args, "-p", "example"])
        assert result.exit_code == 0, result.output
    return runner, db_path


def _task_ids(db_path: Path) -> list[str]:
    conn = get_connection(db_path)
    rows = conn.execute("SELECT id FROM tasks ORDER BY id").fetchall()
    return [row["id"] for row in rows]


def _corrupt_inline(db_path: Path, file_hash: str, wrong: bytes) -> None:
    """Replace inline content with different bytes of the same length."""
    raw = sqlite3.connect(db_path)
    stored, compression = _compress_attachment_content(wrong)
    raw.execute(
        "UPDATE attachments SET content = ?, compression = ? WHERE hash = ?",
        (stored, compression, file_hash),
    )
    raw.commit()
    raw.close()


def _locked_for_writes(db_path: Path) -> bool:
    """Return True if another connection cannot take the write lock right now."""
    other = sqlite3.connect(db_path, timeout=0)
    try:
        other.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError as e:
        assert "locked" in str(e)
        return True
    else:
        other.rollback()
        return False
    finally:
        other.close()


# =============================================================================
# Reattaching over corrupt stored content
# =============================================================================


@pytest.mark.parametrize(
    "good",
    [b"good", b"g" * (ATTACHMENT_COMPRESSION_THRESHOLD + 10)],
    ids=["raw", "compressed"],
)
def test_corrupt_inline_content_is_restored_on_reattach(tmp_path, good):
    """Existing inline content is verified after decompression and restored."""
    conn, db_path = _db(tmp_path)
    file_hash, _, _ = add_attachment_from_bytes(conn, good, db_path)
    _corrupt_inline(db_path, file_hash, b"o" * len(good))

    again, size, is_new = add_attachment_from_bytes(conn, good, db_path)

    assert (again, size, is_new) == (file_hash, len(good), False)
    assert get_attachment_content(conn, file_hash, db_path) == good


def test_inline_row_with_wrong_size_is_restored_on_reattach(tmp_path):
    """A stored size that disagrees with the content counts as corrupt."""
    conn, db_path = _db(tmp_path)
    file_hash, _, _ = add_attachment_from_bytes(conn, b"good", db_path)
    conn.execute("UPDATE attachments SET size = 99 WHERE hash = ?", (file_hash,))
    conn.commit()

    add_attachment_from_bytes(conn, b"good", db_path)

    assert get_attachment(conn, file_hash)["size"] == 4
    assert get_attachment_content(conn, file_hash, db_path) == b"good"


def test_cli_move_over_corrupt_inline_content_restores_before_removing_source(tmp_path):
    """--move never removes the source while the stored copy is still corrupt."""
    runner, db_path = _cli(tmp_path)
    first_task, second_task = _task_ids(db_path)
    source = tmp_path / "notes.md"
    source.write_bytes(b"good")
    result = runner.invoke(main, ["attachment", "add", first_task, str(source)])
    assert result.exit_code == 0, result.output
    file_hash = compute_bytes_hash(b"good")
    _corrupt_inline(db_path, file_hash, b"oops")

    result = runner.invoke(main, ["attachment", "add", second_task, str(source), "--move"])

    assert result.exit_code == 0, result.output
    assert not source.exists()
    conn = get_connection(db_path)
    assert get_attachment_content(conn, file_hash, db_path) == b"good"


def test_cli_reattach_fails_before_linking_when_corrupt_content_cannot_be_restored(
    tmp_path, monkeypatch
):
    """A failed restore leaves the source and adds no link to the corrupt content."""
    runner, db_path = _cli(tmp_path)
    first_task, second_task = _task_ids(db_path)
    source = tmp_path / "notes.md"
    source.write_bytes(b"good")
    result = runner.invoke(main, ["attachment", "add", first_task, str(source)])
    assert result.exit_code == 0, result.output
    file_hash = compute_bytes_hash(b"good")
    _corrupt_inline(db_path, file_hash, b"oops")

    def failing_compress(*args, **kwargs):
        raise OSError("injected restore failure")

    monkeypatch.setattr(db_module, "_compress_attachment_content", failing_compress)
    result = runner.invoke(main, ["attachment", "add", second_task, str(source), "--move"])

    assert result.exit_code != 0
    assert "injected restore failure" in result.output
    assert source.read_bytes() == b"good"
    conn = get_connection(db_path)
    assert get_task_attachments(conn, second_task) == []


def test_cli_move_refuses_source_inside_managed_storage(tmp_path):
    """A managed blob cannot be moved: it is the stored copy other tasks share."""
    runner, db_path = _cli(tmp_path)
    first_task, second_task = _task_ids(db_path)
    content = b"b" * (ATTACHMENT_THRESHOLD + 10)
    source = tmp_path / "large.bin"
    source.write_bytes(content)
    result = runner.invoke(main, ["attachment", "add", first_task, str(source)])
    assert result.exit_code == 0, result.output
    blob = get_files_dir(db_path) / compute_bytes_hash(content)

    result = runner.invoke(main, ["attachment", "add", second_task, str(blob), "--move", "--json"])

    assert result.exit_code != 0
    assert "managed attachment storage" in json.loads(result.stderr)["error"]
    assert blob.read_bytes() == content
    conn = get_connection(db_path)
    assert get_task_attachments(conn, second_task) == []


def test_cli_move_refuses_symlink_into_managed_storage(tmp_path):
    """A link that resolves into managed storage is refused like the blob itself."""
    runner, db_path = _cli(tmp_path)
    first_task, second_task = _task_ids(db_path)
    content = b"s" * (ATTACHMENT_THRESHOLD + 10)
    source = tmp_path / "large.bin"
    source.write_bytes(content)
    result = runner.invoke(main, ["attachment", "add", first_task, str(source)])
    assert result.exit_code == 0, result.output
    blob = get_files_dir(db_path) / compute_bytes_hash(content)
    alias = tmp_path / "alias.bin"
    alias.symlink_to(blob)

    result = runner.invoke(main, ["attachment", "add", second_task, str(alias), "--move"])

    assert result.exit_code != 0
    assert blob.read_bytes() == content
    assert alias.is_symlink()


# =============================================================================
# Publication and garbage collection
# =============================================================================


def test_gc_rechecks_orphanhood_inside_the_deletion_transaction(tmp_path, monkeypatch):
    """Content linked after GC's snapshot survives with its bytes intact."""
    conn, db_path = _db(tmp_path)
    content = b"r" * (ATTACHMENT_THRESHOLD + 10)
    file_hash, _, _ = add_attachment_from_bytes(conn, content, db_path)
    real_orphans = db_module.get_orphaned_attachments

    def snapshot_then_link(c):
        orphans = real_orphans(c)
        # A publisher links the content after the snapshot was taken.
        publisher = get_connection(db_path)
        link_attachment(publisher, "ex-1", file_hash, filename="large.bin")
        publisher.close()
        return orphans

    monkeypatch.setattr(db_module, "get_orphaned_attachments", snapshot_then_link)

    deleted = gc_attachments(conn, db_path)

    assert deleted == []
    assert get_attachment_content(conn, file_hash, db_path) == content
    assert [a["hash"] for a in get_task_attachments(conn, "ex-1")] == [file_hash]


def test_gc_holds_the_write_lock_and_unlinks_bytes_after_commit(tmp_path, monkeypatch):
    """External bytes are quarantined under the lock and unlinked only after commit."""
    conn, db_path = _db(tmp_path)
    content = b"q" * (ATTACHMENT_THRESHOLD + 10)
    file_hash, _, _ = add_attachment_from_bytes(conn, content, db_path)
    blob = get_files_dir(db_path) / file_hash
    events: list[str] = []
    real_rename = os.rename
    real_unlink = os.unlink

    def watched_rename(src, dst, *args, **kwargs):
        if Path(src) == blob:
            events.append("quarantine")
            assert _locked_for_writes(db_path)
        return real_rename(src, dst, *args, **kwargs)

    def watched_unlink(path, *args, **kwargs):
        if Path(path).parent == blob.parent and file_hash in Path(path).name:
            events.append("unlink")
            observer = sqlite3.connect(db_path)
            row = observer.execute("SELECT 1 FROM attachments WHERE hash = ?", (file_hash,))
            assert row.fetchone() is None, "row deletion must be committed first"
            observer.close()
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(db_module.os, "rename", watched_rename)
    monkeypatch.setattr(db_module.os, "unlink", watched_unlink)

    deleted = gc_attachments(conn, db_path)

    assert [a["hash"] for a in deleted] == [file_hash]
    assert events == ["quarantine", "unlink"]
    assert list(get_files_dir(db_path).iterdir()) == []


def test_gc_restores_quarantined_bytes_when_row_deletion_fails(tmp_path):
    """A failed deletion puts the external bytes back and keeps the row."""
    conn, db_path = _db(tmp_path)
    content = b"k" * (ATTACHMENT_THRESHOLD + 10)
    file_hash, _, _ = add_attachment_from_bytes(conn, content, db_path)
    conn.execute(
        "CREATE TRIGGER refuse_attachment_delete BEFORE DELETE ON attachments "
        "BEGIN SELECT RAISE(ABORT, 'injected delete failure'); END"
    )
    conn.commit()

    [result] = gc_attachments(conn, db_path)

    assert "injected delete failure" in result["error"]
    assert get_attachment_content(conn, file_hash, db_path) == content
    assert sorted(p.name for p in get_files_dir(db_path).iterdir()) == [file_hash]


def test_gc_dry_run_changes_nothing(tmp_path):
    conn, db_path = _db(tmp_path)
    content = b"d" * (ATTACHMENT_THRESHOLD + 10)
    file_hash, _, _ = add_attachment_from_bytes(conn, content, db_path)

    [orphan] = gc_attachments(conn, db_path, dry_run=True)

    assert orphan["hash"] == file_hash
    assert get_attachment_content(conn, file_hash, db_path) == content


def test_cli_add_holds_the_write_lock_from_storage_through_linking(tmp_path, monkeypatch):
    """GC cannot run between storing content and linking it to the task."""
    runner, db_path = _cli(tmp_path)
    first_task, _ = _task_ids(db_path)
    source = tmp_path / "notes.md"
    source.write_text("notes")
    real_link = attachments_module.link_attachment
    observed: list[bool] = []

    def link_while_observing(conn, *args, **kwargs):
        observed.append(_locked_for_writes(db_path))
        return real_link(conn, *args, **kwargs)

    monkeypatch.setattr(attachments_module, "link_attachment", link_while_observing)
    result = runner.invoke(main, ["attachment", "add", first_task, str(source)])

    assert result.exit_code == 0, result.output
    assert observed == [True]
    assert not _locked_for_writes(db_path)


def test_cli_link_failure_rolls_back_new_attachment_row(tmp_path, monkeypatch):
    """Storage and linking commit together; a failed link leaves no orphan row."""
    runner, db_path = _cli(tmp_path)
    first_task, _ = _task_ids(db_path)
    source = tmp_path / "notes.md"
    source.write_text("notes")

    def failing_link(*args, **kwargs):
        raise RuntimeError("injected link failure")

    monkeypatch.setattr(attachments_module, "link_attachment", failing_link)
    result = runner.invoke(main, ["attachment", "add", first_task, str(source)])

    assert result.exit_code != 0
    conn = get_connection(db_path)
    assert conn.execute("SELECT COUNT(*) FROM attachments").fetchone()[0] == 0


# =============================================================================
# --move disposal when the source path is replaced
# =============================================================================


def test_cli_move_keeps_replacement_made_during_final_hash(tmp_path, monkeypatch):
    """A path replaced while the source is hashed keeps the replacement."""
    runner, db_path = _cli(tmp_path)
    first_task, _ = _task_ids(db_path)
    source = tmp_path / "draft.md"
    source.write_bytes(b"original")
    replacement = tmp_path / "incoming.md"
    replaced: list[bool] = []

    def hash_then_replace(path):
        with open(path, "rb") as handle:
            data = handle.read()
            if not replaced:
                # Another process swaps a new file into the source path while
                # the original open file is still being hashed.
                replacement.write_bytes(b"unrelated work")
                os.replace(replacement, source)
                replaced.append(True)
        return compute_bytes_hash(data)

    monkeypatch.setattr(attachments_module, "compute_file_hash", hash_then_replace)
    result = runner.invoke(main, ["attachment", "add", first_task, str(source), "--move"])

    assert replaced == [True]
    assert source.read_bytes() == b"unrelated work"
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith(".draft")) == []
    conn = get_connection(db_path)
    [linked] = get_task_attachments(conn, first_task)
    assert get_attachment_content(conn, linked["hash"], db_path) == b"original"
    assert result.exit_code == 0, result.output


def test_cli_move_puts_back_a_source_replaced_before_disposal(tmp_path, monkeypatch):
    """A replaced source is renamed aside, found to differ, and returned to its path."""
    runner, db_path = _cli(tmp_path)
    first_task, _ = _task_ids(db_path)
    source = tmp_path / "draft.md"
    source.write_bytes(b"same bytes")
    real_link = attachments_module.link_attachment

    def link_then_replace(*args, **kwargs):
        real_link(*args, **kwargs)
        # Identical bytes in a new file: the hash matches, the identity does not.
        staged = tmp_path / "staged.md"
        staged.write_bytes(b"same bytes")
        os.replace(staged, source)

    monkeypatch.setattr(attachments_module, "link_attachment", link_then_replace)
    result = runner.invoke(main, ["attachment", "add", first_task, str(source), "--move", "--json"])

    assert result.exit_code != 0
    assert json.loads(result.stderr)["source_kept"] is True
    assert source.read_bytes() == b"same bytes"
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith(".draft")) == []


def test_cli_move_leaves_aside_copy_when_path_is_recreated(tmp_path, monkeypatch):
    """If the path is recreated while the source is aside, neither file is lost."""
    runner, db_path = _cli(tmp_path)
    first_task, _ = _task_ids(db_path)
    source = tmp_path / "draft.md"
    source.write_bytes(b"original")
    real_rename = attachments_module.os.rename
    real_hash = attachments_module.compute_file_hash

    def rename_then_recreate(src, dst, *args, **kwargs):
        real_rename(src, dst, *args, **kwargs)
        if Path(src) == source:
            source.write_bytes(b"recreated")

    def hash_of_other_bytes(path):
        real_hash(Path(path))
        return "0" * 64

    monkeypatch.setattr(attachments_module.os, "rename", rename_then_recreate)
    monkeypatch.setattr(attachments_module, "compute_file_hash", hash_of_other_bytes)
    result = runner.invoke(main, ["attachment", "add", first_task, str(source), "--move", "--json"])

    assert result.exit_code != 0
    error = json.loads(result.stderr)
    assert error["source_kept"] is True
    aside = Path(error["source_path"])
    assert aside.read_bytes() == b"original"
    assert source.read_bytes() == b"recreated"
