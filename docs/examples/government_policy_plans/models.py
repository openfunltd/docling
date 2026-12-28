"""Validated inputs and output records for the unattended conversion example."""

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Coverage(BaseModel):
    unit: str
    group: str
    scope: str
    sample_role: str


class Sample(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-f0-9]{16}$")
    input: str
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    format: Literal["PDF", "ODT", "DOCX", "DOC"]
    year: int | None = None
    title: str
    download_url: str
    source_page: str | None = None
    version: str
    coverage: list[Coverage]
    pages: list[int] | None = None
    archive_member: str | None = None
    archive_sha256: str | None = None


class SourceManifest(BaseModel):
    schema_version: Literal[1]
    source_basis: str
    meeting: str
    unobtained_units: list[str]
    samples: list[Sample]


class ReviewFlag(BaseModel):
    kind: str
    page: int | None = None
    table: str | None = None
    context: str = ""


class Outcome(BaseModel):
    id: str
    format: str
    status: Literal["completed", "completed_with_flags", "error"]
    automatic: bool = True
    source_sha256: str
    pages: list[int] = Field(default_factory=list)
    metrics: dict[str, int | float | str | bool] = Field(default_factory=dict)
    review: list[ReviewFlag] = Field(default_factory=list)
    output: str = ""
    seconds: float = 0
    error: str | None = None


@dataclass(frozen=True)
class Options:
    input_root: Path
    output: Path
    model_cache: Path | None
    soffice: str
    previews: bool
    download: bool
    offline: bool
