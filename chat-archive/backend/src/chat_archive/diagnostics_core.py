"""Shared zero-PII structured diagnostics core (`diag.v1`, PSU-2.337).

Pure Python standard library with zero imports from `chat_archive.local` or any
desktop/decryption adapter so both the desktop app and the self-hosted remote
server (`chat_archive.server`) share identical zero-PII stack-frame extraction,
field-level resilient scrubbing, multi-slot fault recording, and global
breadcrumbs.
"""

from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import tempfile
import threading
import time
import traceback
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import Final, Literal, cast

DIAGNOSTIC_SCHEMA_VERSION: Final = "diag.v1"

MAX_DIAGNOSTIC_BYTES: Final = 16384
MAX_FINGERPRINT_ITEMS: Final = 6
MAX_TAG_ENTRIES: Final = 24
MAX_CONTEXT_GROUPS: Final = 12
MAX_CONTEXT_ENTRIES: Final = 24
MAX_BREADCRUMBS: Final = 24
MAX_FAULT_SLOTS: Final = 5
MAX_PERSISTED_FAULT_BYTES: Final = 16384

_TOP_LEVEL_KEYS: Final = frozenset({"schema", "fingerprint", "tags", "contexts", "breadcrumbs"})
_BREADCRUMB_KEYS: Final = frozenset({"stage", "status", "ms", "code", "exit_code", "detail"})
_BREADCRUMB_STATUSES: Final = frozenset({"ok", "fail", "skip", "warn", "timeout"})

_KEY_RE: Final = re.compile(r"^[a-z][a-z0-9_.:-]{0,47}$")
_TOKEN_RE: Final = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
_WINDOWS_DRIVE_RE: Final = re.compile(r"^[A-Za-z]:")
_WXID_RE: Final = re.compile(r"^wxid_", re.IGNORECASE)
_LONG_HEX_RE: Final = re.compile(r"^[0-9a-f]{32,}$", re.IGNORECASE)
_CN_PHONE_RE: Final = re.compile(r"^1[3-9]\d{9}$")
_CN_ID_RE: Final = re.compile(r"^\d{17}[\dXx]$")
_ISO_TIMESTAMP_RE: Final = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z$")

DiagnosticScalar = str | int | float | bool | None
BreadcrumbStatus = Literal["ok", "fail", "skip", "warn", "timeout"]
CheckStatus = Literal["ok", "warn", "fail", "skip"]

DEFAULT_PACKAGE_PREFIXES: Final[dict[str, str]] = {
    "chat_archive": "chat_archive",
}

_MAX_STACK_FRAMES: Final[int] = 5
_SPECIFIC_FAULT_MERGE_WINDOW_SECONDS: Final[float] = 30.0
_DOMAIN_FAULT_PROTECT_WINDOW_SECONDS: Final[float] = 600.0
_PROTECTED_FAULT_DOMAINS: Final[frozenset[str]] = frozenset(
    {"key_acquisition", "import", "sync", "export", "storage_reclaim", "server", "media", "update"}
)

IGNORED_HTTP_FAULT_CODES: Final[frozenset[str]] = frozenset(
    {
        "THUMBNAIL_UNAVAILABLE",
        "NOT_FOUND",
        "METHOD_NOT_ALLOWED",
        "PAYLOAD_TOO_LARGE",
        "QUERY_INVALID",
        "CURSOR_INVALID",
        "SNAPSHOT_CLIENT_MUST_CLOSE",
        "IMAGE_KEY_SAMPLE_UNAVAILABLE",
        "UNINSTALL_DECLINED",
        "UNINSTALL_CONFIRMATION_REQUIRED",
        "UNINSTALL_BUSY",
        "KEY_DISPLAY_CANCELLED",
        "KEY_ACQUISITION_CANCELLED",
        "JOB_ALREADY_RUNNING",
        "EXPORT_DELETE_BUSY",
        "UPDATE_RESTART_DECLINED",
        "UPDATE_IN_PROGRESS",
        "REMOTE_NOT_CONFIGURED",
        "TRANSCRIPTION_NOT_CONFIGURED",
        "TRANSCRIPTION_CREDENTIALS_REJECTED",
        "OBJECT_STORAGE_NOT_CONFIGURED",
        "OBJECT_STORAGE_CONFIGURATION_INVALID",
        "BACKUP_NOT_CONFIGURED",
        "BACKUP_CONFIGURATION_INVALID",
        "BACKUP_RETENTION_NEEDS_DELETE",
        "PAIRING_CODE_INVALID",
        "PAIRING_CODE_REJECTED",
        "SHARE_GONE",
        "SHARE_NOT_FOUND",
        "SHARE_LIMIT_EXCEEDED",
        "REMOTE_SIGN_IN_REQUIRED",
        "REMOTE_SIGN_IN_REJECTED",
        "REMOTE_SIGN_IN_THROTTLED",
        "REMOTE_PASSWORD_WEAK",
        "REMOTE_SETUP_CLOSED",
        "REMOTE_REAUTH_REQUIRED",
        "REMOTE_REAUTH_REJECTED",
        "REMOTE_REAUTH_FRESH_REQUIRED",
        "SEMANTIC_DISABLED",
        "SEMANTIC_CONFIG_INVALID",
        "FEEDBACK_UPSTREAM_REJECTED",
        "FEEDBACK_PAYLOAD_TOO_LARGE",
        "UNAUTHORIZED",
        "RATE_LIMITED",
        "REMOTE_ORIGIN_REJECTED",
        "REMOTE_PERMISSION_DENIED",
        "REMOTE_AUTH_REQUIRED",
        "REMOTE_ARCHIVE_NOT_FOUND",
        "SHARE_INCOMPLETE",
        "SHARE_STATE_INVALID",
        "SHARE_UPLOAD_MISMATCH",
        "UPDATE_DISABLED_BY_POLICY",
        "UPDATE_STATE_INVALID",
        "UPDATE_ROLLBACK_UNAVAILABLE",
        "UPDATE_HOST_HELPER_UNAVAILABLE",
        "SEMANTIC_BUSY",
    }
)

