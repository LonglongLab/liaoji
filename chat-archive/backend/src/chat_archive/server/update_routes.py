"""Browser BFF FastAPI routes for self-hosted server updates (PSU-2.307)."""

# pyright: reportUnusedFunction=false
# FastAPI route handlers are registered via decorators.

from __future__ import annotations

from typing import Literal

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field

from chat_archive.server.browser_management import BrowserManagement
from chat_archive.server.browser_routes import BrowserGate
from chat_archive.server.update_service import ServerUpdateService


class ServerUpdatePreferencesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    auto_check_enabled: bool | None = None
    channel: Literal["stable", "preview"] | None = None


class ServerUpdateApplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str = Field(min_length=1, max_length=64)
    confirm: bool
    mode: Literal["auto", "quick", "host_full"] = "auto"


class ServerUpdateRollbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm: bool


def register_bff_update_routes(
    app: FastAPI,
    gate: BrowserGate,
    management: BrowserManagement,
    update_service: ServerUpdateService,
) -> None:
    """Register browser BFF server-update routes for ``self_hosted_sqlite`` only."""

    @app.get("/api/v1/remote/updates/status")
    def get_remote_update_status(request: Request) -> dict[str, object]:
        gate.require(request)
        return update_service.status()

    @app.put("/api/v1/remote/updates/preferences")
    def update_remote_update_preferences(
        request: Request,
        body: ServerUpdatePreferencesRequest,
    ) -> dict[str, object]:
        gate.guard_origin(request)
        gate.require(request)
        return update_service.set_preferences(
            auto_check_enabled=body.auto_check_enabled,
            channel=body.channel,
        )

    @app.post("/api/v1/remote/updates/check")
    async def check_remote_updates(request: Request) -> dict[str, object]:
        gate.guard_origin(request)
        gate.require(request)
        return await run_in_threadpool(update_service.check, manual=True)

    @app.post("/api/v1/remote/updates/apply", status_code=202)
    async def apply_remote_update(
        request: Request,
        body: ServerUpdateApplyRequest,
    ) -> dict[str, object]:
        management.require(request)
        return await run_in_threadpool(
            update_service.apply,
            version=body.version,
            confirm=body.confirm,
            mode=body.mode,
        )

    @app.post("/api/v1/remote/updates/rollback", status_code=202)
    async def rollback_remote_update(
        request: Request,
        body: ServerUpdateRollbackRequest,
    ) -> dict[str, object]:
        management.require(request)
        return await run_in_threadpool(
            update_service.rollback,
            confirm=body.confirm,
        )


__all__ = [
    "ServerUpdateApplyRequest",
    "ServerUpdatePreferencesRequest",
    "ServerUpdateRollbackRequest",
    "register_bff_update_routes",
]
