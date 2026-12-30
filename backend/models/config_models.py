"""Pydantic models for API requests and responses."""
from __future__ import annotations

from pydantic import BaseModel, field_validator
from pathlib import PurePosixPath
from typing import List, Optional


class ParamUpdate(BaseModel):
    key: str
    value: str
    is_commented_out: bool = False
    comment: str = ""
    separator: str = ":"
    # Source line in the editor text. Optional: /parse payloads drop param
    # lines in to_dict(), so raw_text-bearing flows keep anchoring via the
    # converter's fresh-parse reconcile; this field carries lines for direct
    # API callers (pinned by test_api_payload_param_line_survives_into_findings).
    line_number: int = 0


class SectionUpdate(BaseModel):
    full_header: str
    section_type: str
    section_name: str = ""
    line_number: int = 0
    params: list[ParamUpdate]
    header_comments: list[str] = []
    trailing_comments: list[str] = []
    is_commented_out: bool = False


class ConfigUpdate(BaseModel):
    filename: str
    sections: list[SectionUpdate]
    includes: list[str] = []
    header_comments: list[str] = []
    raw_text: Optional[str] = None
    # G-code command registry scan (unknown/conditional command warnings in
    # macro bodies). ON for the editor/validation UI; the AI-draft pipeline
    # sends False so command-name findings stay out of the chat retry loop.
    gcode_registry: bool = True

    @field_validator("filename")
    @classmethod
    def _filename_stays_contained(cls, v: str) -> str:
        # Filenames get JOINED onto server-side directories downstream.
        # Absolute paths and '..' segments let pathlib's join replace or
        # walk out of the base — an arbitrary-path write; NUL/empty/'.'
        # crash the join (500). Inner separators stay legal
        # ('[include calib/shell.cfg]' is real Klipper usage) as long as
        # the join cannot leave the directory. This is the model edge:
        # every consumer of this field inherits the guarantee.
        parts = PurePosixPath(v).parts
        if not v or "\x00" in v or PurePosixPath(v).is_absolute() \
                or ".." in parts or not parts \
                or any(seg == "" for seg in v.split("/")):
            # any() also catches trailing/double slashes: pathlib silently
            # DROPS empty segments ('sub/' -> 'sub'), which would either
            # write a file named 'sub' or 500 on an existing directory.
            raise ValueError(
                "filename must be a relative path inside its directory")
        return v


class ProjectValidationRequest(BaseModel):
    config_files: list[ConfigUpdate]
    gcode_registry: bool = True


class WarningAcknowledgementRequest(BaseModel):
    section: SectionUpdate


class BulkWarningIdentity(BaseModel):
    """One warning finding to bulk-acknowledge (Phase 4 save gate)."""
    file: str
    code: str
    section: str
    param: str = ""
    extra: str = ""


class BulkWarningAcknowledgementRequest(BaseModel):
    identities: List[BulkWarningIdentity]


class AcknowledgementRemovalRequest(BaseModel):
    """Remove one acknowledgement entry (Settings > Acknowledgements list).

    ``kind`` selects the store: ``section`` (unknown-section canonical
    snippet), ``duplicate`` (section type), or ``identity`` (bulk
    finding identity ``file|code|section|param|extra``). ``key`` must match
    the stored entry exactly as returned by the list endpoint.
    """
    kind: str
    key: str


class GraphNode(BaseModel):
    id: str
    type: str  # "hardware", "sub_component", "feature"
    component_type: str  # "mainboard", "sbc", "toolhead", etc.
    section_header: str  # Config section header
    label: str
    position_x: float = 0
    position_y: float = 0
    parent_id: Optional[str] = None
    custom_image: Optional[str] = None
    config_file: str = "printer.cfg"


class GraphEdge(BaseModel):
    id: str
    source: str
    target: str
    edge_type: str  # "communication", "configuration"
    comm_type: Optional[str] = None  # "usb", "canbus", "uart"


class GraphLayout(BaseModel):
    nodes: list[GraphNode]
    edges: list[GraphEdge]


class ProjectSave(BaseModel):
    name: str
    config_files: list[ConfigUpdate]
    graph_layout: GraphLayout


class ExportRequest(BaseModel):
    project: ProjectSave


class GenerateRequest(BaseModel):
    template: Optional[str] = None  # Example config filename
    kinematics: str = "cartesian"
    board_name: str = ""
