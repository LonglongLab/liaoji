"""Device-token and Browser BFF FastAPI routes for remote semantic retrieval."""

# pyright: reportUnusedFunction=false
# FastAPI route handlers are registered via decorators.

from __future__ import annotations

from typing import Annotated, Literal, NoReturn

from fastapi import FastAPI, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from chat_archive.domain.errors import ArchiveError, ErrorCode
from chat_archive.ports.device_auth import DeviceAuthStore
from chat_archive.remote_services import MAX_REMOTE_FILTER_VALUES, unique_filter_values
from chat_archive.server.auth import authenticate_request
from chat_archive.server.browser_management import BrowserManagement
from chat_archive.server.browser_routes import BrowserGate
from chat_archive.server.error_contract import archive_error_response
from chat_archive.server.http import RemoteServerError, remote_error_response
from chat_archive.server.semantic.models import (
    DEFAULT_MIN_SCORE_THRESHOLD,
    SemanticBusyError,
    SemanticConfigInvalidError,
    SemanticDisabledError,
    SemanticError,
    SemanticModelDownloadError,
    SemanticQueryInvalidError,
    SemanticSpaceMismatchError,
    SemanticUnavailableError,
)
from chat_archive.server.semantic_config import SemanticConfigUnreadableError
from chat_archive.server.semantic_worker import SemanticService

_FilterValue = Annotated[str, StringConstraints(min_length=1, max_length=512)]
_EmbedText = Annotated[str, StringConstraints(min_length=1, max_length=1000)]


class EmbeddingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    texts: list[_EmbedText] = Field(min_length=1, max_length=32)
    purpose: Literal["query", "passage"] = "passage"
    priority: Literal["interactive", "backfill"] = "interactive"
    encoding: Literal["float32", "int8_base64"] = "float32"


class SemanticConfigUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    provider: Literal["disabled", "builtin_onnx", "openai_compatible_api"]
    api_base_url: str | None = Field(default=None, max_length=512)
    api_model: str | None = Field(default=None, max_length=256)
    api_key: str | None = Field(default=None, max_length=512, repr=False)
    api_timeout_seconds: int = Field(default=30, ge=1, le=120)
    api_max_concurrency: int = Field(default=2, ge=1, le=16)
    model_mirror_url: str | None = Field(default=None, max_length=512)
    min_score_threshold: float = Field(default=DEFAULT_MIN_SCORE_THRESHOLD, ge=0.0, le=1.0)
    confirm_rebuild_on_mismatch: bool = False


class SemanticRebuildRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm: Literal[True]
    action: Literal["rebuild", "pause", "resume"] = "rebuild"


def _device_semantic_error(exc: SemanticError) -> JSONResponse | NoReturn:
    if isinstance(exc, SemanticBusyError):
        return remote_error_response(
            RemoteServerError(
                "SEMANTIC_BUSY",
                "语义引擎当前繁忙，请稍后重试。",
                retryable=True,
            ),
            headers={"Retry-After": str(exc.retry_after)},
        )
    if isinstance(exc, SemanticDisabledError):
        raise RemoteServerError("SEMANTIC_DISABLED", "语义检索尚未开启。")
    if isinstance(exc, SemanticSpaceMismatchError):
        raise RemoteServerError(
            "SEMANTIC_SPACE_MISMATCH",
            "目标向量空间与当前索引不兼容，需显式确认清空并重建语义索引。",
        )
    if isinstance(exc, SemanticConfigInvalidError):
        raise RemoteServerError("SEMANTIC_CONFIG_INVALID", "语义引擎配置无效。")
    if isinstance(exc, SemanticQueryInvalidError):
        raise RemoteServerError("QUERY_INVALID", "语义请求参数无效。")
    if isinstance(exc, SemanticModelDownloadError):
        raise RemoteServerError(
            "SEMANTIC_UNAVAILABLE",
            "语义模型下载或加载暂不可用。",
            retryable=True,
        )
    if isinstance(exc, SemanticConfigUnreadableError):
        raise RemoteServerError(
            "SEMANTIC_UNAVAILABLE",
            "远端无法读取已保存的语义引擎凭据。",
            retryable=False,
        )
    if isinstance(exc, SemanticUnavailableError):
        raise RemoteServerError(
            "SEMANTIC_UNAVAILABLE",
            "语义引擎暂时不可用。",
            retryable=True,
        )
    raise RemoteServerError(
        "SEMANTIC_UNAVAILABLE",
        "语义引擎暂时不可用。",
        retryable=True,
    )


