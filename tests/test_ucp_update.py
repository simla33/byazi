"""Behavioral vendoring tests; upstream source remains inert fixture data."""
from __future__ import annotations

import importlib.util
import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest import mock

SPEC = importlib.util.spec_from_file_location("update_ucp", Path(__file__).resolve().parents[1] / "scripts/update_ucp.py")
updater = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(updater)
OLD = "1" * 40
NEW = "2" * 40


class UpdaterTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.base = {
            "main.lua": b"header\nplatform = 'unix'\na\nb\nc\nupstream = 1\nreturn plugin\n",
            "LICENSE": b"MIT License\nCopyright upstream\n",
            "README.md": b"Upstream documentation\n",
        }
        self.local = {**self.base,
                      "main.lua": self.base["main.lua"].replace(b"platform = 'unix'", b"platform = 'portable'\npython_helper()"),
                      "windows.lua": b"return native_windows_backend\n"}
        (self.root / updater.PLUGIN).mkdir(parents=True)
        for name, data in self.local.items():
            (self.root / updater.PLUGIN / name).write_bytes(data)
        (self.root / updater.METADATA).parent.mkdir(parents=True)
        (self.root / updater.METADATA).write_bytes(updater.serialize(updater.make_metadata(self.base, self.local, OLD)))
        self.ancestry = mock.patch.object(updater, "require_descendant")
        self.ancestry.start()
        self.addCleanup(self.ancestry.stop)

    def snapshot(self):
        return {p.relative_to(self.root).as_posix(): p.read_bytes()
                for p in self.root.rglob("*") if p.is_file()}

    def candidate(self):
        return {**self.base, "main.lua": self.base["main.lua"].replace(b"upstream = 1", b"upstream = 2")}

    def test_nonconflicting_update_preserves_portability_local_additions_and_license(self):
        self.assertTrue(updater.synchronize(self.root, NEW, update=True, source=self.candidate()))
        self.assertEqual(updater.read_local(self.root), {
            **self.local, "main.lua": self.local["main.lua"].replace(b"upstream = 1", b"upstream = 2")})
        metadata = json.loads((self.root / updater.METADATA).read_bytes())
        self.assertEqual(metadata["revision"], NEW)
        self.assertEqual(updater.restore_base(metadata, updater.read_local(self.root)), self.candidate())
        self.assertFalse(updater.synchronize(self.root))

    def test_conflicting_update_preserves_every_original_byte(self):
        candidate = {**self.base, "main.lua": self.base["main.lua"].replace(b"platform = 'unix'", b"platform = 'new-api'")}
        before = self.snapshot()
        with self.assertRaisesRegex(updater.UpdateError, "conflicts"):
            updater.synchronize(self.root, NEW, update=True, source=candidate)
        self.assertEqual(self.snapshot(), before)

    def test_noop_pin_and_metadata_remain_byte_identical(self):
        before = self.snapshot()
        for _ in range(2):
            self.assertFalse(updater.synchronize(self.root, OLD, update=True, source=self.base))
        self.assertEqual(self.snapshot(), before)

    def test_rejected_ancestry_never_fetches_or_changes_source(self):
        before = self.snapshot()
        with mock.patch.object(updater, "require_descendant", side_effect=updater.UpdateError("behind")), \
                mock.patch.object(updater, "upstream_source") as fetch:
            with self.assertRaisesRegex(updater.UpdateError, "behind"):
                updater.synchronize(self.root, NEW, update=True)
        fetch.assert_not_called()
        self.assertEqual(self.snapshot(), before)

    def test_check_proves_candidate_without_installing_it(self):
        before = self.snapshot()
        self.assertTrue(updater.synchronize(self.root, NEW, source=self.candidate()))
        self.assertEqual(self.snapshot(), before)

    def test_unrecorded_local_changes_are_not_overwritten(self):
        (self.root / updater.PLUGIN / "windows.lua").write_bytes(b"maintainer changes\n")
        before = self.snapshot()
        with self.assertRaisesRegex(updater.UpdateError, "local plugin changed"):
            updater.synchronize(self.root, NEW, update=True, source=self.candidate())
        self.assertEqual(self.snapshot(), before)

    def test_file_removals_additions_and_license_changes_require_review(self):
        candidates = [
            {key: data for key, data in self.base.items() if key != "main.lua"},
            {**self.base, "windows.lua": b"incompatible upstream windows\n"},
            {**self.base, "LICENSE": b"new license\n"},
        ]
        before = self.snapshot()
        for candidate in candidates:
            with self.subTest(candidate=candidate), self.assertRaises(updater.UpdateError):
                updater.synchronize(self.root, NEW, update=True, source=candidate)
            self.assertEqual(self.snapshot(), before)

    def test_failed_metadata_install_rolls_back_whole_plugin(self):
        before = self.snapshot()
        original_replace = os.replace

        def fail_metadata(source, destination):
            if Path(source).name == "metadata":
                raise OSError("injected metadata replacement failure")
            return original_replace(source, destination)

        with mock.patch.object(updater.os, "replace", side_effect=fail_metadata):
            with self.assertRaisesRegex(OSError, "injected"):
                updater.synchronize(self.root, NEW, update=True, source=self.candidate())
        self.assertEqual(self.snapshot(), before)

    def test_failed_plugin_install_restores_original_directory(self):
        before = self.snapshot()
        original_replace = os.replace

        def fail_payload(source, destination):
            if Path(source).name == "plugin":
                raise OSError("injected plugin replacement failure")
            return original_replace(source, destination)

        with mock.patch.object(updater.os, "replace", side_effect=fail_payload):
            with self.assertRaisesRegex(OSError, "injected"):
                updater.synchronize(self.root, NEW, update=True, source=self.candidate())
        self.assertEqual(self.snapshot(), before)

    def test_pin_source_mismatch_preserves_originals(self):
        before = self.snapshot()
        with self.assertRaisesRegex(updater.UpdateError, "pinned commit source differs"):
            updater.synchronize(self.root, OLD, update=True, source=self.candidate())
        self.assertEqual(self.snapshot(), before)

    def test_multiple_adaptations_reverse_after_line_count_changes(self):
        base = b"one\ntwo\nthree\nfour\nfive\nsix\n"
        local = b"one\nnew\nlonger\nthree\nfour\nshort\n"
        upstream = {**self.base, "main.lua": base}
        adapted = {**self.local, "main.lua": local}
        metadata = updater.make_metadata(upstream, adapted, OLD)
        self.assertEqual(updater.restore_base(metadata, adapted), upstream)

    def test_checked_in_snapshot_reconstructs_offline(self):
        root = Path(__file__).resolve().parents[1]
        metadata = json.loads((root / updater.METADATA).read_bytes())
        local = updater.read_local(root)
        base = updater.restore_base(metadata, local)
        self.assertEqual(base["LICENSE"], local["LICENSE"])
        self.assertIn("windows.lua", local)


