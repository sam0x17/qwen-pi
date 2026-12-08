#!/usr/bin/env python3
"""Download the pinned model with one resumable, aggregate progress bar."""
import argparse
import json
import os
import shutil
from pathlib import Path
import sys
import threading
import time


class QuietProgress:
    """The tqdm surface used by the pinned huggingface_hub downloader."""

    def __init__(self, *args, total=None, initial=0, desc="", unit="", **kwargs):
        self.total, self.n, self.desc = total, initial, desc
        self.kind = "network" if desc == "Downloading bytes" else "bytes" if unit == "B" else "files"
        self.started = time.monotonic()

    def update(self, n=1):
        self.n += n or 0

    def refresh(self, *args, **kwargs):
        pass

    def set_description(self, desc, *args, **kwargs):
        self.desc = desc

    set_description_str = set_description

    def set_postfix_str(self, *args, **kwargs):
        pass

    @property
    def format_dict(self):
        return {"rate": self.n / max(time.monotonic() - self.started, 0.001)}

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class DiskCapacityError(RuntimeError):
    pass


def hub_progress_class(view):
    class AggregateProgress(QuietProgress):
        def update(self, n=1):
            super().update(n)
            view.advance(self.kind, n or 0)

    return AggregateProgress


class DownloadProgress:
    def __init__(self, total, cached=0, *, console=None, log_interval=10):
        from rich.console import Console
        from rich.progress import BarColumn, DownloadColumn, Progress, TaskProgressColumn, TextColumn, TimeRemainingColumn

        self.console = console or Console(stderr=True)
        self.total, self.completed, self.network = total, cached, 0
        self.lock = threading.RLock()
        self.started = time.monotonic()
        self.last_log = float("-inf")
        self.last_log_completed = None
        self.log_interval = log_interval
        columns = [BarColumn(bar_width=None), TaskProgressColumn(), DownloadColumn(binary_units=True),
                   TextColumn("{task.fields[rate]}"), TimeRemainingColumn(compact=True)]
        if self.console.width >= 65:
            columns.insert(-1, TextColumn("ETA"))
        if self.console.width >= 80:
            columns.insert(0, TextColumn("[cyan]Qwen[/cyan]"))
        self.progress = Progress(*columns, console=self.console, refresh_per_second=8,
                                 disable=not self.console.is_terminal)
        self.task = self.progress.add_task("Model", total=total, completed=cached, rate="--/s")

    def __enter__(self):
        self.progress.start()
        self.render(force=True)
        return self

    def advance(self, kind, amount):
        with self.lock:
            if kind == "bytes":
                # HF includes resumed partial bytes here. Cached complete files
                # were counted once when the task was created.
                self.completed += amount
            elif kind == "network":
                self.network = max(0, self.network + amount)
            else:
                return
            self.render()

    def render(self, force=False):
        from rich.filesize import decimal

        now = time.monotonic()
        completed = min(self.total, max(0, self.completed))
        rate = self.network / max(now - self.started, 0.001)
        rate_text = f"{decimal(int(rate))}/s" if self.network else "--/s"
        if self.console.width < 65:
            rate_text = rate_text.replace(" ", "")
        self.progress.update(self.task, completed=completed, rate=rate_text)
        if not self.console.is_terminal and (force or now - self.last_log >= self.log_interval):
            percent = 100 * completed / self.total if self.total else 100
            eta_seconds = self.progress.tasks[0].time_remaining
            eta = f"{int(eta_seconds) // 60:02d}:{int(eta_seconds) % 60:02d}" if eta_seconds is not None else "--:--"
            self.console.print(f"Model {percent:5.1f}%  {decimal(completed)} / {decimal(self.total)}  {rate_text}  ETA {eta}",
                               markup=False, highlight=False)
            self.last_log = now
            self.last_log_completed = completed

    def finish(self):
        with self.lock:
            self.completed = self.total
            self.render(force=self.last_log_completed != self.total)

    def __exit__(self, exc_type, *_):
        self.progress.stop()
        if exc_type is not None:
            self.console.print("Download interrupted. Run qwen-pi setup again to resume.", markup=False)


def validate_files(plan):
    for item in plan:
        path = Path(item.local_path)
        if not path.is_file() or path.stat().st_size != item.file_size:
            raise RuntimeError(f"Model file is incomplete: {item.filename}")


def download(config, destination, *, snapshot=None, view_factory=DownloadProgress):
    if snapshot is None:
        from huggingface_hub import snapshot_download
        snapshot = snapshot_download
    arguments = {"repo_id": config["repo"], "revision": config["revision"],
                 "local_dir": destination, "max_workers": 4}
    print(f"Checking model {config['repo']} at {config['revision'][:12]}...", flush=True)
    # A dry run supplies one stable total before any bytes arrive. It also
    # identifies completed cached files, which produce no download callbacks.
    plan = snapshot(**arguments, dry_run=True, tqdm_class=QuietProgress)
    if not plan or any(item.commit_hash != config["revision"] or item.file_size is None for item in plan):
        raise RuntimeError("Could not verify the pinned model's file manifest.")
    total = sum(item.file_size for item in plan)
    cached = sum(item.file_size for item in plan if not item.will_download)
    disk_path = Path(destination)
    while not disk_path.exists():
        disk_path = disk_path.parent
    if total > cached and shutil.disk_usage(disk_path).free < total - cached + 5 * 1024**3:
        raise DiskCapacityError(f"The selected model needs at least {(total - cached) / 1024**3 + 5:.1f} GiB free disk for the remaining download.")
    with view_factory(total, cached) as view:
        snapshot(**arguments, tqdm_class=hub_progress_class(view))
        validate_files(plan)
        view.finish()
    print(f"Model ready: {destination}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true", help="Preview the progress bar without downloading anything")
    args = parser.parse_args()
    if args.demo:
        total = 62_053_000_000
        with DownloadProgress(total, total // 4) as view:
            for _ in range(60):
                view.advance("network", total // 80)
                view.advance("bytes", total // 80)
                time.sleep(0.05)
            view.finish()
        return
    root = Path(__file__).resolve().parents[1]
    from settings import read_settings, model_for
    config = model_for(read_settings())
    runtime = Path(os.environ.get("QWEN_PI_HOME", os.environ.get("QWEN4_HARNESS_HOME",
                   os.environ.get("HARNESS_RUNTIME_DIR", str(Path.home() / ".local/share/qwen-pi"))))).expanduser()
    download(config, runtime / "models" / config["directory"])


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except DiskCapacityError as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
    except Exception as error:
        # Upstream exception text may include temporary signed download URLs.
        print(f"Model download failed ({type(error).__name__}). Downloaded files were kept; run qwen-pi setup to resume.",
              file=sys.stderr)
        sys.exit(1)
