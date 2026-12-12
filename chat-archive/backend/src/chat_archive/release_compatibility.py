"""Protocol compatibility and graceful 4-tier version-drift assessment (PSU-2.307).

Core principle:
- Never require 1:1 matching between desktop and server product versions.
- Stay compatible whenever possible (including newer server + older client if the
  server's ``contract_version`` and ``min_client_record_model`` still accept the client).
- Only raise/block on genuine protocol incompatibility, distinguishing whether the
  remote server is too old (``REMOTE_RECORD_MODEL_TOO_OLD`` / ``REMOTE_PROTOCOL_INCOMPATIBLE``)
  or the local desktop client is too old (``LOCAL_CLIENT_TOO_OLD``).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from chat_archive.server_updates import DEFAULT_UPGRADE_COMMAND, parse_semver_key

SUPPORTED_CONTRACT_VERSIONS = frozenset({"0.0.1"})
MIN_REQUIRED_RECORD_MODEL = 1
_MAX_SUPPORTED_CONTRACT_KEY = max(parse_semver_key(v) for v in SUPPORTED_CONTRACT_VERSIONS)
_MIN_SUPPORTED_CONTRACT_KEY = min(parse_semver_key(v) for v in SUPPORTED_CONTRACT_VERSIONS)

CompatibilityStatus = Literal[
    "compatible",
    "degraded_compatible",
    "incompatible_remote_too_old",
    "incompatible_local_too_old",
]
CompatibilityAction = Literal["none", "upgrade_remote", "upgrade_local"]


class CompatibilityError(ValueError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class RemoteVersionCompatibility:
    status: CompatibilityStatus
    remote_server_version: str | None
    latest_server_version: str | None
    update_available: bool
    remote_contract_version: str | None
    remote_record_model_version: int | None
    local_record_model_version: int
    min_client_record_model: int | None
    degraded_features: tuple[str, ...]
    recommended_action: CompatibilityAction
    upgrade_command: str | None


def _compare_contract(contract: str) -> Literal["supported", "newer", "older", "unknown"]:
    if contract in SUPPORTED_CONTRACT_VERSIONS:
        return "supported"
    try:
        key = parse_semver_key(contract)
    except ValueError:
        return "unknown"
    if key > _MAX_SUPPORTED_CONTRACT_KEY:
        return "newer"
    if key < _MIN_SUPPORTED_CONTRACT_KEY:
        return "older"
    return "unknown"


def _parse_min_client_record_model(health: Mapping[str, object]) -> int:
    raw = health.get("min_client_record_model", 1)
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        raise CompatibilityError("REMOTE_INVALID_RESPONSE")
    return raw


def check_remote_health(
    health: Mapping[str, object],
    *,
    required_record_model: int = MIN_REQUIRED_RECORD_MODEL,
    local_record_model: int | None = None,
) -> int:
    if isinstance(required_record_model, bool) or required_record_model < 1:
        raise ValueError("required record model must be a positive integer")
    # Old health responses lack these optional declarations. Explicit invalid
    # declarations must never turn into an apparently compatible legacy peer.
    if "status" in health and health["status"] != "ok":
        raise CompatibilityError("REMOTE_INVALID_RESPONSE")
    contract = health.get("contract_version", "0.0.1")
    if not isinstance(contract, str) or not contract:
        raise CompatibilityError("REMOTE_INVALID_RESPONSE")
    if contract not in SUPPORTED_CONTRACT_VERSIONS:
        raise CompatibilityError("REMOTE_PROTOCOL_INCOMPATIBLE")
    model = health.get("record_model_version", 1)
    if isinstance(model, bool) or not isinstance(model, int) or model < 1:
        raise CompatibilityError("REMOTE_INVALID_RESPONSE")
    min_client = _parse_min_client_record_model(health)
    if local_record_model is not None and min_client > local_record_model:
        raise CompatibilityError("LOCAL_CLIENT_TOO_OLD")
    if model < required_record_model:
        raise CompatibilityError("REMOTE_RECORD_MODEL_TOO_OLD")
    return model


def _is_newer_version(candidate: str | None, current: str | None) -> bool:
    if not candidate or not current:
        return False
    try:
        return parse_semver_key(candidate) > parse_semver_key(current)
    except ValueError:
        return False


def _degraded_features_for(remote_model: int, local_model: int) -> tuple[str, ...]:
    if remote_model >= local_model:
        return ()
    missing: list[str] = []
    if remote_model < 2 <= local_model:
        missing.append("富消息渲染与阅读顺序")
    if remote_model < 3 <= local_model:
        missing.append("多账号独立归属")
    if remote_model < 8 <= local_model:
        missing.append("通讯录与头像同步")
    if remote_model < 13 <= local_model:
        missing.append("语音转写同步")
    if remote_model < 14 <= local_model:
        missing.append("合并转发媒体补齐")
    if remote_model < 19 <= local_model:
        missing.append("微信收藏跨端同步")
    if remote_model < 20 <= local_model:
        missing.append("微信原生标签跨端同步")
    return tuple(missing)


def assess_remote_compatibility(
    health: Mapping[str, object] | None,
    *,
    local_record_model: int,
    backend_type: str | None = None,
    latest_server_version: str | None = None,
    required_record_model: int = MIN_REQUIRED_RECORD_MODEL,
    error_code: str | None = None,
) -> RemoteVersionCompatibility:
    """Produce a calm, structured compatibility verdict without raising on drift."""
    remote_version = (
        str(health["server_version"])
        if health is not None and isinstance(health.get("server_version"), str) and health["server_version"]
        else None
    )
    remote_contract = (
        str(health["contract_version"])
        if health is not None and isinstance(health.get("contract_version"), str) and health["contract_version"]
        else None
    )
    raw_model = health.get("record_model_version") if health is not None else None
    remote_model = raw_model if isinstance(raw_model, int) and not isinstance(raw_model, bool) and raw_model >= 1 else None
    raw_min_client = health.get("min_client_record_model") if health is not None else None
    min_client = (
        raw_min_client
        if isinstance(raw_min_client, int) and not isinstance(raw_min_client, bool) and raw_min_client >= 1
        else None
    )
    update_available = _is_newer_version(latest_server_version, remote_version)

    inferred_error = error_code
    if inferred_error is None and health is not None:
        try:
            checked_model = check_remote_health(
                health,
                required_record_model=required_record_model,
                local_record_model=local_record_model,
            )
            remote_model = checked_model
        except CompatibilityError as exc:
            inferred_error = exc.code

    if inferred_error in {"LOCAL_CLIENT_TOO_OLD", "CLIENT_VERSION_TOO_OLD"} or (
        inferred_error == "REMOTE_PROTOCOL_INCOMPATIBLE"
        and remote_contract is not None
        and _compare_contract(remote_contract) == "newer"
    ):
        return RemoteVersionCompatibility(
            status="incompatible_local_too_old",
            remote_server_version=remote_version,
            latest_server_version=latest_server_version,
            update_available=update_available,
            remote_contract_version=remote_contract,
            remote_record_model_version=remote_model,
            local_record_model_version=local_record_model,
            min_client_record_model=min_client,
            degraded_features=(),
            recommended_action="upgrade_local",
            upgrade_command=None,
        )

    if inferred_error in {"REMOTE_RECORD_MODEL_TOO_OLD", "REMOTE_PROTOCOL_INCOMPATIBLE"}:
        return RemoteVersionCompatibility(
            status="incompatible_remote_too_old",
            remote_server_version=remote_version,
            latest_server_version=latest_server_version,
            update_available=True if latest_server_version else update_available,
            remote_contract_version=remote_contract,
            remote_record_model_version=remote_model,
            local_record_model_version=local_record_model,
            min_client_record_model=min_client,
            degraded_features=_degraded_features_for(remote_model or 1, local_record_model),
            recommended_action="upgrade_remote",
            upgrade_command=DEFAULT_UPGRADE_COMMAND,
        )

    # Frozen PostgreSQL v1 is intentionally at record_model_version = 1; never treat it as broken.
    effective_model = remote_model if remote_model is not None else local_record_model
    degraded = (
        ()
        if backend_type == "self_hosted_postgresql"
        else _degraded_features_for(effective_model, local_record_model)
    )
    if degraded:
        return RemoteVersionCompatibility(
            status="degraded_compatible",
            remote_server_version=remote_version,
            latest_server_version=latest_server_version,
            update_available=update_available,
            remote_contract_version=remote_contract or "0.0.1",
            remote_record_model_version=effective_model,
            local_record_model_version=local_record_model,
            min_client_record_model=min_client or 1,
            degraded_features=degraded,
            recommended_action="upgrade_remote",
            upgrade_command=DEFAULT_UPGRADE_COMMAND,
        )

    return RemoteVersionCompatibility(
        status="compatible",
        remote_server_version=remote_version,
        latest_server_version=latest_server_version,
        update_available=update_available,
        remote_contract_version=remote_contract or "0.0.1",
        remote_record_model_version=effective_model,
        local_record_model_version=local_record_model,
        min_client_record_model=min_client or 1,
        degraded_features=(),
        recommended_action="upgrade_remote" if update_available else "none",
        upgrade_command=DEFAULT_UPGRADE_COMMAND if update_available else None,
    )
