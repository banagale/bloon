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


def test_attachment_callback_joins_callers_transaction(tmp_path):
    conn, db_path = _db(tmp_path)
    conn.execute("BEGIN")
    conn.execute("UPDATE tasks SET title = 'Changed' WHERE id = 'ex-2'")

    file_hash, _, _ = add_attachment_from_bytes(
        conn, b"notes", db_path, link=lambda h: link_attachment(conn, "ex-1", h)
    )
    still_in_transaction = conn.in_transaction
    conn.rollback()

    assert still_in_transaction
    assert conn.execute("SELECT title FROM tasks WHERE id = 'ex-2'").fetchone()[0] == "Second"
    assert get_task_attachments(conn, "ex-1") == []
    assert get_attachment(conn, file_hash) is None


@pytest.mark.parametrize("options", [[], ["--json"]])
def test_cli_gc_reports_partial_failure(tmp_path, options):
    runner, db_path = _cli(tmp_path)
    with get_connection(db_path) as conn:
        kept_hash, _, _ = add_attachment_from_bytes(conn, b"keep", db_path)
        deleted_hash, _, _ = add_attachment_from_bytes(conn, b"delete", db_path)
        conn.execute(
            "CREATE TRIGGER refuse_attachment_delete BEFORE DELETE ON attachments "
            f"WHEN OLD.hash = '{kept_hash}' "
            "BEGIN SELECT RAISE(ABORT, 'injected delete failure'); END"
        )

    result = runner.invoke(main, ["gc", "--attachments", *options])

    assert result.exit_code == 1, result.output
    if options:
        assert result.stdout == ""
        report = json.loads(result.stderr)
        assert report["deleted_count"] == report["failed_count"] == 1
        assert [item["hash"] for item in report["deleted"]] == [deleted_hash]
        assert [item["hash"] for item in report["failed"]] == [kept_hash]
        assert "injected delete failure" in report["failed"][0]["error"]
    else:
        assert "Deleted 1 orphaned attachment(s)" in result.stdout
        assert deleted_hash[:8] in result.stdout
        assert kept_hash[:8] in result.stderr
        assert "injected delete failure" in result.stderr
    assert get_attachment(conn, kept_hash) is not None
    assert get_attachment(conn, deleted_hash) is None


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

    deleted, failed = gc_attachments(conn, db_path)

    assert deleted == []
    assert failed == []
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

    deleted, failed = gc_attachments(conn, db_path)

    assert [a["hash"] for a in deleted] == [file_hash]
    assert failed == []
    assert events == ["quarantine", "unlink"]
    assert list(get_files_dir(db_path).iterdir()) == []


@pytest.mark.parametrize(
    ("trigger_result", "error"),
    [
        ("ABORT, 'injected delete failure'", "injected delete failure"),
        ("IGNORE", "Attachment row deletion was rejected"),
    ],
)
def test_gc_restores_quarantined_bytes_when_row_deletion_fails(tmp_path, trigger_result, error):
    """A failed deletion puts the external bytes back and keeps the row."""
    conn, db_path = _db(tmp_path)
    content = b"k" * (ATTACHMENT_THRESHOLD + 10)
    file_hash, _, _ = add_attachment_from_bytes(conn, content, db_path)
    conn.execute(
        "CREATE TRIGGER refuse_attachment_delete BEFORE DELETE ON attachments "
        f"BEGIN SELECT RAISE({trigger_result}); END"
    )
    conn.commit()

    deleted, failed = gc_attachments(conn, db_path)

    assert deleted == []
    [result] = failed
    assert result["hash"] == file_hash
    assert error in result["error"]
    assert get_attachment_content(conn, file_hash, db_path) == content
    assert sorted(p.name for p in get_files_dir(db_path).iterdir()) == [file_hash]


def test_gc_dry_run_changes_nothing(tmp_path):
    conn, db_path = _db(tmp_path)
    content = b"d" * (ATTACHMENT_THRESHOLD + 10)
    file_hash, _, _ = add_attachment_from_bytes(conn, content, db_path)

    preview, failed = gc_attachments(conn, db_path, dry_run=True)

    assert failed == []
    [orphan] = preview
    assert orphan["hash"] == file_hash
    assert get_attachment_content(conn, file_hash, db_path) == content


def test_cli_gc_json_distinguishes_preview_from_deletion(tmp_path):
    runner, db_path = _cli(tmp_path)
    conn = get_connection(db_path)
    file_hash, _, _ = add_attachment_from_bytes(conn, b"notes", db_path)

    for options, action in [(["--dry-run"], "would_delete"), ([], "deleted")]:
        result = runner.invoke(main, ["gc", "--attachments", "--json", *options])
        assert result.exit_code == 0, result.output
        assert result.stderr == ""
        assert json.loads(result.stdout) == {
            f"{action}_count": 1,
            action: [{"hash": file_hash, "size": 5, "storage": "database"}],
            "failed_count": 0,
            "failed": [],
        }
        assert (get_attachment(conn, file_hash) is not None) == bool(options)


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