def _bff_semantic_error(exc: SemanticError) -> JSONResponse | NoReturn:
    if isinstance(exc, SemanticBusyError):
        response = archive_error_response(
            ArchiveError(ErrorCode.SEMANTIC_BUSY, retryable=True)
        )
        response.headers["Retry-After"] = str(exc.retry_after)
        return response
    if isinstance(exc, SemanticDisabledError):
        raise ArchiveError(ErrorCode.SEMANTIC_DISABLED)
    if isinstance(exc, SemanticSpaceMismatchError):
        raise ArchiveError(ErrorCode.SEMANTIC_SPACE_MISMATCH)
    if isinstance(exc, SemanticModelDownloadError):
        raise ArchiveError(ErrorCode.SEMANTIC_MODEL_DOWNLOAD_FAILED, retryable=True)
    if isinstance(exc, SemanticConfigInvalidError):
        raise ArchiveError(ErrorCode.SEMANTIC_CONFIG_INVALID)
    if isinstance(exc, SemanticConfigUnreadableError):
        raise ArchiveError(ErrorCode.SEMANTIC_CONFIG_UNREADABLE)
    if isinstance(exc, SemanticQueryInvalidError):
        raise ArchiveError(ErrorCode.QUERY_INVALID)
    raise ArchiveError(ErrorCode.SEMANTIC_UNAVAILABLE, retryable=True)


def register_semantic_routes(
    app: FastAPI,
    auth_store: DeviceAuthStore,
    semantic_service: SemanticService,
) -> None:
    """Register device-token semantic routes for `self_hosted_sqlite` only."""

    @app.post("/api/v1/archives/{archive_id}/embeddings", response_model=None)
    async def create_remote_embeddings(
        archive_id: str,
        request: Request,
        body: EmbeddingRequest,
    ) -> dict[str, object] | JSONResponse:
        authenticate_request(request, archive_id, auth_store)
        try:
            return await run_in_threadpool(
                semantic_service.embed_texts,
                archive_id,
                texts=body.texts,
                purpose=body.purpose,
                priority=body.priority,
                encoding=body.encoding,
            )
        except SemanticError as exc:
            return _device_semantic_error(exc)

    @app.get(
        "/api/v1/archives/{archive_id}/query/semantic-search",
        response_model=None,
    )
    async def semantic_search_remote_archive(
        archive_id: str,
        request: Request,
        q: str = Query(min_length=1, max_length=512),
        source_account_id: str | None = Query(default=None, min_length=1, max_length=128),
        conversation_id: list[_FilterValue] | None = Query(
            default=None, min_length=1, max_length=MAX_REMOTE_FILTER_VALUES
        ),
        date_from: int | None = Query(default=None, ge=0),
        date_to: int | None = Query(default=None, ge=0),
        limit: int = Query(default=10, ge=1, le=50),
    ) -> dict[str, object] | JSONResponse:
        authenticate_request(request, archive_id, auth_store)
        try:
            return await run_in_threadpool(
                semantic_service.semantic_search,
                archive_id,
                q=q,
                source_account_id=source_account_id,
                conversation_ids=unique_filter_values(conversation_id),
                date_from=date_from,
                date_to=date_to,
                limit=limit,
                device_facing=True,
            )
        except SemanticError as exc:
            return _device_semantic_error(exc)

    @app.get("/api/v1/archives/{archive_id}/semantic/status")
    def get_semantic_status(archive_id: str, request: Request) -> dict[str, object]:
        authenticate_request(request, archive_id, auth_store)
        return semantic_service.get_status(archive_id)


