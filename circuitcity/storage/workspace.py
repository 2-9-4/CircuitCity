"""Workspace paths and initial native project creation (no CAD compiler)."""
import json
import os
from pathlib import Path
import re
import shutil
from typing import Final, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, field_validator

from circuitcity.storage.db import migrate
from circuitcity.storage.snapshots import snapshot

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}")
MANIFEST = "circuitcity.json"
KICAD_VERSION: Final = "10.0.9"

# Same file-format versions and layer numbering as the committed KiCad 10.0.9 fixture.
BOARD = """(kicad_pcb
  (version 20260206)
  (generator "pcbnew")
  (generator_version "10.0")
  (general (thickness 1.6) (legacy_teardrops no))
  (paper "A4")
  (layers
    (0 "F.Cu" signal)
    (2 "B.Cu" signal)
    (9 "F.Adhes" user "F.Adhesive")
    (11 "B.Adhes" user "B.Adhesive")
    (13 "F.Paste" user)
    (15 "B.Paste" user)
    (5 "F.SilkS" user "F.Silkscreen")
    (7 "B.SilkS" user "B.Silkscreen")
    (1 "F.Mask" user)
    (3 "B.Mask" user)
    (17 "Dwgs.User" user "User.Drawings")
    (19 "Cmts.User" user "User.Comments")
    (21 "Eco1.User" user "User.Eco1")
    (23 "Eco2.User" user "User.Eco2")
    (25 "Edge.Cuts" user)
    (27 "Margin" user)
    (31 "F.CrtYd" user "F.Courtyard")
    (29 "B.CrtYd" user "B.Courtyard")
    (35 "F.Fab" user)
    (33 "B.Fab" user)
  )
  (setup (pad_to_mask_clearance 0))
)
"""

WORKSPACE_IGNORE = """# Only explicitly selected workspace files are snapshotted.
.state/
.env
.env.*
*.pem
*.key
*.kicad_prl
*.lck
*-backups/
"""


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    schema_version: Literal[1] = 1
    project_id: UUID
    name: str
    kicad_version: Literal["10.0.9"] = KICAD_VERSION

    @field_validator("name")
    @classmethod
    def valid_name(cls, value: str) -> str:
        if not NAME.fullmatch(value):
            raise ValueError("Name must be 1-80 ASCII letters, digits, underscores or hyphens")
        return value

    @property
    def native_project(self) -> Path:
        return Path("native") / f"{self.name}.kicad_pro"


def default_knowledge_root() -> Path:
    data = os.environ.get("XDG_DATA_HOME")
    base = Path(data) if data and Path(data).is_absolute() else Path.home() / ".local/share"
    return base / "circuitcity" / "knowledge"


def load_manifest(root: Path) -> Manifest:
    return Manifest.model_validate_json((root / MANIFEST).read_text(encoding="utf-8"))


def init_workspace(root: Path, name: str | None = None,
                   knowledge_root: Path | None = None) -> Manifest:
    root = root.resolve()
    manifest = Manifest(project_id=uuid4(), name=name if name is not None else root.name)
    cache = (knowledge_root or default_knowledge_root()).resolve()
    if cache == root or root in cache.parents or cache in root.parents:
        raise ValueError("Project and shared knowledge directories must be disjoint")
    # Never overwrite or adopt an existing directory; user import is a separate feature.
    root.mkdir(parents=True, exist_ok=False)
    try:
        native = root / "native"
        native.mkdir()
        (root / "reports").mkdir()
        (root / ".gitignore").write_text(WORKSPACE_IGNORE, encoding="utf-8")
        (root / MANIFEST).write_text(manifest.model_dump_json(indent=2) + "\n", encoding="utf-8")
        (root / manifest.native_project).write_text(json.dumps({
            "meta": {"filename": manifest.native_project.name, "version": 1}
        }, indent=2) + "\n", encoding="utf-8")
        (native / f"{manifest.name}.kicad_sch").write_text(
            f'(kicad_sch (version 20260306) (generator "eeschema") '
            f'(generator_version "10.0") (uuid "{uuid4()}") (paper "A4") '
            '(lib_symbols) (sheet_instances (path "/" (page "1"))))\n',
            encoding="utf-8",
        )
        (native / f"{manifest.name}.kicad_pcb").write_text(BOARD, encoding="utf-8")
        migrate(root / ".state" / "project.sqlite3", "project")
        migrate(cache / "knowledge.sqlite3", "knowledge")
        (cache / "blobs").mkdir(exist_ok=True)
        snapshot(root, "Initialize native KiCad workspace", initialize=True)
    except BaseException:
        shutil.rmtree(root)
        raise
    return manifest
