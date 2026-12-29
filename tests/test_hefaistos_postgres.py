"""Hefaistos starts the PostgreSQL that the issue's Odoo version needs."""

import pathlib
import re
import unittest

WORKFLOW = pathlib.Path(__file__).parent.parent / ".github/workflows/hefaistos.yml"


class TestPostgresImage(unittest.TestCase):
    def setUp(self):
        self.text = WORKFLOW.read_text()

    def test_odoo_20_gets_postgres_16(self):
        # Odoo 20 does not install on an older one: it uses any_value(), new in PostgreSQL 16
        block = self.text.split("      postgres-image-20:\n", 1)[1]
        default = re.search(r"^        default: (\S+)$", block, re.M).group(1)
        self.assertGreaterEqual(int(re.search(r"pg(\d+)$", default).group(1)), 16)

    def test_the_service_chooses_by_the_version_of_the_issue(self):
        self.assertIn(
            "image: ${{ needs.gate.outputs.version == '20.0' && inputs.postgres-image-20 || inputs.postgres-image }}",
            self.text,
        )


if __name__ == "__main__":
    unittest.main()
