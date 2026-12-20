"""余弦相似度等向量纯函数的属性测试（Hypothesis）。"""

from __future__ import annotations

import pytest
from hypothesis import example, given, strategies as st

from app.services.vector.similarity import cosine_similarity

_finite = st.floats(min_value=-100, max_value=100, allow_nan=False, allow_infinity=False)


@given(
    st.integers(min_value=1, max_value=12).flatmap(
        lambda n: st.tuples(
            st.lists(_finite, min_size=n, max_size=n),
            st.lists(_finite, min_size=n, max_size=n),
        )
    )
)
@example(([1.0, 0.0], [1.0, 0.0]))
@example(([1.0, 2.0], [-1.0, -2.0]))
@example(([1.0], [1.8792520724502222e-160]))
@example(([1.8792520724502222e-160], [1.0]))
def test_cosine_similarity_bounds_and_symmetry(pair: tuple[list[float], list[float]]):
    a, b = pair
    score = cosine_similarity(a, b)
    assert -1.0 - 1e-9 <= score <= 1.0 + 1e-9
    assert score == pytest.approx(cosine_similarity(b, a), abs=1e-9)


@given(st.lists(_finite, max_size=12), _finite)
@example([], 1.0)
@example([0.0, 0.0], 2.0)
def test_cosine_identical_nonzero_vector_is_one(rest: list[float], first: float):
    vector = [first] + rest
    if all(abs(x) < 1e-12 for x in vector):
        vector[0] = 1.0
    assert cosine_similarity(vector, vector) == pytest.approx(1.0, abs=1e-9)


@given(st.integers(min_value=1, max_value=12))
@example(1)
@example(12)
def test_cosine_zero_or_mismatched_vectors_are_zero(n: int):
    zero = [0.0] * n
    assert cosine_similarity(zero, zero) == 0.0
    assert cosine_similarity([1.0] * n, [1.0] * (n + 1)) == 0.0
    assert cosine_similarity([1.0] * (n + 1), [1.0] * n) == 0.0


@given(
    st.lists(_finite, min_size=1, max_size=10),
    st.lists(_finite, min_size=1, max_size=10),
)
@example([1.0, 2.0], [3.0, 4.0])
def test_cosine_negation_flips_sign(a: list[float], b: list[float]):
    if len(a) != len(b):
        return
    negated = [-x for x in b]
    assert cosine_similarity(a, negated) == pytest.approx(-cosine_similarity(a, b), abs=1e-9)