@pytest.mark.parametrize("primary_option", [["--primary"], ["--label", "primary"]])
def test_cli_failed_primary_move_preserves_previous_primary(tmp_path, monkeypatch, primary_option):
    runner, db_path = _cli(tmp_path)
    first_task, _ = _task_ids(db_path)
    previous = tmp_path / "previous.md"
    previous.write_bytes(b"primary content")
    result = runner.invoke(main, ["attachment", "add", first_task, str(previous), "--primary"])
    assert result.exit_code == 0, result.output
    source = tmp_path / "draft.md"
    source.write_bytes(b"captured draft")
    original_link = attachments_module.link_primary_attachment

    def link_then_change_source(*args, **kwargs):
        count = original_link(*args, **kwargs)
        source.write_bytes(b"edited draft")
        return count

    monkeypatch.setattr(attachments_module, "link_primary_attachment", link_then_change_source)
    result = runner.invoke(
        main, ["attachment", "add", first_task, str(source), "--move", "--json", *primary_option]
    )

    assert result.exit_code == 1, result.output
    assert json.loads(result.stderr)["source_kept"] is True
    assert source.read_bytes() == b"edited draft"
    conn = get_connection(db_path)
    primaries = [a for a in get_task_attachments(conn, first_task) if a["label"] == "primary"]
    assert [a["filename"] for a in primaries] == ["previous.md"]
    assert get_attachment_content(conn, primaries[0]["hash"], db_path) == b"primary content"


@pytest.mark.parametrize("commit_fails", [False, True])
def test_cli_primary_move_keeps_source_until_commit(tmp_path, monkeypatch, commit_fails):
    runner, db_path = _cli(tmp_path)
    first_task, _ = _task_ids(db_path)
    previous = tmp_path / "previous.md"
    previous.write_bytes(b"primary content")
    result = runner.invoke(main, ["attachment", "add", first_task, str(previous), "--primary"])
    assert result.exit_code == 0, result.output
    source = tmp_path / "draft.md"
    content = b"replacement content"
    file_hash = compute_bytes_hash(content)
    source.write_bytes(content)
    conn = get_connection(db_path)
    if commit_fails:
        # The trigger lets linking and verification finish, then commit fails.
        conn.executescript(
            "CREATE TABLE deferred_parent (id TEXT PRIMARY KEY);"
            "CREATE TABLE deferred_child (parent_id TEXT REFERENCES deferred_parent(id) "
            "DEFERRABLE INITIALLY DEFERRED);"
            "CREATE TRIGGER refuse_attachment_commit AFTER INSERT ON task_attachments "
            "BEGIN INSERT INTO deferred_child VALUES ('missing'); END;"
        )

    real_unlink = Path.unlink
    disposed = []

    def unlink_after_commit(path, *args, **kwargs):
        if path.name.startswith(".draft.md.bloon-move-") and not commit_fails:
            assert get_attachment_content(conn, file_hash, db_path) == content
            disposed.append(path.name)
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink_after_commit)
    result = runner.invoke(
        main, ["attachment", "add", first_task, str(source), "--move", "--primary"]
    )

    primaries = [
        a["filename"] for a in get_task_attachments(conn, first_task) if a["label"] == "primary"
    ]
    assert list(tmp_path.glob(".draft.md.bloon-move-*")) == []
    if commit_fails:
        assert result.exit_code == 1, result.output
        assert "FOREIGN KEY constraint failed" in result.stderr
        assert source.read_bytes() == content
        assert primaries == ["previous.md"]
        assert get_attachment(conn, file_hash) is None
    else:
        assert result.exit_code == 0, result.output
        assert not source.exists()
        assert len(disposed) == 1
        assert primaries == ["draft.md"]


@pytest.mark.parametrize("later_change", [None, "new_primary", "previous_link"])
def test_cli_primary_move_keeps_inode_edited_during_commit(tmp_path, monkeypatch, later_change):
    class EditDuringCommit(sqlite3.Connection):
        after_write = None

        def commit(self):
            callback, self.after_write = self.after_write, None
            if callback is not None:
                callback()
            super().commit()
            if callback is not None and later_change == "new_primary":
                db_module.link_primary_attachment(self, task_id, later_hash)
            if callback is not None and later_change == "previous_link":
                link_attachment(self, task_id, previous_hash, "edited")

    conn = sqlite3.connect(":memory:", factory=EditDuringCommit)
    conn.row_factory = sqlite3.Row
    init_db(conn)
    task_id = "ex-1"
    create_project(conn, "example", "ex")
    create_task(conn, task_id, "First", "example")
    db_path = tmp_path / "test.db"
    previous_hash, _, _ = add_attachment_from_bytes(conn, b"previous", db_path)
    later_hash, _, _ = add_attachment_from_bytes(conn, b"later", db_path)
    db_module.link_primary_attachment(conn, task_id, previous_hash)
    source = tmp_path / "draft.md"
    source.write_bytes(b"initial")
    monkeypatch.setattr(attachments_module, "get_db", lambda: conn)
    monkeypatch.setattr(attachments_module, "get_db_path", lambda: db_path)
    file_hash = compute_bytes_hash(b"initial")

    with source.open("ab", buffering=0) as writer:

        def append_to_quarantined_inode():
            assert not source.exists()
            writer.write(b"-more")

        conn.after_write = append_to_quarantined_inode
        result = CliRunner().invoke(
            main, ["attachment", "add", task_id, str(source), "--primary", "--move", "--json"]
        )

    assert result.exit_code == 1, result.output
    assert result.stdout == ""
    error = json.loads(result.stderr)
    assert error["source_kept"] is True
    assert error["source_path"] == str(source)
    assert error["hash"] == file_hash
    assert source.read_bytes() == b"initial-more"
    assert get_attachment_content(conn, file_hash, db_path) == b"initial"
    links = {link["hash"]: link["label"] for link in get_task_attachments(conn, task_id)}
    if later_change == "new_primary":
        assert links == {previous_hash: None, file_hash: None, later_hash: "primary"}
    elif later_change == "previous_link":
        assert links == {previous_hash: "edited", file_hash: "primary"}
    else:
        assert links == {previous_hash: "primary"}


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
