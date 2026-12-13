"""Single-file compare-and-swap transactions against a saved KiCad project.

The caller must close the GUI. The advisory lock coordinates harness writers,
not arbitrary external processes. Stage and review never mutate the source.
"""
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import os
from pathlib import Path, PurePosixPath
import stat
import tempfile
from typing import Iterator

from circuitcity.cad.native import KiCadCLI, NativeCheck, Oracle
from circuitcity.cad.schematic import Patch, apply, electrical_structure, schematic
from circuitcity.contracts.base import sha256, validate_path
from circuitcity.parts.library import LibraryCache, check_native_selection

_SUFFIXES = frozenset((".kicad_sch", ".kicad_pro", ".kicad_pcb", ".kicad_sym",
                       ".kicad_mod", ".kicad_dru", ".kicad_wks"))
_TABLES = frozenset(("sym-lib-table", "fp-lib-table", "design-block-lib-table"))
_LOCK = ".circuitcity-cad.lock"


class Conflict(ValueError):
    """Saved native state or target no longer matches the reviewed revision."""


@dataclass(frozen=True)
class Snapshot:
    files: tuple[tuple[str, bytes], ...]

    def get(self, file: str) -> bytes:
        try:
            return dict(self.files)[file]
        except KeyError as exc:
            raise ValueError(f"Missing native file {file}") from exc

    @property
    def hashes(self) -> tuple[tuple[str, str], ...]:
        return tuple((p, sha256(data)) for p, data in self.files)

    def replace(self, file: str, data: bytes) -> "Snapshot":
        self.get(file)
        return Snapshot(tuple((p, data if p == file else old) for p, old in self.files))


@dataclass(frozen=True)
class Baseline:
    root: str
    snapshot: Snapshot
    check: NativeCheck


@dataclass(frozen=True)
class Plan:
    root: str
    file: str
    before: Snapshot
    after: Snapshot
    before_check: NativeCheck
    after_check: NativeCheck
    rebased: bool

    @property
    def connectivity_changed(self) -> bool:
        return self.before_check.netlist.digest != self.after_check.netlist.digest


def _scan(project: Path) -> Snapshot:
    files: list[tuple[str, bytes]] = []
    for path in sorted(project.rglob("*")):
        rel = path.relative_to(project)
        if path.is_symlink():
            raise Conflict(f"Symlink not supported: {rel}")
        if path.name.endswith(".lck"):
            raise Conflict("Close KiCad before editing")
        if any(part in (".git", ".state") or part.endswith("-backups") for part in rel.parts):
            continue
        if path.suffix in _SUFFIXES or path.name in _TABLES:
            if not path.is_file():
                raise Conflict(f"Expected regular native file: {rel}")
            name = validate_path(rel.as_posix())
            files.append((name, path.read_bytes()))
    return Snapshot(tuple(sorted(files)))


def _hierarchy(snapshot: Snapshot, root: str) -> set[str]:
    """Reject unresolved/external paths and cycles before invoking KiCad."""
    done: set[str] = set()

    def visit(file: str, active: frozenset[str]) -> None:
        if file in active:
            raise ValueError("Cyclic schematic hierarchy")
        if file in done:
            return
        tree = schematic(snapshot.get(file).decode("utf-8"))
        for sheet in tree.children("sheet"):
            props = [p for p in sheet.children("property")
                     if p.atom(1).value.lower() == "sheetfile"]
            if len(props) != 1:
                raise ValueError("Missing or ambiguous Sheetfile")
            name = validate_path(props[0].atom(2).value)
            if not name.endswith(".kicad_sch") or "$" in name or ":" in name:
                raise ValueError("External or dynamic sheet paths not supported")
            child = (PurePosixPath(file).parent / name).as_posix()
            visit(child, active | {file})
        done.add(file)

    visit(root, frozenset())
    return done


def _check(snapshot: Snapshot, root: str, oracle: Oracle) -> NativeCheck:
    _hierarchy(snapshot, root)
    with tempfile.TemporaryDirectory(prefix="circuitcity-cad-") as tmp:
        base = Path(tmp)
        project = base / "project"
        project.mkdir()
        for name, data in snapshot.files:
            dest = project / validate_path(name)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        result = oracle.check(project, root, base / "evidence")
        if result.erc_status not in ("clean", "violations"):
            raise ValueError("Native ERC did not execute")
        if _scan(project).hashes != snapshot.hashes:
            raise ValueError("Native verification mutated its staged inputs")
        return result


