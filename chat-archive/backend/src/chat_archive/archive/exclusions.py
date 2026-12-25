"""Shared read helpers for local conversation_exclusions filtering (PSU-2.340)."""

from __future__ import annotations

import sqlite3


def has_exclusions_table(connection: sqlite3.Connection) -> bool:
    """Return True when the SQLite database has migration 0035 applied."""
    row = connection.execute(
        "SELECT 1 FROM sqlite_master "
        "WHERE type = 'table' AND name = 'conversation_exclusions' LIMIT 1"
    ).fetchone()
    return row is not None


def not_excluded_sql(
    connection: sqlite3.Connection,
    account_expr: str,
    conversation_expr: str,
) -> str:
    """Return a SQL predicate hiding excluded conversations, or '1=1' if table absent.

    Both column expressions MUST be table-qualified (e.g. ``m.source_account_id``)
    so SQLite never binds an unqualified column name to the inner
    ``conversation_exclusions`` subquery table.
    """
    if "." not in account_expr or "." not in conversation_expr:
        raise ValueError(
            "not_excluded_sql requires table-qualified column expressions "
            f"(got {account_expr!r}, {conversation_expr!r})"
        )
    if not has_exclusions_table(connection):
        return "1=1"
    return (
        "NOT EXISTS ("  # noqa: S608
        "SELECT 1 FROM conversation_exclusions AS _ce "
        f"WHERE _ce.source_account_id = {account_expr} "
        f"AND _ce.conversation_id = {conversation_expr}"
        ")"
    )


def not_excluded_group_contact_sql(
    connection: sqlite3.Connection,
    account_expr: str,
    contact_uid_expr: str,
) -> str:
    """Return a SQL predicate hiding contacts rows that mirror excluded group chats."""
    if "." not in account_expr or "." not in contact_uid_expr:
        raise ValueError(
            "not_excluded_group_contact_sql requires table-qualified column expressions "
            f"(got {account_expr!r}, {contact_uid_expr!r})"
        )
    if not has_exclusions_table(connection):
        return "1=1"
    return (
        "NOT EXISTS ("  # noqa: S608
        "SELECT 1 FROM conversation_exclusions AS _ce "
        f"WHERE _ce.source_account_id = {account_expr} "
        f"AND _ce.conversation_uid = {contact_uid_expr} "
        "AND _ce.is_group = 1"
        ")"
    )


def excluded_conversation_ids_from_conn(
    connection: sqlite3.Connection,
    account_id: str,
) -> frozenset[str]:
    """Read excluded conversation IDs for one account on a raw sqlite3 connection."""
    if not has_exclusions_table(connection):
        return frozenset()
    rows = connection.execute(
        "SELECT conversation_id FROM conversation_exclusions WHERE source_account_id = ?",
        (account_id,),
    ).fetchall()
    return frozenset(str(row[0]) for row in rows)
