import unittest
from design_blocks import instances, board_geometry

def netlist():
    comps=[]
    nets=[]
    for i in range(2):
        a,b=f"R{2*i+1}",f"R{2*i+2}"
        for j,ref in enumerate((a,b)):
            comps.append([ref,"10k","R",[["tstamps",f"/sheet{i}/"]],f"sym{j}"])
        nets += [[f"in{i}",[[a,"1"]]],[f"mid{i}",[[a,"2"],[b,"1"]]],[f"out{i}",[[b,"2"]]]]
    return {"components":comps,"nets":nets}

def board(x,y,net):
    return f'''(kicad_pcb
    (footprint "R" (at {x} {y}) (layer "F.Cu") (property "Reference" "R1"))
    (footprint "R" (at {x+5} {y} 90) (layer "F.Cu") (property "Reference" "R2"))
    (segment (start {x+1} {y}) (end {x+4} {y}) (width 0.25) (layer "F.Cu") (net "{net}")))'''

class DesignBlockTests(unittest.TestCase):
    def test_independent_nets(self):
        self.assertEqual(len(instances(netlist())),2)
        n=netlist()
        n["nets"][1][1].extend(n["nets"][4][1])
        with self.assertRaises(ValueError):
            instances(n)
    def test_layout_translation(self):
        a=board_geometry(board(0,0,"MID"),["R1","R2"],"MID")
        b=board_geometry(board(100,80,"other"),["R1","R2"],"other")
        self.assertEqual(a["footprints"],b["footprints"])
        self.assertEqual(a["segments"],b["segments"])
    def test_missing_copper(self):
        with self.assertRaises(ValueError):
            board_geometry(board(0,0,"MID"),["R1","R2"],"wrong")

if __name__=="__main__":
    unittest.main()
