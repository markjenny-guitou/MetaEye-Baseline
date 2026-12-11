"""Local settings for the camera media maintenance service."""
from fastapi import APIRouter
from pydantic import BaseModel, Field

from capture.retention import policy, save_policy


class RetentionSettings(BaseModel):
    evidence_days: int = Field(ge=1, le=3650, strict=True)
    video_days: int = Field(ge=1, le=3650, strict=True)


def create_router(workspace):
    router = APIRouter(prefix="/api/capture")

    @router.get("/retention")
    def read():
        return policy(workspace())

    @router.put("/retention")
    def write(settings: RetentionSettings):
        return save_policy(workspace(), settings.evidence_days, settings.video_days)

    return router