_ROUTINE_GET_404_ROUTES: Final[frozenset[str]] = frozenset(
    {
        "/api/v1/sync/health",
        "/api/v1/avatars/{avatar_id}",
        "/api/v1/attachments/{attachment_id}/thumbnail",
        "/api/v1/remote/attachments/{blob_id}/thumbnail-url",
        "/api/v1/favorites/{favorite_id}/attachments/{attachment_id}",
    }
)

_GENERAL_FALLBACK_REMEDIATION: Final[tuple[str, str]] = (
    "操作未能完成",
    "本次操作未完成，可先重试；若反复出现，可复制或提交脱敏诊断摘要协助排查。",
)


def is_allowed_diagnostic_key(key: object) -> bool:
    return isinstance(key, str) and bool(_KEY_RE.match(key))


def is_allowed_diagnostic_token(value: object) -> bool:
    if not isinstance(value, str):
        return False
    if not _TOKEN_RE.match(value):
        return False
    if _WINDOWS_DRIVE_RE.match(value):
        return False
    if _WXID_RE.match(value):
        return False
    if _LONG_HEX_RE.match(value):
        return False
    if _CN_PHONE_RE.match(value):
        return False
    if _CN_ID_RE.match(value):
        return False
    return True


def sanitize_diagnostic_token(value: str | None, *, fallback: str = "unknown") -> str:
    """Coerce an environment string into a safe diag.v1 token or fallback."""
    if not value:
        return fallback
    candidate = re.sub(r"[^A-Za-z0-9_.:-]+", "_", value.strip()).strip("_")[:64]
    return candidate if is_allowed_diagnostic_token(candidate) else fallback


def sanitize_route_stage(route_path: str | None) -> str:
    """Turn a FastAPI route template (never a raw request URL) into a diag.v1 stage token."""
    if not route_path:
        return "http_route"
    cleaned = route_path.strip("/").replace("/", ".").replace("{", "").replace("}", "")
    return sanitize_diagnostic_token(cleaned, fallback="http_route")


def _validate_scalar(value: object) -> tuple[bool, DiagnosticScalar]:
    if value is None or isinstance(value, bool):
        return True, value
    if isinstance(value, (int, float)):
        if not math.isfinite(value):
            return False, None
        return True, value
    if isinstance(value, str):
        if not is_allowed_diagnostic_token(value):
            return False, None
        return True, value
    return False, None


def _validate_scalar_mapping(
    raw: object, *, max_entries: int, require_non_empty: bool = False
) -> dict[str, DiagnosticScalar] | None:
    if not isinstance(raw, Mapping):
        return None
    raw_map = cast(Mapping[object, object], raw)
    if require_non_empty and not raw_map:
        return None
    if len(raw_map) > max_entries:
        return None
    cleaned: dict[str, DiagnosticScalar] = {}
    for key, value in raw_map.items():
        if not is_allowed_diagnostic_key(key):
            return None
        ok, scalar = _validate_scalar(value)
        if not ok:
            return None
        cleaned[str(key)] = scalar
    return cleaned


def _validate_breadcrumb(raw: object) -> dict[str, object] | None:
    if not isinstance(raw, Mapping):
        return None
    raw_map = cast(Mapping[object, object], raw)
    if any(not isinstance(k, str) or k not in _BREADCRUMB_KEYS for k in raw_map):
        return None
    stage = raw_map.get("stage")
    status = raw_map.get("status")
    if not is_allowed_diagnostic_token(stage) or not isinstance(stage, str):
        return None
    if not isinstance(status, str) or status not in _BREADCRUMB_STATUSES:
        return None
    entry: dict[str, object] = {"stage": stage, "status": status}
    ms = raw_map.get("ms")
    if ms is not None:
        if isinstance(ms, bool) or not isinstance(ms, (int, float)) or not math.isfinite(ms) or ms < 0:
            return None
        entry["ms"] = int(round(ms))
    exit_code = raw_map.get("exit_code")
    if exit_code is not None:
        if isinstance(exit_code, bool) or not isinstance(exit_code, int):
            return None
        entry["exit_code"] = exit_code
    code = raw_map.get("code")
    if code is not None:
        if not is_allowed_diagnostic_token(code) or not isinstance(code, str):
            return None
        entry["code"] = code
    detail = raw_map.get("detail")
    if detail is not None:
        if not is_allowed_diagnostic_token(detail) or not isinstance(detail, str):
            return None
        entry["detail"] = detail
    return entry


