"""Vector space signature and fixed canary probe compatibility gate."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Protocol

from chat_archive.server.semantic.models import (
    CanaryCompatibilityResult,
    EmbeddingPurpose,
    InferencePriority,
    SemanticSpaceMismatchError,
    VectorSpaceSignature,
)

CANARY_PROBE_TEXT = "周末一起去公园散步，顺便带上一壶热茶。"
DEFAULT_CANARY_MIN_COSINE = 0.99


class _CanaryProbeProvider(Protocol):
    @property
    def vector_space_id(self) -> str: ...

    @property
    def dim(self) -> int: ...

    def embed_texts(
        self,
        texts: Sequence[str],
        *,
        purpose: EmbeddingPurpose,
        priority: InferencePriority = "interactive",
    ) -> list[list[float]]: ...


def l2_normalize(vector: Sequence[float]) -> tuple[float, ...]:
    """L2-normalize a vector in pure Python, rejecting empty/zero/non-finite vectors."""
    if not vector:
        raise ValueError("vector must not be empty")
    for val in vector:
        if not math.isfinite(val):
            raise ValueError("vector contains non-finite component")
    norm_sq = math.fsum(v * v for v in vector)
    norm = math.sqrt(norm_sq)
    if norm <= 0.0 or not math.isfinite(norm):
        raise ValueError("cannot L2-normalize zero-norm vector")
    return tuple(float(v) / norm for v in vector)


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    """Compute exact cosine similarity between two equal-length finite vectors."""
    if len(a) != len(b) or not a:
        raise ValueError("vectors must be non-empty and of equal dimension")
    for x, y in zip(a, b, strict=True):
        if not (math.isfinite(x) and math.isfinite(y)):
            raise ValueError("vectors must contain only finite floats")
    norm_a = math.sqrt(math.fsum(x * x for x in a))
    norm_b = math.sqrt(math.fsum(y * y for y in b))
    if norm_a <= 0.0 or norm_b <= 0.0:
        raise ValueError("cosine similarity undefined for zero-norm vector")
    dot = math.fsum(x * y for x, y in zip(a, b, strict=True))
    cos = dot / (norm_a * norm_b)
    return max(-1.0, min(1.0, float(cos)))


def format_vector_space_id(*, model_family: str, dim: int, pooling: str, norm: str) -> str:
    """Format canonical `<model_family>@<dim>:<pooling>:<norm>` vector space identifier."""
    if not model_family or dim <= 0 or not pooling or not norm:
        raise ValueError("invalid vector space metadata")
    return f"{model_family}@{dim}:{pooling}:{norm}"


def build_signature(
    *,
    model_family: str,
    dim: int,
    pooling: str,
    norm: str,
    canary_vector: Sequence[float],
) -> VectorSpaceSignature:
    """Build a normalized `VectorSpaceSignature` from a probe vector."""
    if len(canary_vector) != dim:
        raise ValueError(f"canary_vector length {len(canary_vector)} != dim {dim}")
    normalized = l2_normalize(canary_vector)
    space_id = format_vector_space_id(
        model_family=model_family,
        dim=dim,
        pooling=pooling,
        norm=norm,
    )
    return VectorSpaceSignature(
        vector_space_id=space_id,
        model_family=model_family,
        dim=dim,
        pooling=pooling,
        norm=norm,
        canary_vector=normalized,
    )


def parse_vector_space_id(vector_space_id: str) -> tuple[str, int, str, str]:
    """Parse `<model_family>@<dim>:<pooling>:<norm>` into components."""
    if "@" not in vector_space_id:
        raise ValueError(f"invalid vector_space_id: {vector_space_id!r}")
    model_family, rest = vector_space_id.split("@", 1)
    parts = rest.split(":")
    if len(parts) != 3 or not model_family:
        raise ValueError(f"invalid vector_space_id: {vector_space_id!r}")
    dim = int(parts[0])
    pooling, norm = parts[1], parts[2]
    if dim <= 0 or not pooling or not norm:
        raise ValueError(f"invalid vector_space_id: {vector_space_id!r}")
    return model_family, dim, pooling, norm


def probe_provider(provider: _CanaryProbeProvider) -> VectorSpaceSignature:
    """Embed the fixed privacy-free Chinese canary probe using passage semantics."""
    vectors = provider.embed_texts(
        [CANARY_PROBE_TEXT],
        purpose="passage",
        priority="interactive",
    )
    if len(vectors) != 1:
        raise ValueError("canary probe expected exactly 1 embedding")
    model_family, parsed_dim, pooling, norm = parse_vector_space_id(provider.vector_space_id)
    if parsed_dim != provider.dim:
        raise ValueError("provider dim mismatches vector_space_id dim")
    return build_signature(
        model_family=model_family,
        dim=provider.dim,
        pooling=pooling,
        norm=norm,
        canary_vector=vectors[0],
    )


def verify_compatibility(
    expected: VectorSpaceSignature,
    observed: VectorSpaceSignature,
    *,
    min_cosine: float = DEFAULT_CANARY_MIN_COSINE,
) -> CanaryCompatibilityResult:
    """Verify whether `observed` can safely read/write vectors from `expected` space."""
    if expected.dim != observed.dim:
        return CanaryCompatibilityResult(
            compatible=False,
            reason="dimension_mismatch",
            cosine=None,
            expected_dim=expected.dim,
            observed_dim=observed.dim,
            expected_space_id=expected.vector_space_id,
            observed_space_id=observed.vector_space_id,
        )
    if (
        expected.dim <= 0
        or len(expected.canary_vector) != expected.dim
        or len(observed.canary_vector) != observed.dim
    ):
        return CanaryCompatibilityResult(
            compatible=False,
            reason="invalid_vector",
            cosine=None,
            expected_dim=expected.dim,
            observed_dim=observed.dim,
            expected_space_id=expected.vector_space_id,
            observed_space_id=observed.vector_space_id,
        )
    try:
        cos = cosine_similarity(expected.canary_vector, observed.canary_vector)
    except ValueError:
        return CanaryCompatibilityResult(
            compatible=False,
            reason="invalid_vector",
            cosine=None,
            expected_dim=expected.dim,
            observed_dim=observed.dim,
            expected_space_id=expected.vector_space_id,
            observed_space_id=observed.vector_space_id,
        )

    if cos >= min_cosine:
        return CanaryCompatibilityResult(
            compatible=True,
            reason="ok",
            cosine=cos,
            expected_dim=expected.dim,
            observed_dim=observed.dim,
            expected_space_id=expected.vector_space_id,
            observed_space_id=observed.vector_space_id,
        )
    return CanaryCompatibilityResult(
        compatible=False,
        reason="cosine_below_threshold",
        cosine=cos,
        expected_dim=expected.dim,
        observed_dim=observed.dim,
        expected_space_id=expected.vector_space_id,
        observed_space_id=observed.vector_space_id,
    )


def require_compatible(
    expected: VectorSpaceSignature,
    observed: VectorSpaceSignature,
    *,
    min_cosine: float = DEFAULT_CANARY_MIN_COSINE,
) -> CanaryCompatibilityResult:
    """Verify compatibility or raise `SemanticSpaceMismatchError`."""
    result = verify_compatibility(expected, observed, min_cosine=min_cosine)
    if not result.compatible:
        raise SemanticSpaceMismatchError(
            f"vector space incompatible ({result.reason})",
            expected_space_id=result.expected_space_id,
            observed_space_id=result.observed_space_id,
            expected_dim=result.expected_dim,
            observed_dim=result.observed_dim,
            cosine=result.cosine,
        )
    return result


__all__ = [
    "CANARY_PROBE_TEXT",
    "DEFAULT_CANARY_MIN_COSINE",
    "build_signature",
    "cosine_similarity",
    "format_vector_space_id",
    "l2_normalize",
    "parse_vector_space_id",
    "probe_provider",
    "require_compatible",
    "verify_compatibility",
]
