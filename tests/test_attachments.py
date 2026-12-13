"""Tests for bloon attachment functionality."""

import json
import tempfile
from pathlib import Path

import pytest
from click.testing import CliRunner

from bloon.cli import main
from bloon.db import (
    ATTACHMENT_COMPRESSION_THRESHOLD,
    ATTACHMENT_THRESHOLD,
    add_attachment,
    add_attachment_from_bytes,
    attachment_exists,
    compute_bytes_hash,
    compute_file_hash,
    create_project,
    create_task,
    gc_attachments,
    get_attachment,
    get_attachment_content,
    get_connection,
    get_files_dir,
    get_orphaned_attachments,
    get_task_attachments,
    init_db,
    link_attachment,
    lookup_attachment_by_prefix,
    migrate_compress_attachments,
    unlink_attachment,
    verify_attachments,
)


def _extract_task_id(output: str) -> str:
    """Extract task ID from CLI output."""
    for line in output.splitlines():
        if "Created" in line:
            parts = line.split()
            return parts[1].rstrip(":")
    return output.split()[1].rstrip(":")


# =============================================================================
# Unit Tests - Database Layer
# =============================================================================


def test_compute_file_hash():
    """Test streaming file hash computation."""
    with tempfile.TemporaryDirectory() as tmpdir:
        test_file = Path(tmpdir) / "test.txt"
        test_file.write_bytes(b"Hello, World!")

        file_hash = compute_file_hash(test_file)

        # SHA-256 of "Hello, World!"
        expected = "dffd6021bb2bd5b0af676290809ec3a53191dd81c7f70a4b28688a362182986f"
        assert file_hash == expected


def test_compute_bytes_hash():
    """Test bytes hash computation."""
    data = b"Hello, World!"
    hash_result = compute_bytes_hash(data)

    expected = "dffd6021bb2bd5b0af676290809ec3a53191dd81c7f70a4b28688a362182986f"
    assert hash_result == expected


def test_attach_small_file_stored_in_db():
    """Files under 512KB should be stored in the content BLOB."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        # Create a small test file (100 bytes)
        test_file = Path(tmpdir) / "small.txt"
        test_file.write_bytes(b"x" * 100)

        # Attach
        file_hash, file_size, is_new = add_attachment(conn, test_file, db_path)

        assert is_new is True
        assert file_size == 100

        # Verify stored in DB
        attachment = get_attachment(conn, file_hash)
        assert attachment is not None
        assert attachment["content"] is not None
        assert attachment["external_path"] is None
        assert attachment["size"] == 100


def test_attach_inline_file_is_compressed_and_reads_back():
    """Inline files at or above 256 bytes should be zstd-compressed transparently."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        data = b"compressible text payload\n" * 100
        file_hash, file_size, is_new = add_attachment_from_bytes(conn, data, db_path)

        assert is_new is True
        assert file_size == len(data)

        attachment = get_attachment(conn, file_hash)
        assert attachment is not None
        assert attachment["compression"] == "zstd"
        assert len(attachment["content"]) < len(data)
        assert attachment["size"] == len(data)
        assert get_attachment_content(conn, file_hash, db_path) == data


def test_attach_tiny_inline_file_skips_compression():
    """Tiny inline files should remain raw to avoid zstd frame overhead."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        data = b"x" * (ATTACHMENT_COMPRESSION_THRESHOLD - 1)
        file_hash, _, _ = add_attachment_from_bytes(conn, data, db_path)

        attachment = get_attachment(conn, file_hash)
        assert attachment is not None
        assert attachment["compression"] == "none"
        assert attachment["content"] == data
        assert get_attachment_content(conn, file_hash, db_path) == data


def test_attach_inline_file_compresses_at_threshold_even_if_larger():
    """Inline files at or above 256 bytes should use zstd per schema contract."""
    import random

    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        rng = random.Random(123)
        data = bytes(rng.randrange(256) for _ in range(1024))
        file_hash, file_size, is_new = add_attachment_from_bytes(conn, data, db_path)

        assert is_new is True
        assert file_size == len(data)

        attachment = get_attachment(conn, file_hash)
        assert attachment is not None
        assert attachment["compression"] == "zstd"
        assert len(attachment["content"]) > len(data)
        assert attachment["size"] == len(data)
        assert get_attachment_content(conn, file_hash, db_path) == data


def test_attach_large_file_stored_externally():
    """Files >= 512KB should be stored in files/ directory."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        # Create a large test file (just over threshold)
        test_file = Path(tmpdir) / "large.bin"
        test_file.write_bytes(b"x" * (ATTACHMENT_THRESHOLD + 1))

        # Attach
        file_hash, file_size, is_new = add_attachment(conn, test_file, db_path)

        assert is_new is True
        assert file_size == ATTACHMENT_THRESHOLD + 1

        # Verify stored externally
        attachment = get_attachment(conn, file_hash)
        assert attachment is not None
        assert attachment["content"] is None
        assert attachment["external_path"] == file_hash

        # Verify file exists on disk
        files_dir = get_files_dir(db_path)
        external_file = files_dir / file_hash
        assert external_file.exists()
        assert external_file.stat().st_size == file_size


def test_attach_deduplication():
    """Same file attached to multiple tasks should be stored once."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "test", "te")
        create_task(conn, "te-1", "Task A", "test")
        create_task(conn, "te-2", "Task B", "test")

        # Create test file
        test_file = Path(tmpdir) / "shared.txt"
        test_file.write_bytes(b"shared content")

        # Attach to task A
        hash1, size1, is_new1 = add_attachment(conn, test_file, db_path)
        link_attachment(conn, "te-1", hash1, filename="shared.txt")

        assert is_new1 is True

        # Attach same file to task B
        hash2, size2, is_new2 = add_attachment(conn, test_file, db_path)
        link_attachment(conn, "te-2", hash2, filename="shared.txt")

        assert is_new2 is False  # Deduplicated
        assert hash1 == hash2

        # Only one row in attachments table
        cursor = conn.execute("SELECT COUNT(*) FROM attachments")
        count = cursor.fetchone()[0]
        assert count == 1

        # Two rows in task_attachments
        cursor = conn.execute("SELECT COUNT(*) FROM task_attachments")
        count = cursor.fetchone()[0]
        assert count == 2


def test_detach_keeps_blob_if_used_elsewhere():
    """Detaching should not delete blob if other tasks use it."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "test", "te")
        create_task(conn, "te-1", "Task A", "test")
        create_task(conn, "te-2", "Task B", "test")

        # Create and attach file to both tasks
        test_file = Path(tmpdir) / "shared.txt"
        test_file.write_bytes(b"shared content")

        file_hash, _, _ = add_attachment(conn, test_file, db_path)
        link_attachment(conn, "te-1", file_hash, filename="shared.txt")
        link_attachment(conn, "te-2", file_hash, filename="shared.txt")

        # Detach from task A
        unlink_attachment(conn, "te-1", file_hash)

        # Attachment should still exist (used by B)
        assert attachment_exists(conn, file_hash)

        # Still linked to task B
        atts_b = get_task_attachments(conn, "te-2")
        assert len(atts_b) == 1


def test_detach_last_reference_keeps_blob():
    """Detaching last reference should keep blob until gc."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "test", "te")
        create_task(conn, "te-1", "Task A", "test")

        # Create and attach file
        test_file = Path(tmpdir) / "solo.txt"
        test_file.write_bytes(b"solo content")

        file_hash, _, _ = add_attachment(conn, test_file, db_path)
        link_attachment(conn, "te-1", file_hash, filename="solo.txt")

        # Detach
        unlink_attachment(conn, "te-1", file_hash)

        # Attachment should still exist (orphaned)
        assert attachment_exists(conn, file_hash)

        # Run gc
        deleted, failed = gc_attachments(conn, db_path)
        assert len(deleted) == 1
        assert failed == []

        # Now it's gone
        assert not attachment_exists(conn, file_hash)


def test_gc_removes_orphaned_blobs():
    """Garbage collection should remove unreferenced attachments."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        # Create an orphaned attachment directly
        conn.execute(
            "INSERT INTO attachments (hash, content, size) VALUES (?, ?, ?)",
            ("abc123" + "0" * 58, b"orphan content", 14),
        )
        conn.commit()

        # Verify it's orphaned
        orphaned = get_orphaned_attachments(conn)
        assert len(orphaned) == 1

        # Run gc
        deleted, failed = gc_attachments(conn, db_path)
        assert len(deleted) == 1
        assert failed == []

        # Verify deleted
        assert not attachment_exists(conn, "abc123" + "0" * 58)


