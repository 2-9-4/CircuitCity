import unittest
from topology import old_objects, footprint_match, changed

BOARD = '''(kicad_pcb (version 20250101)
 (footprint "R" (uuid "f1") (path "/sheet1/sym")
  (property "Reference" "R1") (property "Value" "10k"))
 (segment (start 1 2) (end 3 4) (uuid "trace")))'''
ADDED = '''(footprint "R" (uuid "f2") (path "/sheet2/sym")
 (property "Reference" "R2") (property "Value" "4.7k"))'''
BOTH = BOARD[:-1] + ADDED + ")"
COMP = {"components":[["R1","10k","R",[["tstamps","/sheet1/"]],"sym"],
                       ["R2","4.7k","R",[["tstamps","/sheet2/"]],"sym"]]}

class TopologyTests(unittest.TestCase):
    def test_add_preserves_old(self):
        self.assertTrue(old_objects(BOARD, BOTH)["preserved"])
        self.assertFalse(old_objects(BOARD, BOTH.replace("(end 3 4)", "(end 3 5)"))["preserved"])
    def test_footprint_identity(self):
        self.assertTrue(footprint_match(BOTH, COMP)["pass"])
        self.assertFalse(footprint_match(BOTH.replace("/sheet2/sym","/sheet1/sym"), COMP)["pass"])
    def test_missing_and_duplicate_uuid(self):
        self.assertFalse(footprint_match(BOARD, COMP)["pass"])
        self.assertFalse(footprint_match(BOTH.replace('"f2"', '"f1"'), COMP)["pass"])
    def test_manifest_delta(self):
        self.assertEqual(changed({"x":"1","y":"2"}, {"x":"1","z":"3"}), ["y","z"])

if __name__ == "__main__":
    unittest.main()
