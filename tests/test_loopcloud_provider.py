"""samples_find over a synthetic Loopcloud catalogue built in a temp dir (never the real one)."""
import _paths  # noqa: F401  (puts the repo root on sys.path)
import importlib.util
import json
import sqlite3
import unittest
import uuid
from unittest import mock

from fl_studio import registry, tools
from fl_studio.providers import loopcloud as cat

ROOT = uuid.UUID("00000000-7001-0000-0000-000000000000")
PACK = uuid.UUID(int=0xABCDEF123456)
PRESENT = {"always": lambda: True, "loopcloud_catalogue_present": lambda: True}
ABSENT = {"always": lambda: True, "loopcloud_catalogue_present": lambda: False}


def U(n):
    return uuid.UUID(int=n)


TAGS = {U(1): (U(100), "System Tags"), U(2): (U(1), "Genres"), U(3): (U(2), "Techno"),
        U(5): (U(1), "Key"), U(6): (U(5), "F"), U(7): (U(5), "Minor"), U(8): (U(5), "C"),
        U(9): (U(1), "Instruments"), U(10): (U(9), "Drum"), U(11): (U(10), "Kick"), U(12): (U(9), "Bass"),
        U(13): (U(1), "Content Types"), U(14): (U(13), "Loops")}
FILES = [  # rowid, name, bpm, tags, (bass, brightness)
    (10, "Kick_130_F.wav", 130, [3, 6, 7, 11, 14], (0.9, 60)),
    (11, "Kick_131_F.wav", 131, [3, 6, 7, 11, 14], (0.89, 61)),
    (12, "Bass_128_C.wav", 128, [3, 8, 12, 14], (0.95, 40)),
]
ANALYSIS = ("item_row_id, fileDuration, averageRMS, peakLevel, stereoWidth, bassProportion, trebleProportion, "
            "transientStrength, thumpStrength, spectralCentroid, swing, rhythmicDensity")