def test_gc_removes_external_file():
    """GC should delete external files for large orphaned attachments."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        # Create large file
        test_file = Path(tmpdir) / "large.bin"
        test_file.write_bytes(b"x" * (ATTACHMENT_THRESHOLD + 1))

        file_hash, _, _ = add_attachment(conn, test_file, db_path)

        # Verify external file exists
        files_dir = get_files_dir(db_path)
        external_file = files_dir / file_hash
        assert external_file.exists()

        # GC should remove it
        deleted, failed = gc_attachments(conn, db_path)
        assert len(deleted) == 1
        assert failed == []
        assert not external_file.exists()


def test_export_attachment():
    """Should export attachment to specified path."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        # Create and attach file
        test_file = Path(tmpdir) / "original.txt"
        original_content = b"export me"
        test_file.write_bytes(original_content)

        file_hash, _, _ = add_attachment(conn, test_file, db_path)

        # Export
        content = get_attachment_content(conn, file_hash, db_path)
        assert content == original_content


def test_hash_prefix_lookup():
    """Should find attachment by hash prefix."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        # Create attachment
        test_file = Path(tmpdir) / "lookup.txt"
        test_file.write_bytes(b"lookup test")

        file_hash, _, _ = add_attachment(conn, test_file, db_path)

        # Look up by prefix (first 8 chars)
        found_hash, error = lookup_attachment_by_prefix(conn, file_hash[:8])
        assert error is None
        assert found_hash == file_hash

        # Look up by 4 chars (minimum)
        found_hash, error = lookup_attachment_by_prefix(conn, file_hash[:4])
        assert error is None
        assert found_hash == file_hash


def test_hash_prefix_ambiguous():
    """Should error on ambiguous prefix."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        # Create two attachments with same first 4 chars (unlikely but possible)
        # For this test, we'll insert directly with known hashes
        conn.execute(
            "INSERT INTO attachments (hash, content, size) VALUES (?, ?, ?)",
            ("aaaa" + "1" * 60, b"content1", 8),
        )
        conn.execute(
            "INSERT INTO attachments (hash, content, size) VALUES (?, ?, ?)",
            ("aaaa" + "2" * 60, b"content2", 8),
        )
        conn.commit()

        # Look up by ambiguous prefix
        found_hash, error = lookup_attachment_by_prefix(conn, "aaaa")
        assert found_hash is None
        assert "matches 2 attachments" in error


def test_hash_prefix_not_found():
    """Should error on non-existent prefix."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        found_hash, error = lookup_attachment_by_prefix(conn, "nonexistent")
        assert found_hash is None
        assert "no attachment found" in error


def test_hash_prefix_too_short():
    """Should error on prefix shorter than minimum."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        found_hash, error = lookup_attachment_by_prefix(conn, "abc")
        assert found_hash is None
        assert "at least 4 characters" in error


def test_verify_attachments_all_ok():
    """verify_attachments should return empty when all files exist."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        # Create large file (external storage)
        test_file = Path(tmpdir) / "large.bin"
        test_file.write_bytes(b"x" * (ATTACHMENT_THRESHOLD + 1))

        add_attachment(conn, test_file, db_path)

        # Verify
        missing = verify_attachments(conn, db_path)
        assert len(missing) == 0


def test_verify_attachments_missing():
    """verify_attachments should detect missing external files."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        # Create large file
        test_file = Path(tmpdir) / "large.bin"
        test_file.write_bytes(b"x" * (ATTACHMENT_THRESHOLD + 1))

        file_hash, _, _ = add_attachment(conn, test_file, db_path)

        # Delete the external file
        files_dir = get_files_dir(db_path)
        (files_dir / file_hash).unlink()

        # Verify should detect missing
        missing = verify_attachments(conn, db_path)
        assert len(missing) == 1
        assert missing[0]["hash"] == file_hash


def test_attachment_from_bytes():
    """Test adding attachment from bytes."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        data = b"bytes content"
        file_hash, size, is_new = add_attachment_from_bytes(conn, data, db_path)

        assert is_new is True
        assert size == len(data)

        # Verify content
        content = get_attachment_content(conn, file_hash, db_path)
        assert content == data


def test_migrate_compress_attachments_is_idempotent():
    """Existing uncompressed inline rows should compress once and stay readable."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        data = b"legacy inline content\n" * 100
        file_hash = compute_bytes_hash(data)
        conn.execute(
            "INSERT INTO attachments (hash, content, size) VALUES (?, ?, ?)",
            (file_hash, data, len(data)),
        )
        conn.commit()

        first = migrate_compress_attachments(conn)
        attachment = get_attachment(conn, file_hash)

        assert first["candidates"] == 1
        assert first["compressed"] == 1
        assert first["saved_bytes"] > 0
        assert attachment is not None
        assert attachment["compression"] == "zstd"
        assert get_attachment_content(conn, file_hash, db_path) == data

        second = migrate_compress_attachments(conn)
        assert second["candidates"] == 0
        assert second["compressed"] == 0


def test_compressed_attachment_read_rejects_size_mismatch():
    """Compressed rows should decode only to the recorded original size."""
    import zstandard as zstd

    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        data = b"stored attachment content\n" * 50
        compressed = zstd.ZstdCompressor(level=3).compress(data)
        file_hash = compute_bytes_hash(data)
        conn.execute(
            "INSERT INTO attachments (hash, content, size, compression) VALUES (?, ?, ?, ?)",
            (file_hash, compressed, len(data) + 1, "zstd"),
        )
        conn.commit()

        with pytest.raises(ValueError, match="expected"):
            get_attachment_content(conn, file_hash, db_path)


def test_raw_inline_attachment_read_rejects_size_mismatch():
    """Raw inline rows should also match the recorded original size."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        data = b"raw attachment content"
        file_hash = compute_bytes_hash(data)
        conn.execute(
            "INSERT INTO attachments (hash, content, size, compression) VALUES (?, ?, ?, ?)",
            (file_hash, data, len(data) + 1, "none"),
        )
        conn.commit()

        with pytest.raises(ValueError, match="expected"):
            get_attachment_content(conn, file_hash, db_path)


def test_link_attachment_upsert():
    """Re-linking same attachment should update metadata."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "test", "te")
        create_task(conn, "te-1", "Task A", "test")

        # Create attachment
        test_file = Path(tmpdir) / "upsert.txt"
        test_file.write_bytes(b"upsert test")

        file_hash, _, _ = add_attachment(conn, test_file, db_path)

        # Link with initial label
        link_attachment(conn, "te-1", file_hash, label="initial", filename="v1.txt")

        # Get attachment
        atts = get_task_attachments(conn, "te-1")
        assert len(atts) == 1
        assert atts[0]["label"] == "initial"
        assert atts[0]["filename"] == "v1.txt"

        # Re-link with updated label (upsert)
        link_attachment(conn, "te-1", file_hash, label="updated", filename="v2.txt")

        # Should still be 1 attachment, with updated values
        atts = get_task_attachments(conn, "te-1")
        assert len(atts) == 1
        assert atts[0]["label"] == "updated"
        assert atts[0]["filename"] == "v2.txt"


# =============================================================================
# CLI Integration Tests
# =============================================================================


