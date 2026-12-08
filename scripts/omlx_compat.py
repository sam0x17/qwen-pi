"""Local fixes for the pinned oMLX release, without modifying its installation."""
from functools import wraps
from importlib.metadata import version
import logging

import mlx.core as mx


def materialize_qsa_banks(cache_list, stream=None):
    """Detach ephemeral QSA banks from the preceding chunks' raw-key buffers.

    QSA's persisted ``state`` deliberately omits its derived pooled-key bank.
    With skip_logits, the final attention output is unused, so evaluating only
    that state leaves the bank's update graph lazy. Each later update retains
    another full reserved raw-key allocation. Evaluate the derived banks at the
    same chunk boundary, without changing the persisted cache schema.
    """
    banks = []

    def visit(cache):
        if isinstance(cache, (list, tuple)):
            for item in cache:
                visit(item)
            return
        children = getattr(cache, "caches", None)
        if isinstance(children, (list, tuple)):
            visit(children)
        bank = getattr(cache, "_pooled_index_keys", None)
        if isinstance(bank, mx.array):
            banks.append(bank)

    visit(cache_list)
    if banks:
        if stream is None:
            mx.eval(banks)
        else:
            with mx.stream(stream):
                mx.eval(banks)


def apply():
    """Install the 0.8.5 chunk-boundary fix before creating an oMLX engine."""
    installed = version("omlx")
    if installed != "0.8.5":
        raise RuntimeError(
            f"Qwen4 cache compatibility fix requires oMLX 0.8.5, found {installed}; "
            "review the fix before upgrading."
        )
    from omlx.scheduler import Scheduler

    original = Scheduler._maybe_record_fixed_state_bytes
    if getattr(original, "_qwen4_harness_qsa_materialization", False):
        return

    @wraps(original)
    def after_chunk(self, cache_list):
        # In 0.8.5 both external and resumable prefill call this hook after
        # every chunk's public-state eval, even after fixed-state measurement.
        materialize_qsa_banks(cache_list, self._stream)
        return original(self, cache_list)

    after_chunk._qwen4_harness_qsa_materialization = True
    Scheduler._maybe_record_fixed_state_bytes = after_chunk
    logging.getLogger(__name__).info(
        "Qwen4 harness: materializing derived QSA banks after each prefill chunk"
    )
