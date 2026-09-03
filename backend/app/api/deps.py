"""Shared FastAPI dependencies."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import Depends, Request

from backend.app.core.security import resolve_user


def current_user(request: Request) -> Dict[str, Any]:
    return resolve_user(request)


def current_user_id(user: Dict[str, Any] = Depends(current_user)) -> str:
    return str(user["id"])