def register_bff_semantic_routes(
    app: FastAPI,
    gate: BrowserGate,
    management: BrowserManagement,
    auth_store: DeviceAuthStore,
    semantic_service: SemanticService,
) -> None:
    """Register browser BFF semantic routes for `self_hosted_sqlite` only."""

    def _optional_archive_id() -> str | None:
        archives = auth_store.list_archives()
        return archives[0].id if archives else None

    def _require_archive_id() -> str:
        archives = auth_store.list_archives()
        if not archives:
            raise ArchiveError(ErrorCode.REMOTE_ARCHIVE_NOT_FOUND)
        return archives[0].id

    @app.get("/api/v1/remote/semantic-search", response_model=None)
    async def remote_semantic_search(
        request: Request,
        q: str = Query(min_length=1, max_length=512),
        source_account_id: str | None = Query(default=None, min_length=1, max_length=128),
        conversation_id: list[_FilterValue] | None = Query(
            default=None, min_length=1, max_length=MAX_REMOTE_FILTER_VALUES
        ),
        date_from: int | None = Query(default=None, ge=0),
        date_to: int | None = Query(default=None, ge=0),
        limit: int = Query(default=10, ge=1, le=50),
    ) -> dict[str, object] | JSONResponse:
        gate.require(request)
        archive_id = _require_archive_id()
        try:
            return await run_in_threadpool(
                semantic_service.semantic_search,
                archive_id,
                q=q,
                source_account_id=source_account_id,
                conversation_ids=unique_filter_values(conversation_id),
                date_from=date_from,
                date_to=date_to,
                limit=limit,
                device_facing=False,
            )
        except SemanticError as exc:
            return _bff_semantic_error(exc)

    @app.get("/api/v1/remote/semantic/config")
    def get_remote_semantic_config(request: Request) -> dict[str, object]:
        gate.require(request)
        return semantic_service.get_config()

    @app.put("/api/v1/remote/semantic/config", response_model=None)
    async def update_remote_semantic_config(
        request: Request,
        body: SemanticConfigUpdateRequest,
    ) -> dict[str, object] | JSONResponse:
        management.require(request)
        try:
            return await run_in_threadpool(
                semantic_service.update_config,
                enabled=body.enabled,
                provider=body.provider,
                api_base_url=body.api_base_url,
                api_model=body.api_model,
                api_key=body.api_key,
                api_timeout_seconds=body.api_timeout_seconds,
                api_max_concurrency=body.api_max_concurrency,
                model_mirror_url=body.model_mirror_url,
                min_score_threshold=body.min_score_threshold,
                confirm_rebuild_on_mismatch=body.confirm_rebuild_on_mismatch,
            )
        except SemanticError as exc:
            return _bff_semantic_error(exc)

    @app.post("/api/v1/remote/semantic/config/test", response_model=None)
    async def test_remote_semantic_config(
        request: Request,
        body: SemanticConfigUpdateRequest,
    ) -> dict[str, object] | JSONResponse:
        management.require(request)
        try:
            return await run_in_threadpool(
                semantic_service.test_config,
                enabled=body.enabled,
                provider=body.provider,
                api_base_url=body.api_base_url,
                api_model=body.api_model,
                api_key=body.api_key,
                api_timeout_seconds=body.api_timeout_seconds,
                api_max_concurrency=body.api_max_concurrency,
                model_mirror_url=body.model_mirror_url,
                min_score_threshold=body.min_score_threshold,
            )
        except SemanticError as exc:
            return _bff_semantic_error(exc)

    @app.get("/api/v1/remote/semantic/status")
    def get_remote_semantic_status(request: Request) -> dict[str, object]:
        gate.require(request)
        return semantic_service.get_status(_optional_archive_id())

    @app.post(
        "/api/v1/remote/semantic/rebuild",
        status_code=202,
        response_model=None,
    )
    async def rebuild_remote_semantic_index(
        request: Request,
        body: SemanticRebuildRequest,
    ) -> dict[str, object] | JSONResponse:
        management.require(request)
        try:
            return await run_in_threadpool(
                semantic_service.rebuild,
                _optional_archive_id(),
                confirm=body.confirm,
                action=body.action,
            )
        except SemanticError as exc:
            return _bff_semantic_error(exc)


__all__ = [
    "EmbeddingRequest",
    "SemanticConfigUpdateRequest",
    "SemanticRebuildRequest",
    "register_bff_semantic_routes",
    "register_semantic_routes",
]