def _graphical_only(old: Snapshot, new: Snapshot) -> bool:
    a, b = dict(old.files), dict(new.files)
    if a.keys() != b.keys():
        return False
    for file in a:
        if a[file] == b[file]:
            continue
        if not file.endswith(".kicad_sch"):
            return False
        if electrical_structure(a[file].decode()) != electrical_structure(b[file].decode()):
            return False
    return True


class Editor:
    def __init__(self, project: Path, root: str, oracle: Oracle | None = None, *,
                 library_cache: LibraryCache | None = None) -> None:
        if project.is_symlink() or not project.is_dir():
            raise ValueError("Expected a real project directory")
        self.project = project.resolve()
        self.root = validate_path(root)
        if not self.root.endswith(".kicad_sch"):
            raise ValueError("Expected root schematic")
        self.oracle: Oracle = oracle if oracle is not None else KiCadCLI()
        self.library_cache = library_cache

    @contextmanager
    def _lock(self) -> Iterator[None]:
        flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(self.project / _LOCK, flags, 0o600)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise Conflict("Invalid lock file")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise Conflict("Another harness writer holds the project lock") from exc
            yield
        finally:
            os.close(fd)

    def capture(self) -> Baseline:
        with self._lock():
            snap = _scan(self.project)
            check = _check(snap, self.root, self.oracle)
            if _scan(self.project).hashes != snap.hashes:
                raise Conflict("Project changed during capture")
            return Baseline(self.root, snap, check)

    def prepare(self, baseline: Baseline, patch: Patch) -> Plan:
        if baseline.root != self.root:
            raise Conflict("Wrong root")
        with self._lock():
            current = _scan(self.project)
            changed = current.hashes != baseline.snapshot.hashes
            if changed and not _graphical_only(baseline.snapshot, current):
                raise Conflict("External semantic or unknown change; inspect and recapture")
            check = _check(current, self.root, self.oracle)
            if check.netlist != baseline.check.netlist:
                raise Conflict("External native netlist changed; inspect and recapture")
            if patch.file not in _hierarchy(current, self.root):
                raise Conflict("Patch target is not in the active hierarchy")
            output = apply(current.get(patch.file).decode("utf-8"), patch).encode("utf-8")
            after = current.replace(patch.file, output)
            check_native_selection(dict(current.files), dict(after.files), self.library_cache)
            after_check = _check(after, self.root, self.oracle)
            if _scan(self.project).hashes != current.hashes:
                raise Conflict("Project changed while staging")
            return Plan(self.root, patch.file, current, after, check, after_check, changed)

    def _write(self, expected: Snapshot, desired: Snapshot, file: str) -> None:
        if _scan(self.project).hashes != expected.hashes:
            raise Conflict("Native project changed after review")
        new = desired.get(file)
        if expected.replace(file, new) != desired:
            raise ValueError("Only one existing file may change")
        path = self.project / validate_path(file)
        mode = stat.S_IMODE(path.stat().st_mode)
        fd, name = tempfile.mkstemp(prefix=".cc-edit-", dir=path.parent)
        temp = Path(name)
        try:
            with os.fdopen(fd, "wb") as stream:
                os.fchmod(stream.fileno(), mode)
                stream.write(new)
                stream.flush()
                os.fsync(stream.fileno())
            if _scan(self.project).hashes != expected.hashes:
                raise Conflict("Native project changed before replace")
            os.replace(temp, path)
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            temp.unlink(missing_ok=True)

    def commit(self, plan: Plan, *, accept_netlist_change: bool = False,
               accept_erc_violations: bool = False) -> None:
        """Apply reviewed in-memory plan, not an agent-supplied serialized object."""
        if plan.root != self.root:
            raise Conflict("Wrong root")
        if plan.connectivity_changed and not accept_netlist_change:
            raise Conflict("Explicit review of native netlist change required")
        if plan.after_check.erc_status != "clean" and not accept_erc_violations:
            raise Conflict("Explicit review of ERC violations required")
        with self._lock():
            check_native_selection(dict(plan.before.files), dict(plan.after.files), self.library_cache)
            self._write(plan.before, plan.after, plan.file)

    def rollback(self, plan: Plan) -> None:
        """Restore exact pre-edit bytes only if every native revision still matches."""
        if plan.root != self.root:
            raise Conflict("Wrong root")
        with self._lock():
            self._write(plan.after, plan.before, plan.file)