class UpstreamBoundaryTests(unittest.TestCase):
    def archive(self, members):
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode="w:gz") as archive:
            for name, kind, content in members:
                member = tarfile.TarInfo(name)
                member.type = kind
                member.size = len(content)
                archive.addfile(member, io.BytesIO(content))
        return data.getvalue()

    def test_archive_reads_only_source_without_executing_or_extracting(self):
        prefix = f"ucp.yazi-{OLD}/"
        source = {"main.lua": b"error('must never execute')", "README.md": b"readme", "LICENSE": b"MIT"}
        members = [(prefix + name, tarfile.REGTYPE, content) for name, content in source.items()]
        members.append((prefix + "tests/evil.py", tarfile.REGTYPE, b"raise Exception('never run')"))
        self.assertEqual(updater.unpack_source(self.archive(members), OLD), source)

    def test_archive_rejects_traversal_links_duplicate_names_and_wrong_revision(self):
        prefix = f"ucp.yazi-{OLD}/"
        valid = [(prefix + name, tarfile.REGTYPE, b"data") for name in ("main.lua", "LICENSE", "README.md")]
        bad = [(prefix + "../escape", tarfile.REGTYPE, b"x"),
               (prefix + "link", tarfile.SYMTYPE, b""),
               (prefix + "main.lua", tarfile.REGTYPE, b"duplicate"),
               (f"ucp.yazi-{NEW}/extra", tarfile.REGTYPE, b"x")]
        for member in bad:
            with self.subTest(member=member), self.assertRaises(updater.UpdateError):
                updater.unpack_source(self.archive(valid + [member]), OLD)

    def test_ancestry_rejects_rollback_divergence_and_unverified_merge_base(self):
        for status in ("behind", "diverged", "identical", None):
            with self.subTest(status=status), mock.patch.object(updater, "fetch", return_value=json.dumps({"status": status}).encode()):
                with self.assertRaisesRegex(updater.UpdateError, "refusing rollback/divergence"):
                    updater.require_descendant(OLD, NEW)
        with mock.patch.object(updater, "fetch", return_value=json.dumps({"status": "ahead", "merge_base_commit": {"sha": NEW}}).encode()):
            with self.assertRaises(updater.UpdateError):
                updater.require_descendant(OLD, NEW)
        with mock.patch.object(updater, "fetch", return_value=json.dumps({"status": "ahead", "merge_base_commit": {"sha": OLD}}).encode()):
            updater.require_descendant(OLD, NEW)

    def test_abbreviated_or_ref_revisions_are_rejected(self):
        for value in ("HEAD", "main", "1" * 39, "1" * 41, "../main"):
            with self.subTest(value=value), self.assertRaises(updater.UpdateError):
                updater.revision(value)


if __name__ == "__main__":
    unittest.main()
