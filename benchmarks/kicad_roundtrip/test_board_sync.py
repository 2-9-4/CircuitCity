import unittest
from board_sync import patch_board, parity

BOARD = '''(kicad_pcb (version 20250101)
 (footprint "R" (uuid "f1") (path "/sheet1/sym")
   (property "Reference" "R1") (property "Value" "10k" (at 1 2))
   (pad "1" smd rect (at 1 2) (net 1 "MID")))
 (footprint "R" (uuid "f2") (path "/sheet2/sym")
   (property "Reference" "R3") (property "Value" "10k" (at 3 4)))
 (segment (start 1 2) (end 3 4) (uuid "route")))'''
COMPS = [["R1","22k","R",[["tstamps","/sheet1/"]],"sym"],
         ["R3","22k","R",[["tstamps","/sheet2/"]],"sym"]]

class BoardTests(unittest.TestCase):
    def test_patch(self):
        result, identities = patch_board(BOARD, COMPS, ["R1","R3"], "10k")
        self.assertEqual(result, BOARD.replace('property "Value" "10k"', 'property "Value" "22k"'))
        self.assertEqual(identities["R1"]["footprint_uuid"], "f1")
    def test_wrong_path(self):
        with self.assertRaises(ValueError):
            patch_board(BOARD.replace("/sheet2/sym", "/sheet1/sym"), COMPS, ["R1","R3"], "10k")
    def test_old_value(self):
        with self.assertRaises(ValueError):
            patch_board(BOARD, COMPS, ["R1","R3"], "1k")
    def test_parity(self):
        self.assertEqual(parity({"drc":{"stdout":"Found 0 schematic parity issues"}}), 0)
        self.assertIsNone(parity({"drc":{"stdout":""}}))

if __name__ == "__main__":
    unittest.main()
