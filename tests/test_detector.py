from __future__ import annotations

import numpy as np

from ppl_counter.detector import _to_numpy


class _FakeTensor:
    def __init__(self, values: np.ndarray) -> None:
        self.values = values
        self.cpu_called = False

    def cpu(self) -> _FakeTensor:
        self.cpu_called = True
        return self

    def numpy(self) -> np.ndarray:
        return self.values


def test_to_numpy_preserves_ndarray() -> None:
    values = np.array([1.0, 2.0], dtype=np.float32)
    assert _to_numpy(values) is values


def test_to_numpy_moves_tensor_to_cpu() -> None:
    expected = np.array([3.0, 4.0], dtype=np.float32)
    tensor = _FakeTensor(expected)
    result = _to_numpy(tensor)
    assert tensor.cpu_called is True
    assert result is expected
