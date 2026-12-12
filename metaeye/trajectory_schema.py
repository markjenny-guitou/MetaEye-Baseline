"""Portable trajectory index protocol shared by the local indexer and web importer."""

from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field, model_validator


DIMENSIONS = 768
MAX_ARCHIVE = 48 * 1024 * 1024
MAX_EXPANDED_ARCHIVE = 64 * 1024 * 1024
MAX_TRACKS = 2000
MODALITIES = {"visible", "thermal"}


class FrameRef(BaseModel):
    """Location of the representative crop in the saved segment's first video stream."""

    index: int = Field(ge=0)
    pts: int | None = None
    time_base_num: int | None = Field(default=None, gt=0)
    time_base_den: int | None = Field(default=None, gt=0)
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    bbox: tuple[int, int, int, int]

    @model_validator(mode="after")
    def check_coordinates(self):
        x1, y1, x2, y2 = self.bbox
        if not (0 <= x1 < x2 <= self.width and 0 <= y1 < y2 <= self.height):
            raise ValueError("Representative crop must be inside the original frame.")
        timing = (self.pts, self.time_base_num, self.time_base_den)
        if any(value is None for value in timing) and not all(value is None for value in timing):
            raise ValueError("PTS and its time base must be specified together.")
        return self


class Track(BaseModel):
    start: float = Field(ge=0)
    end: float = Field(ge=0)
    snapshot: float | None = Field(default=None, ge=0)
    image: str = Field(pattern=r"^tracks/[0-9]{1,6}\.jpg$")
    embedding: list[float] | None = Field(default=None, min_length=DIMENSIONS, max_length=DIMENSIONS)
    frame: FrameRef | None = None
    sample_frames: list[FrameRef] | None = Field(default=None, min_length=1, max_length=3)


class InferenceDevice(BaseModel):
    backend: str = Field(min_length=1, max_length=64)
    device: Literal["cpu", "gpu"]
    device_name: str = Field(min_length=1, max_length=200)


class Bundle(BaseModel):
    version: int = Field(ge=1, le=3)
    id: str = Field(pattern=r"^[a-f0-9]{64}$")
    camera: str = Field(pattern=r"^[A-Za-z0-9_-]{1,32}$")
    modality: str = Field(pattern=r"^(visible|thermal)$")
    model_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    source_name: str = Field(min_length=1, max_length=180)
    start: AwareDatetime
    duration: float = Field(gt=0, le=86400)
    tracks: list[Track] = Field(max_length=MAX_TRACKS)
    inference: InferenceDevice | None = None
    recording_id: str | None = Field(default=None, pattern=r"^([a-f0-9]{32}|[a-f0-9]{64})$")

    @model_validator(mode="after")
    def check_version(self):
        if self.version == 3:
            if not self.recording_id or self.inference or self.model_sha256 or any(t.embedding is not None for t in self.tracks):
                raise ValueError("A detection-only index must reference a recording and cannot declare ReID features.")
        elif self.model_sha256 is None or any(t.embedding is None for t in self.tracks):
            raise ValueError("A version 1 or 2 index requires model and track features.")
        if self.version == 1:
            if self.recording_id is not None or any(track.frame is not None or track.sample_frames for track in self.tracks):
                raise ValueError("A version 1 index cannot declare original-frame references.")
        elif any(track.frame is None or track.snapshot is None for track in self.tracks):
            raise ValueError("Every version 2 track requires its representative frame and offset.")
        elif any(track.sample_frames and track.sample_frames[0] != track.frame for track in self.tracks):
            raise ValueError("The first sample frame must match the representative frame.")
        return self