def build_catalogue(base):
    lib = base / "Loopcloud"
    (lib / "Test Pack (abcdef123456)").mkdir(parents=True)
    xml = ['<?xml version="1.0" encoding="UTF-8"?>', "<cache>"]
    xml += [f'  <LcTag uuid="{u}" parentId="{parent}" name="{name}"/>' for u, (parent, name) in TAGS.items()]
    (base / "tags.cache").write_text("\n".join(xml + ["</cache>"]), encoding="utf-8")
    db = sqlite3.connect(base / "local.db")
    db.executescript("""
        CREATE TABLE CLOUDITEMS(name TEXT,bpm REAL,parentuuid BLOB,itemuuid BLOB PRIMARY KEY NOT NULL,isDirectory INTEGER,syncFlag INTEGER);
        CREATE TABLE TagIdMap(tagId INTEGER NOT NULL,taguuid BLOB NOT NULL,PRIMARY KEY(tagid));
        CREATE TABLE AssignedTags(tagId INTEGER NOT NULL,itemrowId INTEGER NOT NULL,PRIMARY KEY (itemrowId, tagId));
        CREATE TABLE AttributeIdMap(attributeId INTEGER NOT NULL,attributeName TEXT NOT NULL,PRIMARY KEY(attributeId));
        CREATE TABLE AssignedAttributes(itemrowId INTEGER NOT NULL,attributeId INTEGER NOT NULL,value INTEGER NOT NULL,PRIMARY KEY (itemrowId, attributeId));
    """)
    cols = ", ".join(f"{c} real" for c in cat.ANALYSIS_FIELDS)
    db.execute(f"CREATE TABLE audio_attributes(item_row_id integer PRIMARY KEY NOT NULL, {cols})")
    ins = "INSERT INTO CLOUDITEMS(rowid,name,bpm,parentuuid,itemuuid,isDirectory,syncFlag) VALUES (?,?,?,?,?,?,0)"
    db.execute(ins, (1, "ROOT", 0, None, ROOT.bytes, 1))
    db.execute(ins, (2, "Test Pack", 0, ROOT.bytes, PACK.bytes, 1))
    for rid, name, bpm, tags, (bass, bright) in FILES:
        (lib / "Test Pack (abcdef123456)" / name).write_bytes(b"x" * 10)
        db.execute(ins, (rid, name, bpm, PACK.bytes, U(rid + 1000).bytes, 0))
        for tag in tags:
            db.execute("INSERT OR IGNORE INTO TagIdMap VALUES (?,?)", (tag, U(tag).bytes))
            db.execute("INSERT INTO AssignedTags VALUES (?,?)", (tag, rid))
        db.execute("INSERT INTO AssignedAttributes VALUES (?,?,?)", (rid, 4, 10))
        db.execute(f"INSERT INTO audio_attributes({ANALYSIS}) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                   (rid, 7.4, 0.3, 1.0, 0.1, bass, 0.01, 0.01, 0.3, bright, 0.0, 0.25))
    db.execute("INSERT INTO AttributeIdMap VALUES (4,'file_size')")
    db.commit()
    db.close()
    return cat.Catalogue(base / "local.db", base / "tags.cache", lib, [lib])


class TestSamplesFind(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = cat.private_temp_dir("fl_studio_loopcloud_test_")
        cls.catalogue = build_catalogue(cls._tmp.__enter__())

    @classmethod
    def tearDownClass(cls):
        cls._tmp.__exit__(None, None, None)

    def call(self, query, predicates=PRESENT):
        return tools.samples_find(query, catalogue=self.catalogue, predicates=predicates)

    def test_find_by_instrument_and_key(self):
        result = self.call({"action": "find", "instrument": "Kick", "key": "F minor", "local_only": False,
                            "bpm": 130, "limit": 5})
        self.assertTrue(result["ok"], result)
        self.assertEqual([r["name"] for r in result["result"]["results"]], ["Kick_130_F.wav", "Kick_131_F.wav"])
        self.assertEqual(result["route"], {"provider": "files", "evidence": "native_test"})  # exercised for real 15.11 (file tool)
        json.dumps(result)

    def test_find_with_tags_list(self):
        result = self.call({"action": "find", "tags": ["Bass"], "local_only": False})
        self.assertEqual([r["name"] for r in result["result"]["results"]], ["Bass_128_C.wav"])

    def test_similar_details_tags_stats(self):
        sim = self.call({"action": "similar", "id": 10, "local_only": False})
        self.assertTrue(sim["ok"], sim)
        self.assertEqual(sim["result"]["results"][0]["name"], "Kick_131_F.wav")
        det = self.call({"action": "details", "id": 10})
        self.assertEqual(det["result"]["key_name"], "F minor")
        tags = self.call({"action": "tags", "category": "Key"})
        self.assertEqual(tags["result"]["category"], "Key")
        self.assertEqual(self.call({"action": "tags"})["result"], self.catalogue.tag_values(None))
        self.assertEqual(self.call({"action": "stats"})["result"]["catalogue_files"], 3)

    def test_validation_refuses_before_the_catalogue_is_touched(self):
        cases = [({"action": "find", "bogus": 1}, "args.bogus"),
                 ({"action": "find", "limit": 0}, "args.limit"),
                 ({"action": "find", "limit": 999}, "args.limit"),
                 ({"action": "find", "tags": "Kick"}, "args.tags"),
                 ({"action": "find", "bpm": 5}, "args.bpm"),
                 ({"action": "find", "sort_by": "nope"}, "args.sort_by"),
                 ({"action": "similar"}, "args.id"),
                 ({"action": "details", "id": "10"}, "args.id"),
                 ({"action": "stats", "limit": 1}, "args.limit")]
        for query, path in cases:
            result = tools.samples_find(query, catalogue=None, predicates=PRESENT)
            self.assertEqual((result["code"], result["path"]), ("INVALID_ARGUMENT", path), query)

    def test_unknown_action_and_non_object(self):
        self.assertEqual(self.call({"action": "delete"})["code"], "UNKNOWN_ACTION")
        self.assertEqual(self.call({})["code"], "UNKNOWN_ACTION")
        self.assertEqual(self.call([])["code"], "INVALID_ARGUMENT")

    def test_unknown_sample_id_is_a_structured_error(self):
        result = self.call({"action": "details", "id": 99999})
        self.assertEqual((result["ok"], result["code"]), (False, "INVALID_ARGUMENT"))

    def test_no_route_when_catalogue_absent(self):
        result = self.call({"action": "stats"}, predicates=ABSENT)
        self.assertEqual((result["code"], result["unmet"]), ("NO_ROUTE", ["loopcloud_catalogue_present"]))

    def test_sample_operation_argument_names_are_pinned(self):
        specs = {op.command: set(op.args) for op in registry.operations() if op.name.startswith("samples.")}
        self.assertEqual(set(specs), {"find", "similar", "details", "tags", "stats"})
        self.assertIn("query", specs["find"])
        self.assertIn("id", specs["details"])


class TestCataloguePresent(unittest.TestCase):
    def test_predicate_is_boolean(self):
        self.assertIsInstance(registry.DEFAULT_PREDICATES["loopcloud_catalogue_present"](), bool)

    def test_present_follows_the_configured_database(self):
        with cat.private_temp_dir("fl_studio_lc_present_") as base:
            db = base / "local.db"
            with mock.patch.object(cat, "default_config", return_value={"database": db}):
                self.assertFalse(cat.catalogue_present())
                db.write_bytes(b"")
                self.assertTrue(cat.catalogue_present())
            with mock.patch.object(cat, "default_config", side_effect=RuntimeError("none")):
                self.assertFalse(cat.catalogue_present())


if __name__ == "__main__":
    unittest.main()
