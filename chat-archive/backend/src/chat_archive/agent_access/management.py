"""User management request and response types shared by the desktop and server."""

from pydantic import BaseModel, ConfigDict, Field

from chat_archive.agent_access.policy import ChatScope, Grant, Identifier, SelectionHandoff
from chat_archive.agent_access.tools import Document, SelectionSummary


class NewGrant(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: Identifier
    scope: ChatScope
    operation_id: Identifier | None = None


class ChangeGrant(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = Field(ge=1, strict=True)
    operation_id: Identifier
    scope: ChatScope | None


class ResolveAddition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allow: bool = Field(strict=True)


class CreateSelectionHandoff(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: Identifier
    conversation_id: Identifier
    message_ids: tuple[Identifier, ...]


def grant_document(grant: Grant) -> Document:
    return {
        "id": grant.id, "version": grant.version, "account_id": grant.account_id,
        "scope": grant.scope.model_dump(mode="json") if grant.scope else None,
    }


def selection_handoff_document(handoff: SelectionHandoff, summary: SelectionSummary) -> Document:
    return {
        "selection_id": handoff.selection_id,
        "account_id": handoff.account_id,
        "conversation_id": handoff.conversation_id,
        "message_count": summary.message_count,
        "media_count": summary.media_count,
        "start_at": summary.start_at,
        "end_at": summary.end_at,
        "expires_at": handoff.expires_at,
    }
