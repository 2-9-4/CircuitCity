import unittest
from tempfile import TemporaryDirectory
from pathlib import Path
from block_edit import plan
from test_design_blocks import netlist

class BlockEditTests(unittest.TestCase):
    def test_shared_and_independent(self):
        with TemporaryDirectory() as d:
            project=Path(d)
            (project/"A.kicad_sch").touch()
            (project/"B.kicad_sch").touch()
            for name,refs in [("A.kicad_sch",["R1","R3"]),("B.kicad_sch",["R1"])]:
                root='(kicad_sch (sheet (uuid "sheet0") (property "Sheetfile" "A.kicad_sch")) (sheet (uuid "sheet1") (property "Sheetfile" "'+name+'")))'
                result=plan(root,project,netlist(),"R1")
                self.assertEqual(result["affected_refs"],refs)
                self.assertEqual(result["shared_definition"],len(refs)>1)

if __name__=="__main__":
    unittest.main()
