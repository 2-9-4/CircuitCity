"""Independent KiCad CLI verification, on a disposable copy of saved native files."""
from dataclasses import dataclass
import json
from pathlib import Path
import subprocess
from typing import Protocol
import xml.etree.ElementTree as ET

from circuitcity.contracts.base import sha256
from circuitcity.storage.workspace import KICAD_VERSION


def _element(e: ET.Element) -> tuple[object, ...]:
    return (e.tag, tuple(sorted(e.attrib.items())), (e.text or "").strip(),
            tuple(sorted((_element(c) for c in e), key=repr)))


@dataclass(frozen=True)
class Netlist:
    components: tuple[tuple[object, ...], ...]
    nets: tuple[tuple[str, tuple[tuple[str, str], ...]], ...]

    @property
    def digest(self) -> str:
        return sha256(json.dumps((self.components, self.nets),
                                 separators=(",", ":"), ensure_ascii=False).encode())


def read_netlist(path: Path) -> Netlist:
    root = ET.parse(path).getroot()
    if root.tag != "export" or root.find("components") is None or root.find("nets") is None:
        raise ValueError("Missing KiCad netlist sections")
    components = root.findall("./components/comp")
    refs = [c.get("ref", "") for c in components]
    if any(not r for r in refs) or len(refs) != len(set(refs)):
        raise ValueError("Unannotated or duplicate component references")
    nets: list[tuple[str, tuple[tuple[str, str], ...]]] = []
    seen: set[tuple[str, str]] = set()
    for net in root.findall("./nets/net"):
        name = net.get("name", "")
        nodes = tuple(sorted((p.get("ref", ""), p.get("pin", "")) for p in net.findall("node")))
        if (not name or any(not a or not b or a not in refs for a, b in nodes)
                or len(set(nodes)) != len(nodes) or seen.intersection(nodes)):
            raise ValueError("Invalid or ambiguous native net membership")
        seen.update(nodes)
        nets.append((name, nodes))
    if len({n for n, _ in nets}) != len(nets):
        raise ValueError("Duplicate net names")
    return Netlist(tuple(sorted((_element(c) for c in components), key=repr)),
                   tuple(sorted(nets)))


@dataclass(frozen=True)
class NativeCheck:
    netlist: Netlist
    erc_status: str
    erc_json: bytes
    version: str


class Oracle(Protocol):
    def check(self, project: Path, root: str, evidence: Path) -> NativeCheck: ...


class KiCadCLI:
    def __init__(self, executable: str = "kicad-cli", timeout: int = 120) -> None:
        self.executable = executable
        self.timeout = timeout

    def _run(self, args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run([self.executable, *args], cwd=cwd, capture_output=True,
                              text=True, timeout=self.timeout, check=False)

    def check(self, project: Path, root: str, evidence: Path) -> NativeCheck:
        version = self._run(["--version"], project)
        if version.returncode or version.stdout.strip() != KICAD_VERSION:
            raise ValueError(f"Expected KiCad {KICAD_VERSION}")
        evidence.mkdir()
        xml = evidence / "netlist.xml"
        erc = evidence / "erc.json"
        sch = project / root
        exported = self._run(["sch", "export", "netlist", "--format", "kicadxml",
                              "-o", str(xml), str(sch)], project)
        if exported.returncode:
            raise ValueError("KiCad netlist export failed: " + exported.stderr)
        checked = self._run(["sch", "erc", "--format", "json", "--severity-all",
                             "--exit-code-violations", "-o", str(erc), str(sch)], project)
        if checked.returncode not in (0, 5):
            raise ValueError("KiCad ERC execution failed: " + checked.stderr)
        raw = erc.read_bytes()
        parsed = json.loads(raw)
        if not isinstance(parsed, dict) or not isinstance(parsed.get("sheets"), list):
            raise ValueError("Invalid KiCad ERC report")
        return NativeCheck(read_netlist(xml), "clean" if checked.returncode == 0 else "violations",
                           raw, KICAD_VERSION)
