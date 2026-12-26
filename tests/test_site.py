import json
import re
import subprocess
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REQUIRED_DOM_IDS = {
    "app",
    "view",
    "world",
    "wires",
    "panel",
    "q",
    "res",
    "ptxt",
    "pbar",
    "avail",
    "all",
    "chips",
    "dust",
    "zi",
    "zo",
}
REQUIRED_TOP_KEYS = {
    "meta",
    "etapas",
    "categorias",
    "nodos",
    "aristas",
    "indice_items",
}
REQUIRED_NODE_KEYS = {
    "id",
    "nombre",
    "tipo",
    "categoria",
    "etapa",
    "dificultad",
    "prioridad",
    "requiere",
    "produce",
    "como_funciona",
    "nivel_dependencia",
    "desbloquea",
}


class _TagCollector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = set()
        self.has_title = False
        self.has_utf8_meta = False

    def handle_starttag(self, tag, attrs):
        attr_map = dict(attrs)
        if "id" in attr_map:
            self.ids.add(attr_map["id"])
        if tag == "title":
            self.has_title = True
        if tag == "meta" and attr_map.get("charset", "").lower() == "utf-8":
            self.has_utf8_meta = True


class SiteIntegrityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html_path = ROOT / "index.html"
        cls.html = cls.html_path.read_text(encoding="utf-8")

        match = re.search(r"const D=(\{.*?\});\n", cls.html)
        if not match:
            raise AssertionError("Could not find embedded `const D={...};` in index.html")
        cls.data = json.loads(match.group(1))
        cls.json_files = sorted(ROOT.glob("granjas_*.json"))

    def test_html_structure(self):
        self.assertTrue(
            self.html.lstrip().lower().startswith("<!doctype html>"),
            "index.html must start with <!DOCTYPE html>",
        )
        parser = _TagCollector()
        parser.feed(self.html)
        parser.close()

        self.assertTrue(parser.has_utf8_meta, "Missing <meta charset=\"utf-8\">")
        self.assertTrue(parser.has_title, "Missing <title> element")
        missing_ids = REQUIRED_DOM_IDS - parser.ids
        self.assertFalse(missing_ids, f"Missing required DOM IDs: {sorted(missing_ids)}")

    def test_inline_js_syntax(self):
        scripts = re.findall(r"<script>([\s\S]*?)</script>", self.html)
        self.assertEqual(len(scripts), 1, f"Expected 1 inline <script> block, found {len(scripts)}")

        with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8") as tmp:
            tmp.write(scripts[0])
            tmp.flush()
            result = subprocess.run(
                ["node", "--check", tmp.name],
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(
            result.returncode,
            0,
            f"node --check failed:\n{result.stderr}",
        )

    def test_embedded_data_matches_json_file(self):
        self.assertEqual(
            len(self.json_files),
            1,
            f"Expected exactly 1 granjas_*.json file, found: {[p.name for p in self.json_files]}",
        )
        source_json = json.loads(self.json_files[0].read_text(encoding="utf-8"))
        self.assertEqual(
            self.data,
            source_json,
            f"Embedded `const D` in index.html does not match {self.json_files[0].name}",
        )

    def test_data_schema_and_references(self):
        d = self.data
        missing_top = REQUIRED_TOP_KEYS - set(d.keys())
        self.assertFalse(missing_top, f"Missing top-level keys: {sorted(missing_top)}")

        for key in ("etapas", "categorias", "nodos", "aristas", "indice_items"):
            self.assertTrue(d[key], f"Top-level collection '{key}' must be non-empty")

        nodes = {}
        for n in d["nodos"]:
            missing = REQUIRED_NODE_KEYS - set(n.keys())
            self.assertFalse(missing, f"Node {n.get('id')} missing keys: {sorted(missing)}")
            nid = n["id"]
            self.assertNotIn(nid, nodes, f"Duplicate node id: {nid}")
            nodes[nid] = n

        stage_ids = {e["id"] for e in d["etapas"]}
        categories = set(d["categorias"])

        for nid, n in nodes.items():
            self.assertIn(n["etapa"], stage_ids, f"Invalid etapa on node {nid}")
            self.assertIn(n["categoria"], categories, f"Invalid categoria on node {nid}")

            req = n["requiere"]
            for r in req["todo"]:
                self.assertIn(r, nodes, f"Missing todo ref '{r}' in node '{nid}'")
            for grp in req["alguno_de"]:
                self.assertTrue(grp, f"Empty alguno_de group in node '{nid}'")
                for r in grp:
                    self.assertIn(r, nodes, f"Missing alguno_de ref '{r}' in node '{nid}'")
            for r in req["recomendado"]:
                self.assertIn(r, nodes, f"Missing recomendado ref '{r}' in node '{nid}'")
            for u in n["desbloquea"]:
                self.assertIn(u, nodes, f"Missing desbloquea ref '{u}' in node '{nid}'")

        valid_edge_types = {"obligatoria", "alternativa", "recomendada"}
        for a in d["aristas"]:
            self.assertIn(a["desde"], nodes, f"Bad edge source: {a}")
            self.assertIn(a["hacia"], nodes, f"Bad edge target: {a}")
            self.assertIn(a["tipo"], valid_edge_types, f"Bad edge tipo: {a}")

        for item, nids in d["indice_items"].items():
            self.assertTrue(nids, f"indice_items entry '{item}' is empty")
            for nid in nids:
                self.assertIn(nid, nodes, f"Bad node ref '{nid}' in indice_items['{item}']")

    def test_graph_consistency_and_acyclic(self):
        d = self.data
        nodes = {n["id"]: n for n in d["nodos"]}

        # Cycle check (3-color DFS) over hard dependencies
        adj = {nid: [] for nid in nodes}
        for a in d["aristas"]:
            if a["tipo"] != "recomendada":
                adj[a["desde"]].append(a["hacia"])

        color = {nid: 0 for nid in nodes}  # 0=white, 1=gray, 2=black

        def dfs(u):
            color[u] = 1
            for v in adj[u]:
                self.assertNotEqual(color[v], 1, f"Cycle detected at edge {u} -> {v}")
                if color[v] == 0:
                    dfs(v)
            color[u] = 2

        for nid in nodes:
            if color[nid] == 0:
                dfs(nid)

        # Edges and desbloquea consistency
        expected_edges = set()
        expected_unlocks = {nid: set() for nid in nodes}
        for n in d["nodos"]:
            nid = n["id"]
            for req in n["requiere"]["todo"]:
                expected_edges.add((req, nid, "obligatoria"))
                expected_unlocks[req].add(nid)
            for grp in n["requiere"]["alguno_de"]:
                for req in grp:
                    expected_edges.add((req, nid, "alternativa"))
                    expected_unlocks[req].add(nid)
            for req in n["requiere"]["recomendado"]:
                expected_edges.add((req, nid, "recomendada"))

        actual_edges = {(a["desde"], a["hacia"], a["tipo"]) for a in d["aristas"]}
        self.assertEqual(actual_edges, expected_edges, "aristas do not match requiere fields")

        for nid, n in nodes.items():
            self.assertEqual(
                set(n["desbloquea"]),
                expected_unlocks[nid],
                f"desbloquea mismatch for node '{nid}'",
            )

    def test_ui_assets_cover_data(self):
        categories = set(self.data["categorias"])

        m_col = re.search(r"const COL=\{([^}]+)\};", self.html)
        m_ic = re.search(r"const IC=\{([^}]+)\};", self.html)
        m_sc = re.search(r"const SC=\[([^\]]+)\];", self.html)
        self.assertIsNotNone(m_col, "Missing COL map in index.html")
        self.assertIsNotNone(m_ic, "Missing IC map in index.html")
        self.assertIsNotNone(m_sc, "Missing SC array in index.html")

        col_keys = set(re.findall(r"(\w+):", m_col.group(1)))
        self.assertTrue(
            categories <= col_keys,
            f"Categories missing from COL: {sorted(categories - col_keys)}",
        )

        icon_pairs = re.findall(r"(\w+):'([^']+)'", m_ic.group(1))
        ic_map = dict(icon_pairs)
        self.assertTrue(
            categories <= set(ic_map.keys()),
            f"Categories missing from IC: {sorted(categories - set(ic_map.keys()))}",
        )

        for key, grid in ic_map.items():
            rows = grid.split("|")
            self.assertEqual(len(rows), 8, f"Icon '{key}' must have 8 rows, got {len(rows)}")
            for idx, row in enumerate(rows):
                self.assertEqual(
                    len(row),
                    8,
                    f"Icon '{key}' row {idx} must have length 8, got {len(row)}",
                )

        stage_colors = re.findall(r"'#[0-9a-fA-F]+'", m_sc.group(1))
        self.assertGreaterEqual(
            len(stage_colors),
            len(self.data["etapas"]),
            "SC array must cover all etapas",
        )


if __name__ == "__main__":
    unittest.main()
