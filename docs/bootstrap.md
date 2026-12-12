# Foundation (#2)

Linux, Python 3.10+, Git (2.28+). From a checkout:

```sh
python3 -m venv .venv
source .venv/bin/activate
pip install '.[dev]'
circuitcity init ~/projects/my-board
circuitcity info ~/projects/my-board
circuitcity snapshot ~/projects/my-board -m "Saved schematic edits"
circuitcity serve
```

Open native/my-board.kicad_pro in stock KiCad. The empty board and schematic use the committed 10.0.9 format; the project JSON uses KiCad defaults. Close editors before snapshotting. No model, account, API key, service or CAD compiler needed. The API serves only GET /health (and FastAPI schema/docs), on 127.0.0.1:8765 by default. It does not accept project paths or run tools.

Workspace layout:

- circuitcity.json: versioned Pydantic manifest, UUID identity, name and supported KiCad version. Native root path is derived from the validated name.
- native/: user-editable native CAD files and library tables.
- .state/project.sqlite3: local project metadata; not committed to Git.
- reports/: reserved for generated reports; not snapshotted yet.
- .git/: local project snapshot history, no remotes added.
- Shared knowledge: $XDG_DATA_HOME/circuitcity/knowledge (fallback ~/.local/share/circuitcity/knowledge), or --knowledge-root. Contains knowledge.sqlite3 and blobs/. This is independent of each project, not automatically added to Git. Select the same cache for multiple projects.

SQLite migrations run in a transaction, use independent application IDs and schema versions, refuse unknown/future databases, enable WAL. The initial tables are only namespaces for future work (#3/#4/#8). There is no catalog or task scheduler yet. Cache path is an invocation setting, not embedded in the portable project manifest.

Snapshots stage only explicit native file types, the manifest and ignore file; they reject symlinks, visible editor locks, unrelated tracked paths and pre-staged changes. A no-op returns the current commit. They capture saved files, not editor buffers, and do not provide a concurrent-editor lock or semantic reconciliation. Use only one writer at a time; #13 owns that protocol. Do not store credentials in native CAD files or the manifest (no content-level secret scanner). Reports, SQLite, environment files and backups are not snapshotted. Native design-block JSON, 3D model assets and external libraries are not covered yet. Initialization requires a nonexistent directory; importing existing projects is future work.

## Tests

```sh
pytest
ruff check circuitcity tests benchmarks/run_fixtures.py
mypy
python benchmarks/run_fixtures.py
# Optional native oracle; requires exactly KiCad 10.0.9:
python benchmarks/run_fixtures.py --native --output /tmp/cc-native-result
# Or omit --output to retain a uniquely named scratch directory under /tmp:
python benchmarks/run_fixtures.py --native
```

Default CI installs dependencies over the network, then runs tests without network access or provider credentials. Offline installation itself requires a pre-populated wheelhouse. The fixture runner validates all committed fixture checksums, runs the existing issue #1 pure-Python unittest suite, and only executes the native oracle on explicit request and a scratch copy. The pin is an upstream patch version, not a distribution package hash; no claim that every CAD operation is qualified. Native mode also creates a fresh workspace and exports its netlist, ERC and DRC reports using the pinned CLI; violations on a blank board are not execution failures. The runner retains the output directory (including fixture/report.json and workspace-smoke/report.json) on success or failure. Remove it manually when finished. GUI edit/save validation is separate. Do not confuse offline tests with native KiCad validation.
