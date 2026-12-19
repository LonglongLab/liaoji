"""Read-only zero-PII diagnostics for the self-hosted remote server (PSU-2.337).

Imports strictly from `chat_archive.diagnostics_core` (pure stdlib) — never from
`chat_archive.local` or any desktop/decryption module. Emits only allowlisted
`diag.v1` tokens, version/backend metadata, and in-package stack frames (`chat_archive.*`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

from chat_archive.diagnostics_core import (
    DIAGNOSTIC_SCHEMA_VERSION,
    MAX_BREADCRUMBS,
    MAX_CONTEXT_ENTRIES,
    MAX_CONTEXT_GROUPS,
    MAX_TAG_ENTRIES,
    DiagnosticCheck,
    DiagnosticScalar,
    LastFaultRecorder,
    format_diagnostic_summary_text,
    is_allowed_diagnostic_key,
    sanitize_diagnostic_payload,
    sanitize_diagnostic_token,
)
from chat_archive.version import SERVER_VERSION

SERVER_REMEDIATION_BY_REASON: Final[dict[str, tuple[str, str]]] = {
    "SERVICE_UNAVAILABLE": (
        "元数据服务暂时不可用",
        "服务端元数据存储暂时不可用，请检查服务器容器状态与磁盘后重试。",
    ),
    "REMOTE_BUSY": (
        "服务端正忙于写入任务",
        "另一台设备或后台任务正在写入元数据，请稍后重试。",
    ),
    "SYNC_CONFLICT": (
        "上传批次与服务端游标冲突",
        "批次与服务端记录的上传位置不一致，请核对同步状态或复制脱敏诊断摘要排查。",
    ),
    "BLOB_CONFLICT": (
        "附件对象状态冲突或对象存储暂时不可用",
        "请检查对象存储连接与权限配置，或复制脱敏诊断摘要排查。",
    ),
    "BLOB_INTEGRITY": (
        "附件对象完整性校验未通过",
        "上传或读取的附件校验值不一致，请重试上传并核对对象存储。",
    ),
    "REMOTE_UNAVAILABLE": (
        "服务端状态或鉴权存储暂时不可用",
        "请检查服务端数据目录权限与主密钥文件后重试。",
    ),
    "REMOTE_REAUTH_CONFLICT": (
        "应用锁验证状态发生冲突",
        "请刷新页面后重新验证身份。",
    ),
    "INTERNAL_ERROR": (
        "远程服务处理请求时发生未预期异常",
        "服务端已记录脱敏触发位置与包内调用栈，可先重试或复制诊断摘要排查。",
    ),
}

_SERVER_FALLBACK_REMEDIATION: Final[tuple[str, str]] = (
    "远程服务请求未能完成",
    "本次请求未完成，可先重试；若反复出现，可复制下方脱敏诊断摘要协助排查。",
)


def server_remediation_for_reason(reason_code: str, domain: str = "server") -> tuple[str, str]:
    del domain
    return SERVER_REMEDIATION_BY_REASON.get(reason_code, _SERVER_FALLBACK_REMEDIATION)


def _normalize_storage_backend(backend_type: str | None) -> str:
    lowered = (backend_type or "").lower()
    if "postgres" in lowered:
        return "postgresql"
    if "sqlite" in lowered:
        return "sqlite"
    return "unknown"


class RemoteDiagnosticsService:
    """Build authenticated read-only `diag.v1` summary for self-hosted remote server."""

    def __init__(
        self,
        *,
        fault_recorder: LastFaultRecorder | None = None,
        backend_type: str | None = "self_hosted_sqlite",
        server_version: str = SERVER_VERSION,
        persist_path: Path | None = None,
    ) -> None:
        self._fault_recorder = fault_recorder or LastFaultRecorder(persist_path=persist_path)
        self._storage_backend = _normalize_storage_backend(backend_type)
        self._server_version = sanitize_diagnostic_token(server_version, fallback="unknown")

    @property
    def fault_recorder(self) -> LastFaultRecorder:
        return self._fault_recorder

    def collect_summary(self) -> dict[str, object]:
        last_fault = self._fault_recorder.snapshot()
        storage_check_code = {
            "sqlite": "SQLITE_BACKEND",
            "postgresql": "POSTGRESQL_BACKEND",
        }.get(self._storage_backend, "STORAGE_BACKEND_UNKNOWN")
        checks: list[DiagnosticCheck] = [
            DiagnosticCheck(id="server_storage", status="ok", code=storage_check_code),
            DiagnosticCheck(
                id="last_fault",
                status="fail" if last_fault is not None else "ok",
                code=last_fault.reason_code if last_fault is not None else "NO_RECENT_FAULT",
            ),
        ]

        tags: dict[str, DiagnosticScalar] = {
            "app.deployment": "remote",
            "server.version": self._server_version,
            "storage.backend": self._storage_backend,
        }
        if last_fault is not None:
            tags["fault.domain"] = last_fault.domain
            tags["fault.stage"] = last_fault.stage
            tags["fault.reason_code"] = last_fault.reason_code
            tags["fault.error_code"] = last_fault.error_code
            for key, value in last_fault.extra_tags:
                if len(tags) < MAX_TAG_ENTRIES:
                    tags[key] = value
            fingerprint = [last_fault.domain, last_fault.stage, last_fault.reason_code]
        else:
            tags["fault.domain"] = "doctor"
            tags["fault.reason_code"] = "HEALTH_SUMMARY"
            fingerprint = ["doctor", "remote", "HEALTH_SUMMARY"]

        contexts: dict[str, dict[str, DiagnosticScalar]] = {
            "server": {
                "version": self._server_version,
                "storage_backend": self._storage_backend,
                "persistence": "file" if self._fault_recorder.has_persistence else "memory",
            }
        }
        if last_fault is not None:
            for group, entries in last_fault.extra_contexts:
                merged = dict(contexts.get(group, {}))
                for key, value in entries:
                    if len(merged) < MAX_CONTEXT_ENTRIES:
                        merged[key] = value
                if merged:
                    contexts[group] = merged
            if last_fault.recovered_after_restart:
                meta_ctx = dict(contexts.get("diag_meta", {}))
                meta_ctx["recovered_after_restart"] = True
                contexts["diag_meta"] = meta_ctx

        all_faults = self._fault_recorder.snapshot_all()
        if len(all_faults) > 1:
            recent_map: dict[str, DiagnosticScalar] = {}
            for item in all_faults[1:]:
                key = sanitize_diagnostic_token(item.domain.lower(), fallback="other")
                if is_allowed_diagnostic_key(key) and len(recent_map) < MAX_CONTEXT_ENTRIES:
                    recent_map[key] = item.reason_code
            if recent_map and len(contexts) < MAX_CONTEXT_GROUPS:
                contexts["recent_faults"] = recent_map

        if last_fault is not None and last_fault.breadcrumbs and not last_fault.recovered_after_restart:
            breadcrumbs = [crumb.to_contract() for crumb in last_fault.breadcrumbs]
        else:
            global_crumbs = self._fault_recorder.recent_breadcrumbs(limit=MAX_BREADCRUMBS)
            if global_crumbs:
                breadcrumbs = [crumb.to_contract() for crumb in global_crumbs]
            elif last_fault is not None and last_fault.breadcrumbs:
                breadcrumbs = [crumb.to_contract() for crumb in last_fault.breadcrumbs]
            else:
                breadcrumbs = []

        raw_diag: dict[str, object] = {
            "schema": DIAGNOSTIC_SCHEMA_VERSION,
            "fingerprint": fingerprint,
            "tags": tags,
            "contexts": contexts,
        }
        if breadcrumbs:
            raw_diag["breadcrumbs"] = breadcrumbs

        validated = sanitize_diagnostic_payload(raw_diag)
        if validated is None:
            validated = {
                "schema": DIAGNOSTIC_SCHEMA_VERSION,
                "fingerprint": ["doctor", "remote", "FALLBACK"],
                "tags": {
                    "app.deployment": "remote",
                    "server.version": self._server_version,
                },
            }

        return {
            "diagnostic": validated,
            "checks": [check.to_contract() for check in checks],
            "summary_text": format_diagnostic_summary_text(validated),
            "last_fault": (
                last_fault.to_info_contract(remediation_resolver=server_remediation_for_reason)
                if last_fault is not None
                else None
            ),
        }
