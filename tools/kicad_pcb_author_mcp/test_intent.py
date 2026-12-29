"""Offline regressions for fail-closed placement and coordinate-free intent."""
import copy
import unittest
from unittest.mock import patch
from . import floorplan_solver as floor
from .intent import compile_intent, supply_bindings, audit_links
from .routing_and_pdn import _parse_capacitance_f
from .constructive import construct_placement


def part(ref, x=5, size=1.1):
    return dict(ref=ref, x=x, y=5., rot_deg=0, layer="F.Cu", locked=False,
                courtyard_bbox_mm=[x-size,5-size,x+size,5+size],
                local_courtyard_mm=[-size,-size,size,size],
                pads=[dict(num=str(i),net=n,x=x+dx,y=5.,lx=dx,ly=0.)
                      for i,n,dx in [(1,"+3V3",-.5),(2,"GND",.5)]])


class IntentTests(unittest.TestCase):
    def setUp(self):
        self.parts = {r:part(r) for r in ("U1","U2","C1","C2")}
        self.intent = {"links":[{"from":"U1.1","to":"C1.1","max_mm":3.5}]}

    def test_parser(self):
        for v in ("2u2","2u2 X5R 25V","2.2uF","2µ2","2μ2"):
            self.assertAlmostEqual(_parse_capacitance_f(v),2.2e-6,places=14)
        self.assertAlmostEqual(_parse_capacitance_f("4n7"),4.7e-9,places=14)
        self.assertIsNone(_parse_capacitance_f("DNP 25V"))

    def test_binding_independent_of_order_and_coordinates(self):
        def match(caps):
            return supply_bindings(self.parts,caps,["U2","U1"],{})
        expected = match(["C1","C2"])
        self.assertEqual({i["target_ic"] for i in expected.values()},{"U1","U2"})
        self.parts["C2"]["x"] = -100.
        self.assertEqual(expected,match(["C2","C1"]))

    def test_budget_and_connectivity(self):
        _, links = compile_intent(self.parts,self.intent)
        self.parts["C1"]["pads"][0]["x"] += 10
        self.assertFalse(audit_links(self.parts,links)[0]["ok"])
        self.intent["links"][0]["to"]="C1.2"
        with self.assertRaises(ValueError):
            compile_intent(self.parts,self.intent)

    def test_antenna_weight(self):
        self.assertEqual(floor._auto_net_weight("/A/V_ANT_SW",{}),8)
        self.assertEqual(floor._auto_net_weight("/A/RF_IN_50R",{}),25)

    def test_no_write_when_infeasible(self):
        board = dict(footprints=list(self.parts.values()), board_bbox_mm=[0,0,6,6])
        clusters=[dict(cluster_id=r,members=[r]) for r in self.parts]
        with patch.object(floor,"extract_rich_board",return_value=board), patch.object(floor,"apply_board_ops") as write:
            for locked in ([],list(self.parts)):
                result=floor.solve_floorplan("unused",clusters,iterations=0,restarts=1,
                                             locked_clusters=locked,output_pcb="unused")
                self.assertFalse(result["ok"])
                write.assert_not_called()
            with self.assertRaises(ValueError):
                floor.solve_floorplan("unused",clusters+clusters)
            board["board_bbox_mm"]=[0,0,25,25]
            res=floor.solve_floorplan("unused",clusters,iterations=0,restarts=1)
            self.assertTrue(res["ok"],res)
            self.assertEqual(res["solved_metrics"]["overlap_pairs"],0)

    def test_constructive(self):
        rich=dict(footprints=list(self.parts.values()),board_bbox_mm=[0,0,25,25])
        initial=copy.deepcopy(rich)
        fixed={"U1":[5,5,0],"U2":[15,15,90]}
        result=construct_placement(rich,fixed,self.intent)
        self.assertTrue(result["ok"])
        self.assertEqual(rich,initial)
        self.intent["links"][0]["max_mm"]=.1
        self.assertFalse(construct_placement(rich,fixed,self.intent)["ok"])
        rich["track_count"]=1
        with self.assertRaises(ValueError):
            construct_placement(rich,fixed)


    def test_reaudit_keeps_assigned_pin(self):
        from .intent import audit_bindings
        plan = dict(cap_ref="C1", target_ic="U1", target_pin="1", rail="+3V3",
                    max_dist_mm=3.5, distance_mm=0, within_target=True)
        self.parts["U1"]["pads"][0]["x"] += 5
        checked = audit_bindings(self.parts, [plan])[0]
        self.assertFalse(checked["within_target"])
        self.assertTrue(plan["within_target"])
        with self.assertRaises(ValueError):
            audit_bindings(self.parts, [plan, plan])
        with self.assertRaises(ValueError):
            audit_bindings(self.parts, [dict(plan, rail="GND")])

    def test_back_probe_bank(self):
        front = part("U1")
        for p in front["pads"]:
            p.update(w=1.,h=1.,is_smd=True)
        probes = []
        for i,n in enumerate(["+3V3","GND"]):
            f = part("TP"+str(i+1))
            f["pads"] = [dict(num="1",net=n,x=5.,y=5.,lx=0.,ly=0.,w=1.,h=1.,is_smd=True)]
            probes.append(f)
        board = dict(footprints=[front,*probes],board_bbox_mm=[0,0,20,20])
        bank = dict(name="supply",center=[7.25,5],rows=[["TP1","TP2"]])
        def solve(group):
            return construct_placement(board,{"U1":[5,5,0]},probe_banks=[group])
        result = solve(bank)
        self.assertTrue(result["ok"])
        self.assertEqual(result,solve(bank))
        a,b = result["footprints"][-2:]
        self.assertEqual((a["layer"],b["layer"]),("B.Cu","B.Cu"))
        self.assertEqual(a["x"]-b["x"],4.5)
        front["pads"][0].update(is_smd=False,is_pth=True)
        self.assertNotEqual(result,solve(bank))
        for bad in (dict(bank,pitch=2),dict(bank,rows=[["TP2","TP2"]])):
            with self.assertRaises(ValueError):
                solve(bad)
        probes[0]["pads"][0]["lx"] = .1
        with self.assertRaises(ValueError):
            solve(bank)

    def test_reserved_area(self):
        from .intent import validate_corridors, audit_corridors
        rich=dict(footprints=list(self.parts.values()),board_bbox_mm=[0,0,25,25])
        fixed={"U1":[5,5,0],"U2":[15,15,90]}
        with self.assertRaises(ValueError):
            construct_placement(rich,fixed,corridors=[[4,4,6,6]])
        with self.assertRaises(ValueError):
            validate_corridors([[0,1,1,0]])
        region=[[7,4,9,6]]
        board=dict(footprints=[],track_count=1,vias=[])
        with self.assertRaises(ValueError):
            audit_corridors(board,region)
        board["track_boxes"]=[dict(layer="F.Cu",net="GND",bbox=[6,5,8,7])]
        self.assertFalse(audit_corridors(board,region)[0]["ok"])
        board["track_boxes"][0]["bbox"]=[4,5,6,7]
        self.assertTrue(audit_corridors(board,region)[0]["ok"])
        board["vias"].append(dict(net="GND",x=6.9,y=5.,size_mm=.55))
        self.assertFalse(audit_corridors(board,region)[0]["ok"])

    def test_inferred_binding_failure(self):
        board=dict(footprints=[part("U1"),part("C1")],board_bbox_mm=[0,0,25,25])
        result=construct_placement(board,{"U1":[5,5,0],"C1":[12,5,0]})
        self.assertFalse(result["ok"])
        self.assertFalse(result["bindings"][0]["within_target"])

    def test_joint_pin_bank(self):
        from .pin_bank import solve_pin_bank
        ic=part("U1",size=5)
        ic["pads"]=[dict(num=str(i),net="+3V3",x=9.,y=3+i) for i in range(5)]
        caps=[(part(f"C{i}",size=.65),dict(target_pin=str(i),rail="+3V3",max_dist_mm=3.5))
              for i in range(5)]
        rects={"U1":[0,0,10,10]}
        poses=solve_pin_bank(ic,caps,rects,[0,0,25,25],.15,.1)
        self.assertEqual(len(poses),5)
        self.assertEqual(poses,solve_pin_bank(ic,caps,rects,[0,0,25,25],.15,.1))
        rects["blocked"]=[10,0,15,10]
        self.assertIsNone(solve_pin_bank(ic,caps,rects,[0,0,25,25],.15,.1))


if __name__ == "__main__":
    unittest.main()

