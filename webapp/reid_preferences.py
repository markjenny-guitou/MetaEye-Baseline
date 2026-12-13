"""Workspace preference shared by web searches and newly started capture workers."""
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel


class Preference(BaseModel):
    device: Literal["auto", "cpu", "gpu"] = "auto"


def read_preference(workspace_dir):
    path = Path(workspace_dir) / "reid-preference.json"
    try:
        return Preference.model_validate_json(path.read_bytes()).device
    except FileNotFoundError:
        return "auto"


def save_preference(workspace_dir, preference):
    path = Path(workspace_dir) / "reid-preference.json"
    pending = NamedTemporaryFile(dir=path.parent, prefix=".reid-", suffix=".tmp",
                                 delete=False, mode="w", encoding="utf-8")
    temporary = Path(pending.name)
    try:
        with pending:
            pending.write(preference.model_dump_json())
            pending.flush()
            os.fsync(pending.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def create_router(workspace):
    router = APIRouter(prefix="/api/reid")

    @router.get("/preference")
    def preference():
        return {"device": read_preference(workspace())}

    @router.put("/preference")
    def update_preference(body: Preference):
        save_preference(workspace(), body)
        return body

    return router
