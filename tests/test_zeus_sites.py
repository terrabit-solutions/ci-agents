"""Tests of the list of places Zeus has to judge when he comes back to an issue.

Run from the repository root: python3 -m unittest discover -s tests
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SALE = """
class SaleOrder(models.Model):
    _inherit = "sale.order"
    flag = fields.Boolean()

    @api.onchange("so_type")
    def _onchange_so_type(self):
        res = super()._onchange_so_type()
        if self.flag and not self.locked:
            self.flag = False
        return res

    def _prepare_invoice(self):
        vals = super()._prepare_invoice()
        vals["flag"] = self.flag
        return vals

    def unrelated(self):
        return 1
"""
DIFF = """### store/models/sale.py (modified)
@@ -1 +1 @@
+    @api.onchange("so_type")
+        if self.flag and not self.locked:
+            self.flag = False
### store/tests/test_x.py (added)
@@ -0 +1 @@
+        order.unrelated()
"""


class TestSites(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.write(".zeus/context.json", json.dumps({"merged_fixes": [{"number": 5}]}))
        self.write(".zeus/diffs/5.diff", DIFF)
        self.write("store/models/sale.py", SALE)

    def write(self, path, text):
        (self.root / path).parent.mkdir(parents=True, exist_ok=True)
        (self.root / path).write_text(text)

    def collect(self):
        subprocess.run([sys.executable, "-I", str(ROOT / "zeus/sites.py"), ".zeus", "o/bitshop"],
                       cwd=self.root, check=True, capture_output=True)
        data = json.loads((self.root / ".zeus/sites.json").read_text())
        return data, {s["where"].split(" (")[1][:-1]: s for s in data["sites"]}

    def test_places_around_the_fix(self):
        self.write("rma/models/rma.py", "class R:\n    def fee(self):\n        return self.order._prepare_invoice()\n")
        self.write("rma/tests/test_rma.py", "def test_it(o):\n    o._prepare_invoice()\n")
        self.write(".zeus/suite/odoo/addons/sale/wizard/advance.py", "def down(o):\n    return o._prepare_invoice()\n")
        self.write(".zeus/suite/market/m.py", "def values(b):\n    return {'so_type': b.type.id}\ndef reads(o):\n    return o.so_type\n")
        self.write(".zeus/suite/market/broken.py", "def flag(:\n")
        data, places = self.collect()
        self.assertEqual((data["values"], data["triggers"]), (["flag"], ["so_type"]))
        self.assertEqual(data["methods"], ["_onchange_so_type", "_prepare_invoice"])
        # Not the super() calls, the tests, nor who only reads the trigger.
        self.assertEqual(set(places), {"_onchange_so_type", "_prepare_invoice", "fee", "down", "values"})
        self.assertEqual(places["fee"]["where"], "rma/models/rma.py:3 (fee)")
        self.assertEqual((places["down"]["repo"], places["fee"]["repo"]), ("odoo", "bitshop"))

    def test_two_judgements_side_by_side(self):
        def pair():
            return subprocess.run([sys.executable, "-I", str(ROOT / "zeus/sites.py"), "--pair", ".zeus", "first"],
                                  cwd=self.root, check=True, capture_output=True, text=True).stdout.strip()
        self.write("first", '{"decision": "done"}')
        self.assertEqual(pair(), "compare=false")  # the second one left nothing
        self.write(".zeus/decision.json", "{broken")
        self.assertEqual(pair(), "compare=false")
        self.assertFalse((self.root / ".zeus/decision.json").exists())
        self.write(".zeus/decision.json", '{"decision": "cases"}')
        self.assertEqual(pair(), "compare=true")
        self.assertEqual(json.loads((self.root / ".zeus/first.json").read_text())["decision"], "done")
        self.assertEqual(json.loads((self.root / ".zeus/second.json").read_text())["decision"], "cases")
        self.assertFalse((self.root / ".zeus/decision.json").exists())

    def test_a_name_used_everywhere_is_only_named(self):
        self.write("many/m.py", "".join(f"def f{n}(o):\n    o._prepare_invoice()\n" for n in range(31)))
        data, places = self.collect()
        self.assertEqual(data["too_common"], ["_prepare_invoice"])
        self.assertNotIn("f1", places)


if __name__ == "__main__":
    unittest.main()