def validate_diagnostic_payload(raw: object) -> dict[str, object] | None:
    """Strictly validate and normalize a `diag.v1` object; returns None on any violation."""
    if not isinstance(raw, Mapping):
        return None
    raw_map = cast(Mapping[object, object], raw)
    if any(not isinstance(k, str) or k not in _TOP_LEVEL_KEYS for k in raw_map):
        return None
    if raw_map.get("schema") != DIAGNOSTIC_SCHEMA_VERSION:
        return None

    raw_fp = raw_map.get("fingerprint")
    if not isinstance(raw_fp, list):
        return None
    fp_list = cast(list[object], raw_fp)
    if not (1 <= len(fp_list) <= MAX_FINGERPRINT_ITEMS):
        return None
    fingerprint: list[str] = []
    for item in fp_list:
        if not is_allowed_diagnostic_token(item) or not isinstance(item, str):
            return None
        fingerprint.append(item)

    tags = _validate_scalar_mapping(
        raw_map.get("tags"), max_entries=MAX_TAG_ENTRIES, require_non_empty=True
    )
    if tags is None:
        return None

    cleaned: dict[str, object] = {
        "schema": DIAGNOSTIC_SCHEMA_VERSION,
        "fingerprint": fingerprint,
        "tags": tags,
    }

    if "contexts" in raw_map and raw_map["contexts"] is not None:
        raw_contexts = raw_map["contexts"]
        if not isinstance(raw_contexts, Mapping):
            return None
        raw_ctx_map = cast(Mapping[object, object], raw_contexts)
        if len(raw_ctx_map) > MAX_CONTEXT_GROUPS:
            return None
        contexts: dict[str, dict[str, DiagnosticScalar]] = {}
        for group_key, group_val in raw_ctx_map.items():
            if not is_allowed_diagnostic_key(group_key):
                return None
            clean_group = _validate_scalar_mapping(
                group_val, max_entries=MAX_CONTEXT_ENTRIES, require_non_empty=False
            )
            if clean_group is None:
                return None
            if clean_group:
                contexts[str(group_key)] = clean_group
        if contexts:
            cleaned["contexts"] = contexts

    if "breadcrumbs" in raw_map and raw_map["breadcrumbs"] is not None:
        raw_crumbs = raw_map["breadcrumbs"]
        if not isinstance(raw_crumbs, list):
            return None
        crumbs_list = cast(list[object], raw_crumbs)
        if len(crumbs_list) > MAX_BREADCRUMBS:
            return None
        crumbs: list[dict[str, object]] = []
        for item in crumbs_list:
            clean_crumb = _validate_breadcrumb(item)
            if clean_crumb is None:
                return None
            crumbs.append(clean_crumb)
        if crumbs:
            cleaned["breadcrumbs"] = crumbs

    encoded = json.dumps(cleaned, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    if len(encoded) > MAX_DIAGNOSTIC_BYTES:
        return None
    return cleaned


def _encoded_size(payload: Mapping[str, object]) -> int:
    return len(json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("utf-8"))


def sanitize_diagnostic_payload(raw: object) -> dict[str, object] | None:
    """Field-level resilient scrubbing for outgoing `diag.v1` envelopes (PSU-2.337).

    Drops individual invalid keys/values/breadcrumbs and records
    `contexts.diag_meta.dropped_fields` instead of collapsing the entire
    diagnostic summary to a bare `FALLBACK`. Returns None only if the top-level
    skeleton (`schema`, `fingerprint`, or `tags`) cannot be salvaged.
    """
    if not isinstance(raw, Mapping):
        return None
    raw_map = cast(Mapping[object, object], raw)
    if raw_map.get("schema") != DIAGNOSTIC_SCHEMA_VERSION:
        return None

    dropped = sum(1 for k in raw_map if not isinstance(k, str) or k not in _TOP_LEVEL_KEYS)

    raw_fp = raw_map.get("fingerprint")
    if not isinstance(raw_fp, list):
        return None
    fingerprint: list[str] = []
    for item in cast(list[object], raw_fp):
        if len(fingerprint) >= MAX_FINGERPRINT_ITEMS:
            dropped += 1
            continue
        if isinstance(item, str) and is_allowed_diagnostic_token(item):
            fingerprint.append(item)
        else:
            dropped += 1
    if not fingerprint:
        return None

    raw_tags = raw_map.get("tags")
    if not isinstance(raw_tags, Mapping):
        return None
    tags: dict[str, DiagnosticScalar] = {}
    for key, value in cast(Mapping[object, object], raw_tags).items():
        if len(tags) >= MAX_TAG_ENTRIES:
            dropped += 1
            continue
        if not is_allowed_diagnostic_key(key):
            dropped += 1
            continue
        ok, scalar = _validate_scalar(value)
        if not ok:
            dropped += 1
            continue
        tags[str(key)] = scalar
    if not tags:
        return None

    contexts: dict[str, dict[str, DiagnosticScalar]] = {}
    raw_contexts = raw_map.get("contexts")
    if isinstance(raw_contexts, Mapping):
        for group_key, group_val in cast(Mapping[object, object], raw_contexts).items():
            if not is_allowed_diagnostic_key(group_key) or not isinstance(group_val, Mapping):
                dropped += 1
                continue
            if len(contexts) >= MAX_CONTEXT_GROUPS and str(group_key) not in contexts:
                dropped += 1
                continue
            clean_group: dict[str, DiagnosticScalar] = {}
            for key, value in cast(Mapping[object, object], group_val).items():
                if len(clean_group) >= MAX_CONTEXT_ENTRIES:
                    dropped += 1
                    continue
                if not is_allowed_diagnostic_key(key):
                    dropped += 1
                    continue
                ok, scalar = _validate_scalar(value)
                if not ok:
                    dropped += 1
                    continue
                clean_group[str(key)] = scalar
            if clean_group:
                contexts[str(group_key)] = clean_group
    elif raw_contexts is not None:
        dropped += 1

    crumbs: list[dict[str, object]] = []
    raw_crumbs = raw_map.get("breadcrumbs")
    if isinstance(raw_crumbs, list):
        for item in cast(list[object], raw_crumbs):
            if len(crumbs) >= MAX_BREADCRUMBS:
                dropped += 1
                continue
            clean_crumb = _validate_breadcrumb(item)
            if clean_crumb is None:
                dropped += 1
                continue
            crumbs.append(clean_crumb)
    elif raw_crumbs is not None:
        dropped += 1

    if dropped > 0:
        if "diag_meta" in contexts:
            if len(contexts["diag_meta"]) < MAX_CONTEXT_ENTRIES or "dropped_fields" in contexts["diag_meta"]:
                contexts["diag_meta"]["dropped_fields"] = dropped
        elif len(contexts) < MAX_CONTEXT_GROUPS:
            contexts["diag_meta"] = {"dropped_fields": dropped}

    cleaned: dict[str, object] = {
        "schema": DIAGNOSTIC_SCHEMA_VERSION,
        "fingerprint": fingerprint,
        "tags": tags,
    }
    if contexts:
        cleaned["contexts"] = contexts
    if crumbs:
        cleaned["breadcrumbs"] = crumbs

    # Trim oldest breadcrumbs first, then non-critical trailing contexts if byte budget is exceeded.
    while _encoded_size(cleaned) > MAX_DIAGNOSTIC_BYTES and crumbs:
        crumbs.pop(0)
        if not crumbs:
            cleaned.pop("breadcrumbs", None)
    protected_groups = {"os", "app", "server", "exception", "diag_meta"}
    while _encoded_size(cleaned) > MAX_DIAGNOSTIC_BYTES and contexts:
        removable = [g for g in contexts if g not in protected_groups]
        target = removable[-1] if removable else next(reversed(contexts))
        contexts.pop(target, None)
        if not contexts:
            cleaned.pop("contexts", None)

    return validate_diagnostic_payload(cleaned)


def _format_scalar(value: object) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def format_diagnostic_summary_text(raw: Mapping[str, object]) -> str:
    """Render a zero-PII plain-text diagnostic summary matching Feedback Factory."""
    diag = validate_diagnostic_payload(raw)
    if diag is None:
        return ""
    fingerprint = cast(list[str], diag["fingerprint"])
    tags = cast(dict[str, DiagnosticScalar], diag["tags"])
    lines: list[str] = [
        f"[Diagnostic {diag['schema']}]",
        f"Fingerprint: {' / '.join(fingerprint)}",
    ]
    if tags:
        lines.append("Tags: " + ", ".join(f"{k}={_format_scalar(v)}" for k, v in tags.items()))
    raw_contexts = diag.get("contexts")
    if isinstance(raw_contexts, dict):
        for group, fields in cast(dict[str, dict[str, DiagnosticScalar]], raw_contexts).items():
            if fields:
                lines.append(
                    f"Context[{group}]: "
                    + ", ".join(f"{k}={_format_scalar(v)}" for k, v in fields.items())
                )
    raw_crumbs = diag.get("breadcrumbs")
    if isinstance(raw_crumbs, list) and raw_crumbs:
        lines.append("Steps:")
        for index, item in enumerate(cast(list[dict[str, object]], raw_crumbs), start=1):
            meta: list[str] = []
            if isinstance(item.get("ms"), int):
                meta.append(f"{item['ms']}ms")
            if isinstance(item.get("exit_code"), int):
                meta.append(f"exit={item['exit_code']}")
            if isinstance(item.get("code"), str):
                meta.append(str(item["code"]))
            if isinstance(item.get("detail"), str):
                meta.append(str(item["detail"]))
            suffix = f" ({', '.join(meta)})" if meta else ""
            lines.append(f"{index}. {item['stage']}: {item['status']}{suffix}")
    return "\n".join(lines)


@dataclass(frozen=True)
class DiagnosticBreadcrumb:
    stage: str
    status: BreadcrumbStatus
    ms: int | None = None
    code: str | None = None
    exit_code: int | None = None
    detail: str | None = None

    def to_contract(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "stage": sanitize_diagnostic_token(self.stage),
            "status": self.status,
        }
        if self.ms is not None and self.ms >= 0:
            payload["ms"] = int(self.ms)
        if self.code is not None:
            payload["code"] = sanitize_diagnostic_token(self.code)
        if self.exit_code is not None:
            payload["exit_code"] = int(self.exit_code)
        if self.detail is not None:
            payload["detail"] = sanitize_diagnostic_token(self.detail)
        return payload

    @classmethod
    def from_contract(cls, raw: object) -> DiagnosticBreadcrumb | None:
        cleaned = _validate_breadcrumb(raw)
        if cleaned is None:
            return None
        return cls(
            stage=str(cleaned["stage"]),
            status=cast(BreadcrumbStatus, cleaned["status"]),
            ms=cast(int | None, cleaned.get("ms")),
            code=cast(str | None, cleaned.get("code")),
            exit_code=cast(int | None, cleaned.get("exit_code")),
            detail=cast(str | None, cleaned.get("detail")),
        )


@dataclass(frozen=True)
class DiagnosticCheck:
    id: str
    status: CheckStatus
    code: str

    def to_contract(self) -> dict[str, str]:
        return {
            "id": sanitize_diagnostic_token(self.id),
            "status": self.status,
            "code": sanitize_diagnostic_token(self.code),
        }


def _format_package_module_frame(
    module_name: str,
    func_name: str,
    lineno: int | None,
    *,
    package_prefixes: Mapping[str, str] = DEFAULT_PACKAGE_PREFIXES,
) -> str | None:
    """Format a validated in-package module name into a zero-PII `diag.v1` frame token."""
    short_mod: str | None = None
    for pkg, short_prefix in package_prefixes.items():
        if module_name == pkg:
            short_mod = short_prefix
            break
        if module_name.startswith(f"{pkg}."):
            suffix = module_name[len(pkg) + 1 :]
            short_mod = suffix if pkg == "chat_archive" else f"{short_prefix}.{suffix}"
            break
    if short_mod is None:
        return None
    raw_func = func_name.strip()
    if raw_func.startswith("<") and raw_func.endswith(">"):
        raw_func = raw_func[1:-1]
    clean_func = re.sub(r"[^A-Za-z0-9_.-]+", "_", raw_func) or "fn"
    line_suffix = f":{lineno}" if isinstance(lineno, int) and lineno > 0 else ""
    tail = f":{clean_func}{line_suffix}"
    max_mod_len = max(8, 64 - len(tail))
    if len(short_mod) > max_mod_len:
        parts = short_mod.split(".")
        kept: list[str] = []
        total = 0
        for part in reversed(parts):
            extra = len(part) + (1 if kept else 0)
            if total + extra > max_mod_len and kept:
                break
            kept.append(part)
            total += extra
        short_mod = ".".join(reversed(kept))[-max_mod_len:]
    candidate = f"{short_mod}{tail}"[:64]
    token = sanitize_diagnostic_token(candidate, fallback="")
    return token if token and is_allowed_diagnostic_token(token) else None


def _extract_package_frames(
    tb: TracebackType | None,
    *,
    limit: int = _MAX_STACK_FRAMES,
    package_prefixes: Mapping[str, str] = DEFAULT_PACKAGE_PREFIXES,
) -> tuple[str, ...]:
    """Return up to `limit` sanitized in-package stack frames, innermost raise site first."""
    if tb is None or limit <= 0:
        return ()
    try:
        walked = list(traceback.walk_tb(tb))
    except Exception:
        return ()
    frames: list[str] = []
    for frame, lineno in reversed(walked):
        raw_mod = frame.f_globals.get("__name__")
        if not isinstance(raw_mod, str):
            continue
        token = _format_package_module_frame(
            raw_mod, frame.f_code.co_name, lineno, package_prefixes=package_prefixes
        )
        if token is None:
            continue
        if frames and frames[-1] == token:
            continue
        frames.append(token)
        if len(frames) >= limit:
            break
    return tuple(frames)


def extract_exception_diagnostic_fields(
    exc: BaseException | None,
    *,
    package_prefixes: Mapping[str, str] = DEFAULT_PACKAGE_PREFIXES,
) -> dict[str, DiagnosticScalar]:
    """Extract strictly allowlisted scalar metadata and zero-PII in-package stack frames.

    Never reads `str(exc)`, `exc.args`, source code lines, or host file paths (NFR-SEC-004).
    """
    if exc is None:
        return {}
    fields: dict[str, DiagnosticScalar] = {
        "exc_type": sanitize_diagnostic_token(type(exc).__name__, fallback="Exception"),
    }
    outer_frames = _extract_package_frames(exc.__traceback__, package_prefixes=package_prefixes)
    if outer_frames:
        fields["origin"] = outer_frames[0]
        for idx, frame in enumerate(outer_frames):
            fields[f"frame_{idx}"] = frame
    current: BaseException | None = exc
    depth = 0
    while current is not None and depth < 4:
        if depth > 0:
            if "cause_type" not in fields:
                fields["cause_type"] = sanitize_diagnostic_token(
                    type(current).__name__, fallback="Exception"
                )
            if "cause_origin" not in fields:
                cause_frames = _extract_package_frames(
                    current.__traceback__, limit=1, package_prefixes=package_prefixes
                )
                if cause_frames:
                    fields["cause_origin"] = cause_frames[0]
        if isinstance(current, OSError):
            errno_val = current.errno
            if isinstance(errno_val, int) and not isinstance(errno_val, bool) and "os_errno" not in fields:
                fields["os_errno"] = errno_val
            winerror_val = getattr(current, "winerror", None)
            if (
                isinstance(winerror_val, int)
                and not isinstance(winerror_val, bool)
                and "winerror" not in fields
            ):
                fields["winerror"] = winerror_val
        if isinstance(current, sqlite3.Error):
            sqlite_code = getattr(current, "sqlite_errorcode", None)
            if (
                isinstance(sqlite_code, int)
                and not isinstance(sqlite_code, bool)
                and "sqlite_code" not in fields
            ):
                fields["sqlite_code"] = sqlite_code
            sqlite_name = getattr(current, "sqlite_errorname", None)
            if isinstance(sqlite_name, str) and "sqlite_name" not in fields:
                fields["sqlite_name"] = sanitize_diagnostic_token(sqlite_name, fallback="SQLITE_ERROR")
        next_exc = current.__cause__
        if next_exc is None and not current.__suppress_context__:
            next_exc = current.__context__
        if next_exc is current:
            break
        current = next_exc
        depth += 1
    return fields


RemediationResolver = Callable[[str, str], tuple[str, str]]


def _default_remediation(reason_code: str, domain: str) -> tuple[str, str]:
    del reason_code, domain
    return _GENERAL_FALLBACK_REMEDIATION


@dataclass(frozen=True)
class LastFaultRecord:
    domain: str
    stage: str
    reason_code: str
    error_code: str
    occurred_at: str
    breadcrumbs: tuple[DiagnosticBreadcrumb, ...] = ()
    extra_tags: tuple[tuple[str, DiagnosticScalar], ...] = ()
    extra_contexts: tuple[tuple[str, tuple[tuple[str, DiagnosticScalar], ...]], ...] = ()
    recovered_after_restart: bool = False

    def to_info_contract(
        self,
        *,
        remediation_resolver: RemediationResolver | None = None,
    ) -> dict[str, str]:
        resolve = remediation_resolver or _default_remediation
        title, hint = resolve(self.reason_code, self.domain)
        return {
            "domain": self.domain,
            "stage": self.stage,
            "reason_code": self.reason_code,
            "error_code": self.error_code,
            "remediation_title": title,
            "remediation_hint": hint,
            "occurred_at": self.occurred_at,
        }

    def to_persisted_dict(self) -> dict[str, object]:
        return {
            "domain": self.domain,
            "stage": self.stage,
            "reason_code": self.reason_code,
            "error_code": self.error_code,
            "occurred_at": self.occurred_at,
            "breadcrumbs": [crumb.to_contract() for crumb in self.breadcrumbs],
            "extra_tags": {k: v for k, v in self.extra_tags},
            "extra_contexts": {
                group: {k: v for k, v in entries} for group, entries in self.extra_contexts
            },
        }

    @classmethod
    def from_persisted_dict(
        cls,
        raw: object,
        *,
        recovered_after_restart: bool = True,
    ) -> LastFaultRecord | None:
        if not isinstance(raw, Mapping):
            return None
        raw_map = cast(Mapping[object, object], raw)
        domain = raw_map.get("domain")
        stage = raw_map.get("stage")
        reason_code = raw_map.get("reason_code")
        error_code = raw_map.get("error_code")
        occurred_at = raw_map.get("occurred_at")
        if not (
            isinstance(domain, str)
            and is_allowed_diagnostic_token(domain)
            and isinstance(stage, str)
            and is_allowed_diagnostic_token(stage)
            and isinstance(reason_code, str)
            and is_allowed_diagnostic_token(reason_code)
            and isinstance(error_code, str)
            and is_allowed_diagnostic_token(error_code)
            and isinstance(occurred_at, str)
            and bool(_ISO_TIMESTAMP_RE.match(occurred_at))
        ):
            return None
        crumbs: list[DiagnosticBreadcrumb] = []
        raw_crumbs = raw_map.get("breadcrumbs")
        if isinstance(raw_crumbs, list):
            for item in cast(list[object], raw_crumbs)[:MAX_BREADCRUMBS]:
                crumb = DiagnosticBreadcrumb.from_contract(item)
                if crumb is not None:
                    crumbs.append(crumb)
        tags: list[tuple[str, DiagnosticScalar]] = []
        raw_tags = raw_map.get("extra_tags")
        if isinstance(raw_tags, Mapping):
            for key, value in cast(Mapping[object, object], raw_tags).items():
                if len(tags) >= MAX_TAG_ENTRIES:
                    break
                if is_allowed_diagnostic_key(key):
                    ok, scalar = _validate_scalar(value)
                    if ok:
                        tags.append((str(key), scalar))
        contexts: list[tuple[str, tuple[tuple[str, DiagnosticScalar], ...]]] = []
        raw_contexts = raw_map.get("extra_contexts")
        if isinstance(raw_contexts, Mapping):
            for group, entries in cast(Mapping[object, object], raw_contexts).items():
                if len(contexts) >= MAX_CONTEXT_GROUPS:
                    break
                if not is_allowed_diagnostic_key(group) or not isinstance(entries, Mapping):
                    continue
                group_items: list[tuple[str, DiagnosticScalar]] = []
                for key, value in cast(Mapping[object, object], entries).items():
                    if len(group_items) >= MAX_CONTEXT_ENTRIES:
                        break
                    if is_allowed_diagnostic_key(key):
                        ok, scalar = _validate_scalar(value)
                        if ok:
                            group_items.append((str(key), scalar))
                if group_items:
                    contexts.append((str(group), tuple(group_items)))
        return cls(
            domain=domain,
            stage=stage,
            reason_code=reason_code,
            error_code=error_code,
            occurred_at=occurred_at,
            breadcrumbs=tuple(crumbs),
            extra_tags=tuple(tags),
            extra_contexts=tuple(contexts),
            recovered_after_restart=recovered_after_restart,
        )


def _merge_context_tuples(
    existing: tuple[tuple[str, tuple[tuple[str, DiagnosticScalar], ...]], ...],
    incoming: Sequence[tuple[str, tuple[tuple[str, DiagnosticScalar], ...]]],
) -> tuple[tuple[str, tuple[tuple[str, DiagnosticScalar], ...]], ...]:
    merged_groups: dict[str, dict[str, DiagnosticScalar]] = {
        group: dict(entries) for group, entries in existing
    }
    for group, entries in incoming:
        bucket = merged_groups.setdefault(group, {})
        for key, value in entries:
            if key not in bucket and len(bucket) < MAX_CONTEXT_ENTRIES:
                bucket[key] = value
    result: list[tuple[str, tuple[tuple[str, DiagnosticScalar], ...]]] = []
    for group, fields in merged_groups.items():
        if fields and len(result) < MAX_CONTEXT_GROUPS:
            result.append((group, tuple(fields.items())))
    return tuple(result)


def _merge_tag_tuples(
    existing: tuple[tuple[str, DiagnosticScalar], ...],
    incoming: Sequence[tuple[str, DiagnosticScalar]],
) -> tuple[tuple[str, DiagnosticScalar], ...]:
    merged: dict[str, DiagnosticScalar] = dict(existing)
    for key, value in incoming:
        if key not in merged and len(merged) < MAX_TAG_ENTRIES:
            merged[key] = value
    return tuple(merged.items())


class LastFaultRecorder:
    """Thread-safe multi-slot per-domain fault recorder with optional zero-PII JSON persistence."""

    def __init__(
        self,
        *,
        package_prefixes: Mapping[str, str] = DEFAULT_PACKAGE_PREFIXES,
        persist_path: Path | None = None,
        max_slots: int = MAX_FAULT_SLOTS,
    ) -> None:
        self._lock = threading.Lock()
        self._package_prefixes: dict[str, str] = dict(package_prefixes)
        self._max_slots = max(1, min(max_slots, MAX_FAULT_SLOTS))
        self._slots: dict[str, LastFaultRecord] = {}
        self._slot_monotonic: dict[str, float] = {}
        self._last: LastFaultRecord | None = None
        self._last_monotonic: float = -math.inf
        self._breadcrumbs: deque[DiagnosticBreadcrumb] = deque(maxlen=MAX_BREADCRUMBS)
        self._persist_path: Path | None = None
        if persist_path is not None:
            self.configure_persistence(persist_path)

    @property
    def has_persistence(self) -> bool:
        with self._lock:
            return self._persist_path is not None

    def configure_persistence(self, persist_path: Path | None) -> None:
        """Bind an optional local zero-PII persistence file and hydrate any prior fault."""
        with self._lock:
            self._persist_path = persist_path
            if persist_path is None:
                return
            loaded = self._load_persisted_unlocked(persist_path)
            if not loaded:
                return
            if not self._slots:
                for record in loaded[-self._max_slots :]:
                    self._slots[record.domain] = record
                    self._slot_monotonic[record.domain] = -math.inf
                self._last = loaded[-1]
                self._last_monotonic = -math.inf
                if not self._breadcrumbs and self._last.breadcrumbs:
                    self._breadcrumbs.extend(self._last.breadcrumbs[-MAX_BREADCRUMBS:])
                return
            # Merge older persisted domains behind already-recorded in-memory faults.
            existing_items = list(self._slots.items())
            existing_monos = dict(self._slot_monotonic)
            merged_slots: dict[str, LastFaultRecord] = {}
            merged_monos: dict[str, float] = {}
            for record in loaded:
                if record.domain not in self._slots:
                    merged_slots[record.domain] = record
                    merged_monos[record.domain] = -math.inf
            for domain_key, record in existing_items:
                merged_slots[domain_key] = record
                merged_monos[domain_key] = existing_monos.get(domain_key, -math.inf)
            while len(merged_slots) > self._max_slots:
                oldest_domain = next(iter(merged_slots))
                merged_slots.pop(oldest_domain, None)
                merged_monos.pop(oldest_domain, None)
            self._slots = merged_slots
            self._slot_monotonic = merged_monos
            self._persist_unlocked()

    def _load_persisted_unlocked(self, path: Path) -> list[LastFaultRecord]:
        try:
            if not path.is_file() or path.is_symlink():
                return []
            raw_bytes = path.read_bytes()
            if len(raw_bytes) > MAX_PERSISTED_FAULT_BYTES:
                return []
            doc = json.loads(raw_bytes.decode("utf-8"))
        except Exception:
            return []
        if not isinstance(doc, Mapping):
            return []
        doc_map = cast(Mapping[object, object], doc)
        if doc_map.get("schema") != DIAGNOSTIC_SCHEMA_VERSION:
            return []
        raw_faults = doc_map.get("faults")
        if not isinstance(raw_faults, list):
            return []
        records: list[LastFaultRecord] = []
        for item in cast(list[object], raw_faults)[-self._max_slots :]:
            rec = LastFaultRecord.from_persisted_dict(item, recovered_after_restart=True)
            if rec is not None:
                records.append(rec)
        return records

    def _persist_unlocked(self) -> None:
        path = self._persist_path
        if path is None:
            return
        try:
            if not self._slots:
                if path.exists() and not path.is_symlink():
                    path.unlink(missing_ok=True)
                return
            payload: dict[str, object] = {
                "schema": DIAGNOSTIC_SCHEMA_VERSION,
                "faults": [rec.to_persisted_dict() for rec in self._slots.values()],
            }
            encoded = json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
            if len(encoded) > MAX_PERSISTED_FAULT_BYTES:
                # Keep only the latest fault if multi-slot payload exceeds 16 KiB.
                latest = self._last or list(self._slots.values())[-1]
                payload["faults"] = [latest.to_persisted_dict()]
                encoded = json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
                if len(encoded) > MAX_PERSISTED_FAULT_BYTES:
                    return
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(prefix=".diag-", suffix=".tmp", dir=str(path.parent))
            try:
                with os.fdopen(fd, "wb") as handle:
                    if os.name == "posix":
                        os.fchmod(handle.fileno(), 0o600)
                    handle.write(encoded)
                    handle.flush()
                os.replace(tmp_name, path)
            except Exception:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
        except Exception:
            # Persistence is strictly best-effort and must never interfere with requests.
            return

    def record_breadcrumb(
        self,
        stage: str,
        status: BreadcrumbStatus,
        *,
        ms: int | None = None,
        code: str | None = None,
        exit_code: int | None = None,
        detail: str | None = None,
    ) -> DiagnosticBreadcrumb:
        crumb = DiagnosticBreadcrumb(
            stage=sanitize_diagnostic_token(stage),
            status=status,
            ms=ms if (ms is not None and ms >= 0) else None,
            code=sanitize_diagnostic_token(code) if code is not None else None,
            exit_code=exit_code,
            detail=sanitize_diagnostic_token(detail) if detail is not None else None,
        )
        with self._lock:
            self._breadcrumbs.append(crumb)
        return crumb

    def recent_breadcrumbs(self, *, limit: int = MAX_BREADCRUMBS) -> tuple[DiagnosticBreadcrumb, ...]:
        if limit <= 0:
            return ()
        with self._lock:
            items = list(self._breadcrumbs)
        return tuple(items[-limit:])

    def record(
        self,
        *,
        domain: str,
        stage: str,
        reason_code: str,
        error_code: str,
        breadcrumbs: Sequence[DiagnosticBreadcrumb] = (),
        extra_tags: Mapping[str, DiagnosticScalar] | None = None,
        extra_contexts: Mapping[str, Mapping[str, DiagnosticScalar]] | None = None,
        preserve_specific_same_code: bool = False,
    ) -> LastFaultRecord:
        safe_tags: list[tuple[str, DiagnosticScalar]] = []
        if extra_tags:
            for key, value in extra_tags.items():
                if not is_allowed_diagnostic_key(key):
                    continue
                ok, scalar = _validate_scalar(value)
                if ok:
                    safe_tags.append((key, scalar))
        safe_contexts: list[tuple[str, tuple[tuple[str, DiagnosticScalar], ...]]] = []
        if extra_contexts:
            for group, fields in extra_contexts.items():
                if not is_allowed_diagnostic_key(group):
                    continue
                group_items: list[tuple[str, DiagnosticScalar]] = []
                for key, value in fields.items():
                    if not is_allowed_diagnostic_key(key):
                        continue
                    ok, scalar = _validate_scalar(value)
                    if ok:
                        group_items.append((key, scalar))
                if group_items:
                    safe_contexts.append((group, tuple(group_items)))
        clean_domain = sanitize_diagnostic_token(domain)
        clean_stage = sanitize_diagnostic_token(stage)
        clean_reason = sanitize_diagnostic_token(reason_code, fallback="UNKNOWN")
        clean_error = sanitize_diagnostic_token(error_code, fallback="UNKNOWN")
        now_mono = time.monotonic()
        with self._lock:
            existing = self._last
            if (
                preserve_specific_same_code
                and existing is not None
                and not existing.recovered_after_restart
                and existing.error_code == clean_error
                and (
                    existing.reason_code != existing.error_code
                    or (existing.domain != clean_domain and clean_domain == "http")
                )
                and (now_mono - self._last_monotonic) <= _SPECIFIC_FAULT_MERGE_WINDOW_SECONDS
            ):
                enriched = LastFaultRecord(
                    domain=existing.domain,
                    stage=existing.stage,
                    reason_code=existing.reason_code,
                    error_code=existing.error_code,
                    occurred_at=existing.occurred_at,
                    breadcrumbs=existing.breadcrumbs,
                    extra_tags=_merge_tag_tuples(existing.extra_tags, safe_tags),
                    extra_contexts=_merge_context_tuples(existing.extra_contexts, safe_contexts),
                    recovered_after_restart=existing.recovered_after_restart,
                )
                if enriched == existing:
                    self._slot_monotonic[existing.domain] = now_mono
                    self._last_monotonic = now_mono
                    return existing
                self._store_slot_unlocked(enriched, now_mono)
                return enriched
            self._breadcrumbs.append(
                DiagnosticBreadcrumb(
                    stage=clean_stage,
                    status="fail",
                    code=clean_reason,
                    detail=clean_domain,
                )
            )
            recorded_crumbs = (
                tuple(breadcrumbs[:MAX_BREADCRUMBS])
                if breadcrumbs
                else tuple(list(self._breadcrumbs)[-MAX_BREADCRUMBS:])
            )
            record = LastFaultRecord(
                domain=clean_domain,
                stage=clean_stage,
                reason_code=clean_reason,
                error_code=clean_error,
                occurred_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                breadcrumbs=recorded_crumbs,
                extra_tags=tuple(safe_tags[:MAX_TAG_ENTRIES]),
                extra_contexts=tuple(safe_contexts[:MAX_CONTEXT_GROUPS]),
                recovered_after_restart=False,
            )
            self._store_slot_unlocked(record, now_mono)
            return record

    def _store_slot_unlocked(self, record: LastFaultRecord, now_mono: float) -> None:
        self._slots.pop(record.domain, None)
        self._slots[record.domain] = record
        self._slot_monotonic[record.domain] = now_mono
        while len(self._slots) > self._max_slots:
            oldest_domain = next(iter(self._slots))
            self._slots.pop(oldest_domain, None)
            self._slot_monotonic.pop(oldest_domain, None)
        self._last = record
        self._last_monotonic = now_mono
        self._persist_unlocked()

    def record_http_archive_error(
        self,
        *,
        route_path: str | None,
        method: str | None,
        error_code: str,
        status_code: int,
        error: BaseException | None = None,
        domain: str = "http",
        allow_ignored: bool = False,
    ) -> LastFaultRecord | None:
        if not allow_ignored and error_code in IGNORED_HTTP_FAULT_CODES:
            return None
        normalized_method = (method or "").upper()
        if (
            normalized_method == "GET"
            and status_code == 404
            and (route_path or "") in _ROUTINE_GET_404_ROUTES
        ):
            return None
        if status_code < 500 and domain == "http":
            now_mono = time.monotonic()
            with self._lock:
                existing = self._last
                if (
                    existing is not None
                    and not existing.recovered_after_restart
                    and existing.domain in _PROTECTED_FAULT_DOMAINS
                    and existing.error_code != error_code
                    and (now_mono - self._last_monotonic) <= _DOMAIN_FAULT_PROTECT_WINDOW_SECONDS
                ):
                    return existing
        exc_fields = extract_exception_diagnostic_fields(
            error, package_prefixes=self._package_prefixes
        )
        http_ctx: dict[str, DiagnosticScalar] = {
            "status_code": status_code,
            "method": sanitize_diagnostic_token(method, fallback="UNKNOWN"),
            "route": sanitize_route_stage(route_path),
        }
        contexts: dict[str, Mapping[str, DiagnosticScalar]] = {"http": http_ctx}
        if exc_fields:
            contexts["exception"] = exc_fields
        return self.record(
            domain=domain,
            stage=sanitize_route_stage(route_path),
            reason_code=error_code,
            error_code=error_code,
            extra_contexts=contexts,
            preserve_specific_same_code=True,
        )

    def record_unhandled_http_exception(
        self,
        *,
        route_path: str | None,
        method: str | None,
        error: BaseException,
        domain: str = "http",
    ) -> LastFaultRecord:
        """Record an unexpected unhandled 500 exception with zero-PII stack frames."""
        exc_fields = extract_exception_diagnostic_fields(
            error, package_prefixes=self._package_prefixes
        )
        http_ctx: dict[str, DiagnosticScalar] = {
            "status_code": 500,
            "method": sanitize_diagnostic_token(method, fallback="UNKNOWN"),
            "route": sanitize_route_stage(route_path),
        }
        contexts: dict[str, Mapping[str, DiagnosticScalar]] = {"http": http_ctx}
        if exc_fields:
            contexts["exception"] = exc_fields
        return self.record(
            domain=domain,
            stage=sanitize_route_stage(route_path),
            reason_code="INTERNAL_ERROR",
            error_code="INTERNAL_ERROR",
            extra_contexts=contexts,
            preserve_specific_same_code=False,
        )

    def record_job_fault(
        self,
        *,
        domain: str,
        stage: str | None,
        error_code: str,
        reason_code: str | None = None,
        error: BaseException | None = None,
        extra_contexts: Mapping[str, Mapping[str, DiagnosticScalar]] | None = None,
        breadcrumbs: Sequence[DiagnosticBreadcrumb] = (),
        preserve_specific_same_code: bool = True,
    ) -> LastFaultRecord:
        contexts: dict[str, Mapping[str, DiagnosticScalar]] = (
            dict(extra_contexts) if extra_contexts is not None else {}
        )
        exc_fields = extract_exception_diagnostic_fields(
            error, package_prefixes=self._package_prefixes
        )
        if exc_fields and "exception" not in contexts:
            contexts["exception"] = exc_fields
        return self.record(
            domain=domain,
            stage=stage or domain,
            reason_code=reason_code or error_code,
            error_code=error_code,
            breadcrumbs=breadcrumbs,
            extra_contexts=contexts or None,
            preserve_specific_same_code=preserve_specific_same_code,
        )

    def clear(self, *, domain: str | None = None) -> None:
        with self._lock:
            if domain is None:
                self._slots.clear()
                self._slot_monotonic.clear()
                self._last = None
                self._last_monotonic = -math.inf
                self._breadcrumbs.clear()
                self._persist_unlocked()
                return
            clean_domain = sanitize_diagnostic_token(domain)
            removed = self._slots.pop(clean_domain, None)
            self._slot_monotonic.pop(clean_domain, None)
            if self._last is not None and self._last.domain == clean_domain:
                if self._slots:
                    promoted_domain = list(self._slots)[-1]
                    self._last = self._slots[promoted_domain]
                    self._last_monotonic = self._slot_monotonic.get(promoted_domain, -math.inf)
                else:
                    self._last = None
                    self._last_monotonic = -math.inf
            if removed is not None:
                self._persist_unlocked()

    def snapshot(self) -> LastFaultRecord | None:
        with self._lock:
            return self._last

    def snapshot_all(self) -> tuple[LastFaultRecord, ...]:
        """Return retained per-domain faults ordered newest-first."""
        with self._lock:
            return tuple(reversed(list(self._slots.values())))
