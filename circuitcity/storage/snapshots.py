"""Explicit, local Git snapshots. Never stage the whole workspace."""
import os
from pathlib import Path
import subprocess

NATIVE_SUFFIXES = {
    ".kicad_pro", ".kicad_sch", ".kicad_pcb", ".kicad_sym", ".kicad_mod",
    ".kicad_dru", ".kicad_wks",
}
NATIVE_NAMES = {"sym-lib-table", "fp-lib-table", "design-block-lib-table"}


def _git(root: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    result = subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=CircuitCity",
         "-c", "user.email=circuitcity@localhost", "-c", "commit.gpgsign=false",
         "-c", "core.quotePath=false", "--literal-pathspecs", *args],
        cwd=root, env=env, check=True, capture_output=True, text=True, timeout=60,
    )
    return result.stdout


def _allowed(relative: Path) -> bool:
    if relative.as_posix() in {".gitignore", "circuitcity.json"}:
        return True
    if not relative.parts or relative.parts[0] != "native":
        return False
    if any(p.startswith((".", "~")) or p.endswith("-backups") for p in relative.parts):
        return False
    return relative.suffix in NATIVE_SUFFIXES or relative.name in NATIVE_NAMES


def snapshot(root: Path, message: str, *, initialize: bool = False) -> str:
    root = root.resolve()
    if initialize:
        _git(root, "init", "--initial-branch=main")
    if not (root / ".git").is_dir() or (root / ".git").is_symlink():
        raise ValueError("Not a dedicated workspace Git repository")
    if Path(_git(root, "rev-parse", "--show-toplevel").strip()).resolve() != root:
        raise ValueError("Workspace Git root mismatch")
    if _git(root, "diff", "--cached", "--name-only", "-z"):
        raise ValueError("Index has staged changes; refusing to include them in a snapshot")
    tracked = {Path(p) for p in _git(root, "ls-files", "-z").split("\0") if p}
    if any(not _allowed(p) for p in tracked):
        raise ValueError("Git contains paths outside the snapshot allowlist")
    candidates = {Path(".gitignore"), Path("circuitcity.json")}
    native = root / "native"
    if not native.is_dir() or native.is_symlink():
        raise ValueError("Missing or symlinked native directory")
    for current, dirs, names in os.walk(native, followlinks=False):
        folder = Path(current)
        for name in dirs + names:
            if (folder / name).is_symlink():
                raise ValueError("Symlinks are not supported in native projects")
        for name in names:
            path = folder / name
            rel = path.relative_to(root)
            if name.endswith(".lck") or name.startswith("~"):
                raise ValueError("Close KiCad editors before taking a snapshot")
            if _allowed(rel):
                if not path.is_file():
                    raise ValueError(f"Not a regular native file: {rel}")
                candidates.add(rel)
    for rel in candidates:
        if (root / rel).is_symlink() or not (root / rel).is_file():
            raise ValueError(f"Missing or symlinked workspace file: {rel}")
    # Include tracked deletions but never broad directory pathspecs.
    paths = sorted(candidates | tracked)
    try:
        _git(root, "add", "-A", "-f", "--", *(p.as_posix() for p in paths))
        if _git(root, "diff", "--cached", "--name-only", "-z"):
            _git(root, "commit", "--no-verify", "-m", message)
    except BaseException:
        # Preserve the working tree. The index is empty on entry.
        if not initialize:
            _git(root, "reset", "--mixed", "HEAD")
        raise
    return _git(root, "rev-parse", "HEAD").strip()