def test_cli_attach_small_file():
    """Test attaching a small file via CLI."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(main, ["add", "Attach test", "-p", "test", "--prefix", "te"])
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        # Create test file
        test_file = Path(tmpdir) / "small.txt"
        test_file.write_text("small file content")

        # Attach
        result = runner.invoke(main, ["attachment", "add", task_id, str(test_file)])
        assert result.exit_code == 0
        assert "Attached" in result.output
        assert "small.txt" in result.output
        assert "database" in result.output


def test_cli_attach_with_label():
    """Test attaching with a label."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(main, ["add", "Label test", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

        # Create test file
        test_file = Path(tmpdir) / "labeled.txt"
        test_file.write_text("labeled content")

        # Attach with label
        result = runner.invoke(
            main, ["attachment", "add", task_id, str(test_file), "--label", "My Label"]
        )
        assert result.exit_code == 0

        # Verify via attachments command
        result = runner.invoke(main, ["attachment", "list", task_id, "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert len(data) == 1
        assert data[0]["label"] == "My Label"


def test_cli_attach_stdin():
    """Test attaching from stdin."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(main, ["add", "Stdin test", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

        # Attach from stdin
        result = runner.invoke(
            main,
            ["attachment", "add", task_id, "--stdin", "--name", "stdin.txt"],
            input="content from stdin",
        )
        assert result.exit_code == 0
        assert "stdin.txt" in result.output


def test_cli_attach_move():
    """Test attaching with --move deletes source file."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(main, ["add", "Move test", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

        # Create test file
        test_file = Path(tmpdir) / "tomove.txt"
        test_file.write_text("move me")

        # Attach with --move
        result = runner.invoke(main, ["attachment", "add", task_id, str(test_file), "--move"])
        assert result.exit_code == 0

        # Source file should be deleted
        assert not test_file.exists()


def test_cli_attachments_list():
    """Test listing attachments."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task and attach files
        result = runner.invoke(main, ["add", "List test", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

        test_file1 = Path(tmpdir) / "file1.txt"
        test_file1.write_text("content 1")
        test_file2 = Path(tmpdir) / "file2.txt"
        test_file2.write_text("content 2")

        runner.invoke(main, ["attachment", "add", task_id, str(test_file1)])
        runner.invoke(main, ["attachment", "add", task_id, str(test_file2)])

        # List
        result = runner.invoke(main, ["attachment", "list", task_id])
        assert result.exit_code == 0
        assert "file1.txt" in result.output
        assert "file2.txt" in result.output


def test_cli_attachments_json():
    """Test listing attachments as JSON."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task and attach file
        result = runner.invoke(main, ["add", "JSON test", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

        test_file = Path(tmpdir) / "json.txt"
        test_file.write_text("json content")

        runner.invoke(main, ["attachment", "add", task_id, str(test_file)])

        # List as JSON
        result = runner.invoke(main, ["attachment", "list", task_id, "--json"])
        assert result.exit_code == 0

        data = json.loads(result.output)
        assert isinstance(data, list)
        assert len(data) == 1
        assert data[0]["filename"] == "json.txt"
        assert data[0]["status"] == "ok"
        assert data[0]["compression"] == "none"


def test_cli_attachment_migrate_compress_json():
    """The migrate-compress CLI should compress legacy inline rows."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        conn = get_connection(db_path)
        init_db(conn)
        create_project(conn, "test", "te")
        create_task(conn, "te-1", "Migration CLI task", "test")

        data = b"legacy cli migration content\n" * 100
        file_hash = compute_bytes_hash(data)
        conn.execute(
            "INSERT INTO attachments (hash, content, size) VALUES (?, ?, ?)",
            (file_hash, data, len(data)),
        )
        link_attachment(conn, "te-1", file_hash, filename="legacy.md")
        conn.commit()

        result = runner.invoke(main, ["attachment", "migrate-compress", "--json"])
        assert result.exit_code == 0, result.output
        stats = json.loads(result.output)
        assert stats["compressed"] == 1
        assert stats["saved_bytes"] > 0

        result = runner.invoke(main, ["attachment", "show", "te-1", "legacy.md"])
        assert result.exit_code == 0, result.output
        assert result.output.encode() == data


def test_cli_attachments_all():
    """Test listing all attachments across tasks."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create two tasks with attachments
        result = runner.invoke(main, ["add", "Task A", "-p", "test", "--prefix", "te"])
        task_a = _extract_task_id(result.output)

        result = runner.invoke(main, ["add", "Task B", "-p", "test"])
        task_b = _extract_task_id(result.output)

        test_file1 = Path(tmpdir) / "fileA.txt"
        test_file1.write_text("A content")
        test_file2 = Path(tmpdir) / "fileB.txt"
        test_file2.write_text("B content")

        runner.invoke(main, ["attachment", "add", task_a, str(test_file1)])
        runner.invoke(main, ["attachment", "add", task_b, str(test_file2)])

        # List all
        result = runner.invoke(main, ["attachment", "list", "--all"])
        assert result.exit_code == 0
        assert "fileA.txt" in result.output
        assert "fileB.txt" in result.output


def test_cli_detach():
    """Test detaching an attachment."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task and attach file
        result = runner.invoke(main, ["add", "Detach test", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

        test_file = Path(tmpdir) / "detach.txt"
        test_file.write_text("detach me")

        runner.invoke(main, ["attachment", "add", task_id, str(test_file)])

        # Get hash prefix
        result = runner.invoke(main, ["attachment", "list", task_id, "--json"])
        data = json.loads(result.output)
        hash_prefix = data[0]["hash"][:8]

        # Detach
        result = runner.invoke(main, ["attachment", "remove", task_id, hash_prefix])
        assert result.exit_code == 0
        assert "Detached" in result.output

        # Verify detached
        result = runner.invoke(main, ["attachment", "list", task_id, "--json"])
        data = json.loads(result.output)
        assert len(data) == 0


def test_cli_export_attachment():
    """Test exporting an attachment."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task and attach file
        result = runner.invoke(main, ["add", "Export test", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

        test_file = Path(tmpdir) / "export.txt"
        original_content = "export me"
        test_file.write_text(original_content)

        runner.invoke(main, ["attachment", "add", task_id, str(test_file)])

        # Get hash prefix
        result = runner.invoke(main, ["attachment", "list", task_id, "--json"])
        data = json.loads(result.output)
        hash_prefix = data[0]["hash"][:8]

        # Export
        export_path = Path(tmpdir) / "exported.txt"
        result = runner.invoke(main, ["attachment", "export", hash_prefix, str(export_path)])
        assert result.exit_code == 0
        assert "Exported" in result.output

        # Verify content
        assert export_path.read_text() == original_content


def test_cli_export_to_directory():
    """Test exporting to a directory uses original name."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task and attach file
        result = runner.invoke(main, ["add", "Export dir test", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

        test_file = Path(tmpdir) / "filename.txt"
        test_file.write_text("content")

        runner.invoke(main, ["attachment", "add", task_id, str(test_file)])

        # Get hash prefix
        result = runner.invoke(main, ["attachment", "list", task_id, "--json"])
        data = json.loads(result.output)
        hash_prefix = data[0]["hash"][:8]

        # Export to directory
        export_dir = Path(tmpdir) / "exports"
        export_dir.mkdir()
        result = runner.invoke(
            main, ["attachment", "export", hash_prefix, str(export_dir), "--task", task_id]
        )
        assert result.exit_code == 0

        # Verify file created with original name
        expected_file = export_dir / "filename.txt"
        assert expected_file.exists()


def test_cli_gc_attachments():
    """Test garbage collection via CLI."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task and attach file
        result = runner.invoke(main, ["add", "GC test", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

        test_file = Path(tmpdir) / "gc.txt"
        test_file.write_text("gc me")

        runner.invoke(main, ["attachment", "add", task_id, str(test_file)])

        # Get hash and detach
        result = runner.invoke(main, ["attachment", "list", task_id, "--json"])
        data = json.loads(result.output)
        hash_prefix = data[0]["hash"][:8]

        runner.invoke(main, ["attachment", "remove", task_id, hash_prefix])

        # GC dry run
        result = runner.invoke(main, ["gc", "--attachments", "--dry-run"])
        assert result.exit_code == 0
        assert "Would delete" in result.output

        # GC for real
        result = runner.invoke(main, ["gc", "--attachments"])
        assert result.exit_code == 0
        assert "Deleted" in result.output


def test_cli_verify_attachments():
    """Test verify command."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Verify with no attachments
        result = runner.invoke(main, ["verify", "--attachments"])
        assert result.exit_code == 0
        assert "verified OK" in result.output


def test_cli_show_includes_attachments():
    """Test that show command displays attachments."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task and attach file
        result = runner.invoke(main, ["add", "Show attach test", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

        test_file = Path(tmpdir) / "showme.txt"
        test_file.write_text("show me content")

        runner.invoke(main, ["attachment", "add", task_id, str(test_file), "--label", "Screenshot"])

        # Show should include attachments
        result = runner.invoke(main, ["show", task_id])
        assert result.exit_code == 0
        assert "Attachments" in result.output
        assert "showme.txt" in result.output
        assert "Screenshot" in result.output


def test_cli_show_json_includes_attachments():
    """Test that show --json includes attachments."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task and attach file
        result = runner.invoke(main, ["add", "Show JSON test", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

        test_file = Path(tmpdir) / "jsonshow.txt"
        test_file.write_text("json show content")

        runner.invoke(main, ["attachment", "add", task_id, str(test_file)])

        # Show as JSON should include attachments
        result = runner.invoke(main, ["show", task_id, "--json"])
        assert result.exit_code == 0

        data = json.loads(result.output)
        assert "attachments" in data
        assert len(data["attachments"]) == 1
        assert data["attachments"][0]["filename"] == "jsonshow.txt"


def test_cli_attach_type_override():
    """Test overriding MIME type with --type."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(main, ["add", "Type test", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

        # Create file with no extension
        test_file = Path(tmpdir) / "noext"
        test_file.write_text("some content")

        # Attach with explicit type
        result = runner.invoke(
            main, ["attachment", "add", task_id, str(test_file), "--type", "text/plain"]
        )
        assert result.exit_code == 0

        # Verify type
        result = runner.invoke(main, ["attachment", "list", task_id, "--json"])
        data = json.loads(result.output)
        assert data[0]["mime_type"] == "text/plain"


def test_task_delete_leaves_orphan():
    """Deleting a task should orphan its attachments (for gc later)."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task and attach file
        result = runner.invoke(main, ["add", "Delete test", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

        test_file = Path(tmpdir) / "orphan.txt"
        test_file.write_text("will be orphaned")

        runner.invoke(main, ["attachment", "add", task_id, str(test_file)])

        # Get hash
        result = runner.invoke(main, ["attachment", "list", task_id, "--json"])
        data = json.loads(result.output)
        file_hash = data[0]["hash"]

        # Delete task
        result = runner.invoke(main, ["delete", task_id, "--force"])
        assert result.exit_code == 0

        # Attachment should still exist (orphaned)
        conn = get_connection(db_path)
        assert attachment_exists(conn, file_hash)

        # GC should find and remove it
        result = runner.invoke(main, ["gc", "--attachments"])
        assert "Deleted" in result.output


def test_cli_attachments_short():
    """Test --short flag for attachments list."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task and attach file
        result = runner.invoke(main, ["add", "Short test", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

        test_file = Path(tmpdir) / "short.txt"
        test_file.write_text("short content")

        runner.invoke(main, ["attachment", "add", task_id, str(test_file)])

        # List with --short
        result = runner.invoke(main, ["attachment", "list", task_id, "--short"])
        assert result.exit_code == 0
        assert "short.txt" in result.output
        # Should be more compact - no table headers
        assert "Hash" not in result.output


def test_cli_attach_json_output():
    """Test --json flag for attachment add."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(main, ["add", "JSON add test", "-p", "test", "--prefix", "te"])
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        # Create test file
        test_file = Path(tmpdir) / "jsonadd.txt"
        test_file.write_text("json add content")

        # Attach with --json
        result = runner.invoke(main, ["attachment", "add", task_id, str(test_file), "--json"])
        assert result.exit_code == 0

        # Parse JSON output
        data = json.loads(result.output)
        assert data["task_id"] == task_id
        assert data["filename"] == "jsonadd.txt"
        assert data["size"] == len("json add content")
        assert data["storage"] == "database"
        assert data["status"] == "attached"
        assert "hash" in data
        assert len(data["hash"]) == 64  # SHA-256 hex length


def test_cli_attachment_show_by_hash():
    """Test showing attachment by hash prefix."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(main, ["add", "Show hash test", "-p", "test", "--prefix", "te"])
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        # Create and attach file
        test_file = Path(tmpdir) / "showme.txt"
        content = "show by hash content"
        test_file.write_text(content)

        result = runner.invoke(main, ["attachment", "add", task_id, str(test_file), "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        hash_prefix = data["hash"][:8]

        # Show by hash prefix
        result = runner.invoke(main, ["attachment", "show", hash_prefix])
        assert result.exit_code == 0
        assert result.output == content


def test_cli_attachment_show_by_task_and_filename():
    """Test showing attachment by task ID and filename."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(main, ["add", "Show task+file test", "-p", "test", "--prefix", "te"])
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        # Create and attach file
        test_file = Path(tmpdir) / "design-spec.md"
        content = "# Design Spec\n\nThis is the design spec."
        test_file.write_text(content)

        result = runner.invoke(main, ["attachment", "add", task_id, str(test_file)])
        assert result.exit_code == 0

        # Show by task ID and filename (full match)
        result = runner.invoke(main, ["attachment", "show", task_id, "design-spec.md"])
        assert result.exit_code == 0
        assert result.output == content


def test_cli_attachment_show_by_task_and_partial_filename():
    """Test showing attachment by task ID and partial filename."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(main, ["add", "Show partial test", "-p", "test", "--prefix", "te"])
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        # Create and attach file
        test_file = Path(tmpdir) / "design-spec.md"
        content = "# Partial Match Test"
        test_file.write_text(content)

        result = runner.invoke(main, ["attachment", "add", task_id, str(test_file)])
        assert result.exit_code == 0

        # Show by task ID and partial filename
        result = runner.invoke(main, ["attachment", "show", task_id, "design"])
        assert result.exit_code == 0
        assert result.output == content


def test_cli_attachment_show_colon_syntax():
    """Test showing attachment using colon syntax (task:filename)."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(main, ["add", "Show colon test", "-p", "test", "--prefix", "te"])
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        # Create and attach file
        test_file = Path(tmpdir) / "notes.txt"
        content = "Notes content"
        test_file.write_text(content)

        result = runner.invoke(main, ["attachment", "add", task_id, str(test_file)])
        assert result.exit_code == 0

        # Show using colon syntax
        result = runner.invoke(main, ["attachment", "show", f"{task_id}:notes.txt"])
        assert result.exit_code == 0
        assert result.output == content


def test_cli_attachment_show_multiple_matches_error():
    """Test that multiple matching filenames produces helpful error."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(main, ["add", "Show multi test", "-p", "test", "--prefix", "te"])
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        # Create and attach multiple files with similar names
        test_file1 = Path(tmpdir) / "design-v1.md"
        test_file1.write_text("Version 1")
        test_file2 = Path(tmpdir) / "design-v2.md"
        test_file2.write_text("Version 2")

        runner.invoke(main, ["attachment", "add", task_id, str(test_file1)])
        runner.invoke(main, ["attachment", "add", task_id, str(test_file2)])

        # Try to show with ambiguous pattern
        result = runner.invoke(main, ["attachment", "show", task_id, "design"])
        assert result.exit_code == 1
        assert "matches 2 attachments" in result.output


def test_cli_attachment_show_not_found_error():
    """Test helpful error when attachment not found by filename."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(main, ["add", "Show notfound test", "-p", "test", "--prefix", "te"])
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        # Try to show non-existent attachment
        result = runner.invoke(main, ["attachment", "show", task_id, "nonexistent.txt"])
        assert result.exit_code == 1
        assert "no attachment matching" in result.output


def test_lookup_attachment_by_task_and_filename():
    """Test the lookup_attachment_by_task_and_filename function."""
    from bloon.db import (
        create_project,
        create_task,
        get_connection,
        init_db,
        lookup_attachment_by_task_and_filename,
    )

    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "test", "te")
        create_task(conn, "te-1", "Test task", "test")

        # Create and attach file
        test_file = Path(tmpdir) / "readme.md"
        test_file.write_bytes(b"readme content")

        file_hash, _, _ = add_attachment(conn, test_file, db_path)
        link_attachment(conn, "te-1", file_hash, filename="readme.md")

        # Look up by exact name
        found_hash, error = lookup_attachment_by_task_and_filename(conn, "te-1", "readme.md")
        assert error is None
        assert found_hash == file_hash

        # Look up by partial name
        found_hash, error = lookup_attachment_by_task_and_filename(conn, "te-1", "read")
        assert error is None
        assert found_hash == file_hash

        # Look up with wrong task
        found_hash, error = lookup_attachment_by_task_and_filename(conn, "te-999", "readme")
        assert found_hash is None
        assert "not found" in error

        # Look up non-existent file
        found_hash, error = lookup_attachment_by_task_and_filename(conn, "te-1", "nonexistent")
        assert found_hash is None
        assert "no attachment matching" in error


def test_cli_attachment_show_task_id_single_attachment():
    """Test showing attachment by task ID when task has exactly one attachment."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(
            main, ["add", "Single attachment test", "-p", "test", "--prefix", "te"]
        )
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        # Create and attach file
        test_file = Path(tmpdir) / "only-one.txt"
        content = "single attachment content"
        test_file.write_text(content)

        result = runner.invoke(main, ["attachment", "add", task_id, str(test_file)])
        assert result.exit_code == 0

        # Show by task ID only (no filename needed since only one attachment)
        result = runner.invoke(main, ["attachment", "show", task_id])
        assert result.exit_code == 0
        assert content in result.output


def test_cli_attachment_show_task_id_multiple_attachments_error():
    """Test error when showing by task ID with multiple attachments."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(
            main, ["add", "Multi attachment test", "-p", "test", "--prefix", "te"]
        )
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        # Create and attach two files
        file1 = Path(tmpdir) / "first.txt"
        file1.write_text("first content")
        result = runner.invoke(main, ["attachment", "add", task_id, str(file1)])
        assert result.exit_code == 0

        file2 = Path(tmpdir) / "second.txt"
        file2.write_text("second content")
        result = runner.invoke(main, ["attachment", "add", task_id, str(file2)])
        assert result.exit_code == 0

        # Show by task ID only should fail with helpful error
        result = runner.invoke(main, ["attachment", "show", task_id])
        assert result.exit_code == 1
        assert "has 2 attachments" in result.output
        assert "specify filename" in result.output


def test_cli_attachment_show_task_id_no_attachments_error():
    """Test error when showing by task ID with no attachments."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task with no attachments
        result = runner.invoke(main, ["add", "No attachment test", "-p", "test", "--prefix", "te"])
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        # Show by task ID should fail
        result = runner.invoke(main, ["attachment", "show", task_id])
        assert result.exit_code == 1
        assert "has no attachments" in result.output


def test_cli_attach_shorthand():
    """Test 'attach' top-level command works as shorthand for 'attachment add'."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(
            main, ["add", "Attach shorthand test", "-p", "test", "--prefix", "te"]
        )
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        # Create test file
        test_file = Path(tmpdir) / "shorthand.txt"
        test_file.write_text("shorthand content")

        # Use 'attach' shorthand instead of 'attachment add'
        result = runner.invoke(main, ["attach", task_id, str(test_file)])
        assert result.exit_code == 0, f"attach failed: {result.output}"
        assert "Attached" in result.output
        assert "shorthand.txt" in result.output

        # Verify the file is actually attached by listing
        result = runner.invoke(main, ["attachment", "list", task_id, "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert len(data) == 1
        assert data[0]["filename"] == "shorthand.txt"


def test_cli_attach_shorthand_with_options():
    """Test 'attach' shorthand passes options correctly (--label, --json)."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        # Create task
        result = runner.invoke(main, ["add", "Attach options test", "-p", "test", "--prefix", "te"])
        assert result.exit_code == 0
        task_id = _extract_task_id(result.output)

        # Create test file
        test_file = Path(tmpdir) / "labeled.txt"
        test_file.write_text("labeled shorthand content")

        # Use 'attach' with --label and --json
        result = runner.invoke(
            main,
            ["attach", task_id, str(test_file), "--label", "My Label", "--json"],
        )
        assert result.exit_code == 0, f"attach with options failed: {result.output}"

        data = json.loads(result.output)
        assert data["task_id"] == task_id
        assert data["filename"] == "labeled.txt"
        assert data["status"] == "attached"

        # Verify label was stored
        result = runner.invoke(main, ["attachment", "list", task_id, "--json"])
        assert result.exit_code == 0
        list_data = json.loads(result.output)
        assert list_data[0]["label"] == "My Label"


# =============================================================================
# --primary flag tests
# =============================================================================


def _create_task(runner: CliRunner, title: str) -> str:
    """Helper to create a test task and return its ID."""
    result = runner.invoke(main, ["add", title, "-p", "test", "--prefix", "te"])
    assert result.exit_code == 0, f"task creation failed: {result.output}"
    return _extract_task_id(result.output)


def test_attachment_add_primary_first_time_sets_label() -> None:
    """--primary on a fresh task labels the new attachment as primary."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        task_id = _create_task(runner, "Primary first time")

        file_a = Path(tmpdir) / "spec.md"
        file_a.write_text("canonical spec v1")

        result = runner.invoke(main, ["attachment", "add", task_id, str(file_a), "--primary"])
        assert result.exit_code == 0, result.output

        # Verify list shows label = "primary"
        result = runner.invoke(main, ["attachment", "list", task_id, "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert len(data) == 1
        assert data[0]["label"] == "primary"
        assert data[0]["filename"] == "spec.md"


def test_attachment_add_primary_demotes_existing_primary() -> None:
    """--primary on a task with an existing primary demotes the old primary."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        task_id = _create_task(runner, "Replace primary")

        file_a = Path(tmpdir) / "a.md"
        file_a.write_text("old canonical brief")
        file_b = Path(tmpdir) / "b.md"
        file_b.write_text("new canonical brief")

        # First attach A with --label primary
        result = runner.invoke(
            main, ["attachment", "add", task_id, str(file_a), "--label", "primary"]
        )
        assert result.exit_code == 0, result.output

        # Then attach B with --primary -- A should be demoted
        result = runner.invoke(main, ["attachment", "add", task_id, str(file_b), "--primary"])
        assert result.exit_code == 0, result.output
        assert "Demoted 1 existing primary attachment" in result.output

        # Verify: B is primary, A is None, both still linked
        result = runner.invoke(main, ["attachment", "list", task_id, "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert len(data) == 2
        by_name = {row["filename"]: row for row in data}
        assert by_name["a.md"]["label"] is None
        assert by_name["b.md"]["label"] == "primary"


def test_attachment_add_primary_demotes_multiple_primaries() -> None:
    """--primary demotes ALL existing primaries (not just one).

    Setup creates the "legacy dirty state" of multiple primaries directly
    via DB helpers, bypassing the CLI. Going through the CLI is no longer
    a valid way to produce multiple primaries (both --primary and
    --label primary route through the atomic single-primary path), so the
    repair scenario must inject the broken state below the CLI layer.
    """
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        task_id = _create_task(runner, "Multiple primaries")

        file_a = Path(tmpdir) / "a.md"
        file_a.write_text("first primary")
        file_b = Path(tmpdir) / "b.md"
        file_b.write_text("second primary")
        file_c = Path(tmpdir) / "c.md"
        file_c.write_text("new canonical")

        # Inject legacy dirty state directly: two primary-labeled rows on
        # the same task. The atomic helper would prevent this in the CLI,
        # so we drop below it to simulate legacy corruption.
        conn = get_connection(db_path)
        h_a, _, _ = add_attachment(conn, file_a, db_path)
        h_b, _, _ = add_attachment(conn, file_b, db_path)
        link_attachment(conn, task_id, h_a, "primary", "a.md", "text/markdown")
        link_attachment(conn, task_id, h_b, "primary", "b.md", "text/markdown")
        conn.close()

        # --primary on C should demote BOTH
        result = runner.invoke(
            main, ["attachment", "add", task_id, str(file_c), "--primary", "--json"]
        )
        assert result.exit_code == 0, result.output
        payload = json.loads(result.output)
        assert payload["demoted_primaries"] == 2
        assert payload["status"] == "attached"

        result = runner.invoke(main, ["attachment", "list", task_id, "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        by_name = {row["filename"]: row for row in data}
        assert by_name["a.md"]["label"] is None
        assert by_name["b.md"]["label"] is None
        assert by_name["c.md"]["label"] == "primary"


def test_attachment_add_primary_reattach_same_file_updates_label() -> None:
    """Re-attaching the same file with --primary updates label, no duplicate row."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        task_id = _create_task(runner, "Reattach same file")

        file_a = Path(tmpdir) / "draftspec.md"
        file_a.write_text("evolving spec content")

        # First attach with --label draft
        result = runner.invoke(
            main, ["attachment", "add", task_id, str(file_a), "--label", "draft"]
        )
        assert result.exit_code == 0, result.output

        # Re-attach SAME file with --primary
        result = runner.invoke(main, ["attachment", "add", task_id, str(file_a), "--primary"])
        assert result.exit_code == 0, result.output

        # One row, label=primary
        result = runner.invoke(main, ["attachment", "list", task_id, "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert len(data) == 1
        assert data[0]["filename"] == "draftspec.md"
        assert data[0]["label"] == "primary"


def test_attachment_add_primary_with_label_primary_is_accepted() -> None:
    """--primary --label primary is equivalent intent; succeeds."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        task_id = _create_task(runner, "Redundant equivalent flags")

        file_a = Path(tmpdir) / "spec.md"
        file_a.write_text("canonical")

        result = runner.invoke(
            main,
            ["attachment", "add", task_id, str(file_a), "--primary", "--label", "primary"],
        )
        assert result.exit_code == 0, result.output

        result = runner.invoke(main, ["attachment", "list", task_id, "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert len(data) == 1
        assert data[0]["label"] == "primary"


def test_attachment_add_label_primary_demotes_existing_primary() -> None:
    """--label primary has the same single-primary semantics as --primary.

    iter-01 review caught a divergence between the docstring (which claims
    --primary and --label primary are equivalent) and the implementation
    (which only ran demotion on --primary). Both paths now route through
    link_primary_attachment; this test pins that contract.
    """
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        task_id = _create_task(runner, "Label primary equivalence")

        file_a = Path(tmpdir) / "a.md"
        file_a.write_text("old canonical")
        file_b = Path(tmpdir) / "b.md"
        file_b.write_text("new canonical")

        # First primary via --primary.
        result = runner.invoke(main, ["attachment", "add", task_id, str(file_a), "--primary"])
        assert result.exit_code == 0, result.output

        # Replace via --label primary (the legacy form). Must demote A.
        result = runner.invoke(
            main, ["attachment", "add", task_id, str(file_b), "--label", "primary"]
        )
        assert result.exit_code == 0, result.output

        result = runner.invoke(main, ["attachment", "list", task_id, "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        by_name = {row["filename"]: row for row in data}
        assert by_name["a.md"]["label"] is None
        assert by_name["b.md"]["label"] == "primary"


def test_attachment_add_primary_with_label_other_rejected() -> None:
    """--primary with a non-primary --label exits non-zero with a clear error."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        task_id = _create_task(runner, "Conflict rejection")

        file_a = Path(tmpdir) / "spec.md"
        file_a.write_text("canonical")

        result = runner.invoke(
            main,
            ["attachment", "add", task_id, str(file_a), "--primary", "--label", "draft"],
        )
        assert result.exit_code != 0
        # Error message must mention both flags so user knows what's wrong.
        assert "--primary" in result.output
        assert "--label" in result.output
        # Verify no attachment was linked.
        result = runner.invoke(main, ["attachment", "list", task_id, "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data == []


def test_attachment_add_primary_dump_loads_new_first() -> None:
    """After --primary replaces an older primary, dump puts the new file first."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        task_id = _create_task(runner, "Dump ordering regression")

        file_a = Path(tmpdir) / "old-brief.md"
        file_a.write_text("OLD-CANONICAL-MARKER stale content here")
        file_b = Path(tmpdir) / "new-brief.md"
        file_b.write_text("NEW-CANONICAL-MARKER fresh content here")

        # Attach A as primary; dump should show A first
        result = runner.invoke(main, ["attachment", "add", task_id, str(file_a), "--primary"])
        assert result.exit_code == 0, result.output

        result = runner.invoke(main, ["attachment", "dump", task_id])
        assert result.exit_code == 0
        old_pos = result.output.find("OLD-CANONICAL-MARKER")
        new_pos_first_dump = result.output.find("NEW-CANONICAL-MARKER")
        assert old_pos != -1
        # new file not yet attached
        assert new_pos_first_dump == -1

        # Attach B with --primary; dump should now show B first, A second (no marker)
        result = runner.invoke(main, ["attachment", "add", task_id, str(file_b), "--primary"])
        assert result.exit_code == 0, result.output

        result = runner.invoke(main, ["attachment", "dump", task_id])
        assert result.exit_code == 0
        old_pos = result.output.find("OLD-CANONICAL-MARKER")
        new_pos = result.output.find("NEW-CANONICAL-MARKER")
        assert new_pos != -1, "new content missing from dump"
        # If old content is still in dump body, it must come AFTER new.
        if old_pos != -1:
            assert new_pos < old_pos, (
                "new primary did not sort before demoted old primary in dump output"
            )


def test_attachment_add_primary_json_output() -> None:
    """--primary --json output contains demoted_primaries with int value."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}

        task_id = _create_task(runner, "JSON output shape")

        file_a = Path(tmpdir) / "spec.md"
        file_a.write_text("canonical brief")

        result = runner.invoke(
            main, ["attachment", "add", task_id, str(file_a), "--primary", "--json"]
        )
        assert result.exit_code == 0, result.output
        payload = json.loads(result.output)
        assert "demoted_primaries" in payload
        assert isinstance(payload["demoted_primaries"], int)
        assert payload["demoted_primaries"] == 0


def test_link_primary_attachment_db_helper() -> None:
    """Direct unit test for the db.link_primary_attachment atomic helper.

    Replaces the previous clear_primary_labels unit test (helper removed
    in iter-02 since the CLI is no longer a caller). The atomic helper is
    now the single source of truth for single-primary semantics; this
    test pins its three contracts: demote-existing-primaries, install-
    candidate-as-primary, leave-non-primary-labels-alone.
    """
    from bloon.db import link_primary_attachment

    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_project(conn, "test", "te")
        create_task(conn, "te-1", "Helper unit", "test")

        f1 = Path(tmpdir) / "x.md"
        f1.write_bytes(b"x content")
        f2 = Path(tmpdir) / "y.md"
        f2.write_bytes(b"y content")
        f3 = Path(tmpdir) / "z.md"
        f3.write_bytes(b"z content")
        h1, _, _ = add_attachment(conn, f1, db_path)
        h2, _, _ = add_attachment(conn, f2, db_path)
        h3, _, _ = add_attachment(conn, f3, db_path)
        # Set up two primaries plus one non-primary label (simulates legacy
        # dirty state).
        link_attachment(conn, "te-1", h1, "primary", "x.md", "text/markdown")
        link_attachment(conn, "te-1", h2, "primary", "y.md", "text/markdown")
        link_attachment(conn, "te-1", h3, "notes", "z.md", "text/markdown")

        # Promote a brand new file (h4) atomically.
        f4 = Path(tmpdir) / "w.md"
        f4.write_bytes(b"w content")
        h4, _, _ = add_attachment(conn, f4, db_path)
        demoted = link_primary_attachment(conn, "te-1", h4, "w.md", "text/markdown")
        assert demoted == 2

        rows = get_task_attachments(conn, "te-1")
        by_hash = {row["hash"]: row for row in rows}
        assert by_hash[h1]["label"] is None
        assert by_hash[h2]["label"] is None
        assert by_hash[h3]["label"] == "notes"
        assert by_hash[h4]["label"] == "primary"

        # Re-linking the already-primary file is a no-op demotion.
        assert link_primary_attachment(conn, "te-1", h4, "w.md", "text/markdown") == 0


# =============================================================================
# Security regression: attachment export (path traversal + symlink follow)
# =============================================================================


def _attach_stdin(runner, task_id, name, content=b"payload-bytes"):
    """Attach ``content`` to ``task_id`` under a chosen (untrusted) filename."""
    result = runner.invoke(
        main, ["attachment", "add", task_id, "--stdin", "--name", name], input=content
    )
    assert result.exit_code == 0, result.output
    listed = runner.invoke(main, ["attachment", "list", task_id, "--json"])
    return json.loads(listed.output)[0]["hash"]


def test_export_to_directory_sanitizes_a_traversal_filename():
    """A stored ``../../x`` name must not escape the destination directory."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path), "BLOON_SUPPRESS_CLOUD_WARN": "1"}

        result = runner.invoke(main, ["add", "T", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)
        file_hash = _attach_stdin(runner, task_id, "../../escaped.txt")

        dest_dir = Path(tmpdir) / "outbox"
        dest_dir.mkdir()
        result = runner.invoke(
            main, ["attachment", "export", file_hash, str(dest_dir), "--task", task_id]
        )
        assert result.exit_code == 0, result.output

        # Nothing lands above the destination directory.
        assert not (Path(tmpdir) / "escaped.txt").exists()
        assert not (dest_dir.parent / "escaped.txt").exists()
        # The file is confined to the destination, under a bare basename.
        assert (dest_dir / "escaped.txt").read_bytes() == b"payload-bytes"


def test_export_to_directory_rejects_an_absolute_path_filename():
    """A stored absolute name must not discard the destination directory."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path), "BLOON_SUPPRESS_CLOUD_WARN": "1"}

        result = runner.invoke(main, ["add", "T", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)

        outside = Path(tmpdir) / "outside"
        outside.mkdir()
        abs_name = str(outside / "pwned.txt")
        file_hash = _attach_stdin(runner, task_id, abs_name)

        dest_dir = Path(tmpdir) / "outbox"
        dest_dir.mkdir()
        result = runner.invoke(
            main, ["attachment", "export", file_hash, str(dest_dir), "--task", task_id]
        )
        assert result.exit_code == 0, result.output

        assert not (outside / "pwned.txt").exists()
        assert (dest_dir / "pwned.txt").read_bytes() == b"payload-bytes"


def test_export_force_does_not_follow_a_preexisting_symlink():
    """``--force`` must replace a planted symlink, never write through it."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path), "BLOON_SUPPRESS_CLOUD_WARN": "1"}

        result = runner.invoke(main, ["add", "T", "-p", "test", "--prefix", "te"])
        task_id = _extract_task_id(result.output)
        file_hash = _attach_stdin(runner, task_id, "brief.txt", content=b"NEWDATA")

        secret = Path(tmpdir) / "secret.txt"
        secret.write_bytes(b"SECRET")
        link = Path(tmpdir) / "link.txt"
        link.symlink_to(secret)

        result = runner.invoke(main, ["attachment", "export", file_hash, str(link), "--force"])
        assert result.exit_code == 0, result.output

        # The symlink target is untouched; the link entry itself was replaced.
        assert secret.read_bytes() == b"SECRET"
        assert not link.is_symlink()
        assert link.read_bytes() == b"NEWDATA"


# =============================================================================
# Security regression: read-only surfaces do not create files/ beside the DB
# =============================================================================


def test_get_files_dir_create_false_does_not_mkdir():
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        got = get_files_dir(db_path, create=False)
        assert got == db_path.parent / "files"
        assert not got.exists()


def test_get_attachment_content_missing_external_file_does_not_create_files_dir():
    """Reading a gone external blob returns None without a filesystem side effect."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        big = Path(tmpdir) / "big.bin"
        big.write_bytes(b"x" * (ATTACHMENT_THRESHOLD + 1))
        file_hash, _size, _new = add_attachment(conn, big, db_path)

        files_dir = db_path.parent / "files"
        assert files_dir.exists()  # the write path created it

        # Simulate the external blob having gone missing, directory and all.
        import shutil

        shutil.rmtree(files_dir)

        content = get_attachment_content(conn, file_hash, db_path)
        assert content is None
        assert not files_dir.exists()  # the read path must not re-create it


# =============================================================================
# Storage durability and --move source safety
# =============================================================================


def _external_db(tmpdir: str):
    db_path = Path(tmpdir) / "test.db"
    conn = get_connection(db_path)
    init_db(conn)
    return conn, db_path


def _leftover_temp_files(db_path: Path) -> list[Path]:
    files_dir = db_path.parent / "files"
    if not files_dir.exists():
        return []
    return [p for p in files_dir.iterdir() if ".tmp." in p.name]


def test_missing_external_blob_is_restored_from_file_input():
    """A metadata row without its blob is repaired when the file is attached again."""
    with tempfile.TemporaryDirectory() as tmpdir:
        conn, db_path = _external_db(tmpdir)
        content = b"r" * (ATTACHMENT_THRESHOLD + 10)
        source = Path(tmpdir) / "large.bin"
        source.write_bytes(content)

        file_hash, _, _ = add_attachment(conn, source, db_path)
        (get_files_dir(db_path) / file_hash).unlink()
        assert get_attachment_content(conn, file_hash, db_path) is None

        again, size, is_new = add_attachment(conn, source, db_path)

        assert (again, size, is_new) == (file_hash, len(content), False)
        assert get_attachment_content(conn, file_hash, db_path) == content
        assert verify_attachments(conn, db_path) == []
        assert _leftover_temp_files(db_path) == []


def test_corrupt_external_blob_is_restored_from_byte_input():
    """A blob whose bytes no longer match its hash is replaced by supplied bytes."""
    with tempfile.TemporaryDirectory() as tmpdir:
        conn, db_path = _external_db(tmpdir)
        content = b"c" * (ATTACHMENT_THRESHOLD + 10)

        file_hash, _, _ = add_attachment_from_bytes(conn, content, db_path)
        (get_files_dir(db_path) / file_hash).write_bytes(b"corrupted")

        again, _, is_new = add_attachment_from_bytes(conn, content, db_path)

        assert (again, is_new) == (file_hash, False)
        assert get_attachment_content(conn, file_hash, db_path) == content
        assert _leftover_temp_files(db_path) == []


def test_blob_restore_failure_is_reported(monkeypatch):
    """A failed restore raises instead of reporting the content as stored."""
    import bloon.db as db_module

    with tempfile.TemporaryDirectory() as tmpdir:
        conn, db_path = _external_db(tmpdir)
        content = b"f" * (ATTACHMENT_THRESHOLD + 10)
        file_hash, _, _ = add_attachment_from_bytes(conn, content, db_path)
        (get_files_dir(db_path) / file_hash).unlink()

        def failing_replace(src, dst):
            raise OSError("injected rename failure")

        monkeypatch.setattr(db_module.os, "replace", failing_replace)

        with pytest.raises(OSError, match="injected rename failure"):
            add_attachment_from_bytes(conn, content, db_path)
        assert _leftover_temp_files(db_path) == []


def test_new_external_blob_rename_failure_propagates(monkeypatch):
    """A rename failure is not mistaken for a benign collision; nothing is recorded."""
    import bloon.db as db_module

    with tempfile.TemporaryDirectory() as tmpdir:
        conn, db_path = _external_db(tmpdir)
        source = Path(tmpdir) / "large.bin"
        source.write_bytes(b"n" * (ATTACHMENT_THRESHOLD + 10))

        def failing_replace(src, dst):
            raise OSError("injected rename failure")

        monkeypatch.setattr(db_module.os, "replace", failing_replace)

        with pytest.raises(OSError, match="injected rename failure"):
            add_attachment(conn, source, db_path)
        assert not attachment_exists(conn, compute_file_hash(source))
        assert _leftover_temp_files(db_path) == []


def test_stale_blob_without_row_is_replaced_on_new_attachment():
    """A leftover corrupt file at the destination does not satisfy storage."""
    with tempfile.TemporaryDirectory() as tmpdir:
        conn, db_path = _external_db(tmpdir)
        content = b"s" * (ATTACHMENT_THRESHOLD + 10)
        file_hash = compute_bytes_hash(content)
        (get_files_dir(db_path) / file_hash).write_bytes(b"stale")

        _, _, is_new = add_attachment_from_bytes(conn, content, db_path)

        assert is_new is True
        assert get_attachment_content(conn, file_hash, db_path) == content


@pytest.mark.parametrize("size", [64, ATTACHMENT_THRESHOLD + 10])
def test_file_and_byte_inputs_share_identity_across_tasks(size):
    """Identical file and byte inputs resolve to one hash, readable from both tasks."""
    with tempfile.TemporaryDirectory() as tmpdir:
        conn, db_path = _external_db(tmpdir)
        create_project(conn, "test", "te")
        create_task(conn, "te-1", "Task A", "test")
        create_task(conn, "te-2", "Task B", "test")
        content = b"i" * size
        source = Path(tmpdir) / "shared.bin"
        source.write_bytes(content)

        from_file, _, new_file = add_attachment(conn, source, db_path)
        from_bytes, _, new_bytes = add_attachment_from_bytes(conn, content, db_path)
        link_attachment(conn, "te-1", from_file, filename="shared.bin")
        link_attachment(conn, "te-2", from_bytes, filename="shared.bin")

        assert from_file == from_bytes == compute_bytes_hash(content)
        assert (new_file, new_bytes) == (True, False)
        assert conn.execute("SELECT COUNT(*) FROM attachments").fetchone()[0] == 1
        for task_id in ("te-1", "te-2"):
            [linked] = get_task_attachments(conn, task_id)
            assert get_attachment_content(conn, linked["hash"], db_path) == content


def test_cli_move_after_blob_restore_removes_verified_source():
    """--move over a missing blob restores it first, then removes the source."""
    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}
        task_id = _create_task(runner, "Restore then move")
        content = b"m" * (ATTACHMENT_THRESHOLD + 10)
        first = Path(tmpdir) / "first.bin"
        first.write_bytes(content)
        result = runner.invoke(main, ["attachment", "add", task_id, str(first)])
        assert result.exit_code == 0, result.output
        file_hash = compute_bytes_hash(content)
        (db_path.parent / "files" / file_hash).unlink()

        second = Path(tmpdir) / "second.bin"
        second.write_bytes(content)
        result = runner.invoke(main, ["attachment", "add", task_id, str(second), "--move"])

        assert result.exit_code == 0, result.output
        assert not second.exists()
        conn = get_connection(db_path)
        assert get_attachment_content(conn, file_hash, db_path) == content


def test_cli_move_keeps_source_when_storage_fails(monkeypatch):
    """--move keeps the source when the blob cannot be stored."""
    import bloon.db as db_module

    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}
        task_id = _create_task(runner, "Storage failure")
        source = Path(tmpdir) / "large.bin"
        source.write_bytes(b"x" * (ATTACHMENT_THRESHOLD + 10))

        def failing_replace(src, dst):
            raise OSError("injected rename failure")

        monkeypatch.setattr(db_module.os, "replace", failing_replace)
        result = runner.invoke(main, ["attachment", "add", task_id, str(source), "--move"])

        assert result.exit_code != 0
        assert source.exists()


def test_cli_move_keeps_source_when_missing_blob_cannot_be_restored(monkeypatch):
    """--move over a missing blob whose restore fails reports failure and keeps the source."""
    import bloon.db as db_module

    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}
        task_id = _create_task(runner, "Restore failure")
        content = b"y" * (ATTACHMENT_THRESHOLD + 10)
        source = Path(tmpdir) / "large.bin"
        source.write_bytes(content)
        result = runner.invoke(main, ["attachment", "add", task_id, str(source)])
        assert result.exit_code == 0, result.output
        (db_path.parent / "files" / compute_bytes_hash(content)).unlink()

        def failing_replace(src, dst):
            raise OSError("injected rename failure")

        monkeypatch.setattr(db_module.os, "replace", failing_replace)
        result = runner.invoke(main, ["attachment", "add", task_id, str(source), "--move"])

        assert result.exit_code != 0
        assert "injected rename failure" in result.output
        assert source.read_bytes() == content


def test_cli_move_keeps_source_when_linking_fails(monkeypatch):
    """--move keeps the source when the task link cannot be written."""
    import bloon.cli.attachments as attachments_module

    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}
        task_id = _create_task(runner, "Link failure")
        source = Path(tmpdir) / "notes.md"
        source.write_text("notes")

        def failing_link(*args, **kwargs):
            raise RuntimeError("injected link failure")

        monkeypatch.setattr(attachments_module, "link_attachment", failing_link)
        result = runner.invoke(main, ["attachment", "add", task_id, str(source), "--move"])

        assert result.exit_code != 0
        assert source.exists()


def test_cli_move_primary_link_failure_keeps_source_and_previous_primary():
    """A failed primary link keeps the source and the task's existing primary."""
    import sqlite3

    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}
        task_id = _create_task(runner, "Primary link failure")
        old = Path(tmpdir) / "old.md"
        old.write_text("old brief")
        result = runner.invoke(main, ["attachment", "add", task_id, str(old), "--primary"])
        assert result.exit_code == 0, result.output

        raw = sqlite3.connect(db_path)
        raw.execute(
            "CREATE TRIGGER fail_new_link BEFORE INSERT ON task_attachments "
            "WHEN NEW.filename = 'new.md' BEGIN SELECT RAISE(ABORT, 'injected link failure'); END"
        )
        raw.commit()
        raw.close()

        new = Path(tmpdir) / "new.md"
        new.write_text("new brief")
        result = runner.invoke(
            main, ["attachment", "add", task_id, str(new), "--primary", "--move"]
        )

        assert result.exit_code != 0
        assert new.exists()
        result = runner.invoke(main, ["attachment", "list", task_id, "--json"])
        rows = {row["filename"]: row for row in json.loads(result.output)}
        assert set(rows) == {"old.md"}
        assert rows["old.md"]["label"] == "primary"


def test_cli_move_keeps_source_that_changed_during_attach(monkeypatch):
    """--move refuses to delete a source rewritten after its bytes were captured."""
    import bloon.cli.attachments as attachments_module

    runner = CliRunner()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        runner.env = {"BLOON_DB_PATH": str(db_path)}
        task_id = _create_task(runner, "Source change")
        source = Path(tmpdir) / "draft.md"
        source.write_text("first draft")
        real_link = attachments_module.link_attachment

        def link_then_edit(*args, **kwargs):
            real_link(*args, **kwargs)
            source.write_text("second draft, edited during attach")

        monkeypatch.setattr(attachments_module, "link_attachment", link_then_edit)
        result = runner.invoke(
            main, ["attachment", "add", task_id, str(source), "--move", "--json"]
        )

        assert result.exit_code != 0
        assert source.read_text() == "second draft, edited during attach"
        conn = get_connection(db_path)
        [linked] = get_task_attachments(conn, task_id)
        assert get_attachment_content(conn, linked["hash"], db_path) == b"first draft"
