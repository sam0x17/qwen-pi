"""Small real-MLX regression for Qwen4's deferred pooled-indexer graph."""
import ast
import gc
from importlib.metadata import distribution
from pathlib import Path
from types import SimpleNamespace
import unittest

import mlx.core as mx

from omlx_compat import materialize_qsa_banks


def upstream_indexer_class():
    # Execute the installed implementation, without importing the entire model
    # stack or loading weights. These two definitions have no model dependency.
    root = Path(distribution("omlx").locate_file("omlx"))
    source = root / "patches/mlx_vlm_qwen4_exp_compat/vendor/mlx_vlm/models/qwen4_exp"
    namespace = {"mx": mx}
    for filename, name in (
        ("qsa_fast.py", "pool_completed_index_keys"),
        ("language.py", "_QSAIndexerCache"),
    ):
        tree = ast.parse((source / filename).read_text())
        node = next(item for item in tree.body if getattr(item, "name", None) == name)
        module = ast.Module(body=[
            ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0),
            node,
        ], type_ignores=[])
        exec(compile(ast.fix_missing_locations(module), str(source / filename), "exec"), namespace)
    return namespace["_QSAIndexerCache"]


class QsaBankTests(unittest.TestCase):
    def test_materialization_bounds_memory_and_preserves_values(self):
        indexer_class = upstream_indexer_class()

        def exercise(fixed):
            gc.collect()
            mx.synchronize()
            mx.clear_cache()
            baseline = mx.get_active_memory()
            cache = indexer_class()
            cache._init_indexer_cache()
            cache.reserve_index_capacity(8192)
            stream = mx.new_stream(mx.gpu)
            with mx.stream(stream):
                for step in range(24):
                    cache.update_indexer(
                        mx.full((1, 256, 128), step, dtype=mx.float16),
                        mx.arange(step * 256, (step + 1) * 256)[None],
                    )
                    cache.pooled_indexer_keys(4, lambda value: value, lambda value, positions: value)
                    # This is the portion included in the persisted QSA state.
                    mx.eval(cache.index_keys, cache.index_position_ids)
                    if fixed:
                        materialize_qsa_banks([SimpleNamespace(caches=[cache])], stream)
                    mx.synchronize(stream)
                    mx.clear_cache()
                retained_bytes = mx.get_active_memory() - baseline
                bank = cache._pooled_index_keys[:, :cache._pooled_index_offset]
                expected = mx.repeat(mx.arange(24, dtype=mx.float16), 64)[None, :, None]
                self.assertTrue(mx.all(bank == expected).item())
            return retained_bytes

        broken = exercise(False)
        fixed = exercise(True)
        # The unpatched 8K-token cache retains ~48MiB after24 chunks. The fixed
        # version holds ~2.5MiB. Leave margin for MLX allocator/version variance.
        self.assertGreater(broken, 32 * 1024**2)
        self.assertLess(fixed, 8 * 1024**2)
        self.assertGreater(broken, fixed * 5)
        print(f"QSA retained memory: unpatched={broken / 1024**2:.2f}MiB; fixed={fixed / 1024**2:.2f}MiB")

    def test_unrelated_caches_are_ignored(self):
        materialize_qsa_banks([None, SimpleNamespace(state=[]), SimpleNamespace(_pooled_index_keys=None)])


if __name__ == "__main__":
    unittest.main()
