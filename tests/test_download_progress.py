"""Download progress must preserve cached/resumed bytes and fail on partial files."""
import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

spec = importlib.util.spec_from_file_location("download_model", Path(__file__).resolve().parents[1] / "scripts/download-model.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class RecordingView:
    def __init__(self, total, cached):
        self.total, self.cached, self.bytes, self.network = total, cached, 0, 0
        self.finished = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def advance(self, kind, amount):
        if kind == "bytes":
            self.bytes += amount
        elif kind == "network":
            self.network += amount

    def finish(self):
        self.finished = True


class DownloadTests(unittest.TestCase):
    def fixture(self, destination, *, corrupt=False, fail=False):
        revision = "a" * 40
        self.views = []
        self.calls = []
        cached = destination / "cached.bin"
        partial = destination / "partial.bin"
        cached.write_bytes(b"a" * 40)
        plan = [SimpleNamespace(commit_hash=revision, file_size=40, filename="cached.bin", local_path=cached, will_download=False),
                SimpleNamespace(commit_hash=revision, file_size=60, filename="partial.bin", local_path=partial, will_download=True)]

        def snapshot(**kwargs):
            self.calls.append(kwargs)
            if kwargs.get("dry_run"):
                return plan
            cls = kwargs["tqdm_class"]
            reconstructed = cls(desc="Reconstructing (incomplete total...)", unit="B", total=0)
            network = cls(desc="Downloading bytes", unit="B", total=0)
            files = cls(desc="Fetching 2 files", total=2)
            reconstructed.total += 60
            reconstructed.update(20)  # resume offset is not network transfer
            network.update(40)
            reconstructed.update(40)
            files.update(2)
            if fail:
                raise ConnectionError("simulated disconnect")
            partial.write_bytes(b"b" * (59 if corrupt else 60))
            return str(destination)

        def view_factory(*args):
            view = RecordingView(*args)
            self.views.append(view)
            return view

        return {"repo": "owner/model", "revision": revision}, snapshot, view_factory

    def test_cached_and_resumed_bytes_count_once_and_pin_is_preserved(self):
        with TemporaryDirectory() as folder:
            config, snapshot, view = self.fixture(Path(folder))
            module.download(config, Path(folder), snapshot=snapshot, view_factory=view)
            progress = self.views[0]
            self.assertEqual(progress.total, 100)
            self.assertEqual(progress.cached + progress.bytes, 100)
            self.assertEqual(progress.network, 40)
            self.assertTrue(progress.finished)
            self.assertTrue(all(call["revision"] == config["revision"] for call in self.calls))
            self.assertFalse(any(call.get("force_download") for call in self.calls))

    def test_partial_result_cannot_report_success(self):
        with TemporaryDirectory() as folder:
            config, snapshot, view = self.fixture(Path(folder), corrupt=True)
            with self.assertRaisesRegex(RuntimeError, "incomplete"):
                module.download(config, Path(folder), snapshot=snapshot, view_factory=view)
            self.assertFalse(self.views[0].finished)

    def test_failed_download_keeps_existing_cache_and_does_not_finish_bar(self):
        with TemporaryDirectory() as folder:
            config, snapshot, view = self.fixture(Path(folder), fail=True)
            with self.assertRaises(ConnectionError):
                module.download(config, Path(folder), snapshot=snapshot, view_factory=view)
            self.assertEqual((Path(folder) / "cached.bin").read_bytes(), b"a" * 40)
            self.assertFalse(self.views[0].finished)


if __name__ == "__main__":
    unittest.main()
