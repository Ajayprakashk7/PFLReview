import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from pflreview.core import compare, load_bundle, ReviewError, parse_profile, stable_bytes

BASE = Path(__file__).resolve().parents[1]
KEY = "rdisp/wp_no_dia"


def fixture(root, default, profiles, params=(KEY,)):
    root.mkdir()
    (root / "DEFAULT.PFL").write_text(default, encoding="utf-8")
    labels = []
    for n, (label, text) in enumerate(profiles.items()):
        file = f"APP_{n}.PFL"
        (root / file).write_text(text, encoding="utf-8")
        labels.append({"id": label, "profile": file})
    path = root / "manifest.json"
    path.write_text(json.dumps({"schema_version": 1, "default": "DEFAULT.PFL",
                               "instances": labels, "parameters": list(params)}))
    return path


class Cases(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)

    def pair(self, d1, d2, i1="", i2="", params=(KEY,)):
        x = fixture(self.base / "before", d1, {"app": i1}, params)
        y = fixture(self.base / "after", d2, {"app": i2}, params)
        return compare(load_bundle(x, "baseline"), load_bundle(y, "candidate"))

    def cli(self, a, b, *opts):
        return subprocess.run([sys.executable, "-B", "-m", "pflreview", "compare",
                               str(a), str(b), *opts], cwd=BASE, capture_output=True, text=True, timeout=5)

    def test_masked_default_edit(self):
        r = self.pair(f"{KEY} = 10\n", f"{KEY}=20\n", f"{KEY}=5\n", f"{KEY}=5\n")
        row = r["rows"][0]
        self.assertEqual(row["classification"], "masked-change")
        self.assertEqual(row["changed_layers"], ["default"])
        self.assertEqual(row["before"]["source"], "instance")
        self.assertEqual(row["after"]["source"], "instance")
        self.assertEqual(row["layers"]["before"]["default"]["line"], 1)

    def test_inherited_default_changes(self):
        self.assertEqual(self.pair(f"{KEY}=10", f"{KEY}=20")["counts"]["literal-changed"], 1)

    def test_override_removal_changes_source_not_literal(self):
        r = self.pair(f"{KEY}=10", f"{KEY}=10", f"{KEY}=10", "")
        self.assertEqual(r["counts"]["source-changed"], 1)
        self.assertEqual(r["rows"][0]["after"]["source"], "default")

    def test_override_removal_changes_literal(self):
        r = self.pair(f"{KEY}=10", f"{KEY}=10", f"{KEY}=5", "")
        self.assertEqual(r["counts"]["literal-changed"], 1)
        self.assertEqual(r["rows"][0]["changed_layers"], ["instance"])

    def test_explicit_add_remove_does_not_infer_kernel(self):
        r = self.pair("", f"{KEY}=10")
        self.assertEqual(r["counts"]["explicit-added"], 1)
        self.assertEqual(r["rows"][0]["before"]["kind"], "not-set")

    def test_explicit_removed(self):
        r = self.pair(f"{KEY}=10", "")
        self.assertEqual(r["counts"]["explicit-removed"], 1)

    def test_absent_both_unknown(self):
        r = self.pair("", "")
        self.assertEqual(r["status"], "incomplete")
        self.assertEqual(r["counts"]["unresolved"], 1)

    def test_formula_unresolved_even_equal(self):
        r = self.pair(f"{KEY}=(4096*0.75)", f"{KEY}=(4096*0.75)")
        self.assertEqual(r["status"], "incomplete")
        self.assertEqual(r["rows"][0]["after"]["kind"], "unresolved")

    def test_variable_unresolved_not_expanded(self):
        r = self.pair(f"{KEY}=$(OTHER)", f"{KEY}=10")
        self.assertEqual(r["counts"]["unresolved"], 1)

    def test_unsupported_value_tokens(self):
        for v in ('"10"', "10 # comment", "one two", "", "10=3"):
            with self.subTest(v=v):
                # Direct parser still preserves raw assignment; effective
                # resolution is intentionally conservative.
                from pflreview.core import select
                p = parse_profile(f"{KEY}={v}", "F.PFL")
                empty = parse_profile("", "D.PFL")
                self.assertEqual(select(empty, p, KEY, False)[0]["kind"], "unresolved")

    def test_duplicate_key_and_case_alias_rejected(self):
        for body in (f"{KEY}=1\n{KEY}=2", f"{KEY}=1\n{KEY.upper()}=2"):
            with self.subTest(body=body), self.assertRaisesRegex(ReviewError, "duplicate"):
                parse_profile(body, "synthetic.PFL")

    def test_cross_layer_case_variant_unresolved(self):
        r = self.pair(f"{KEY}=10", f"{KEY}=10", f"{KEY.upper()}=10", "")
        self.assertEqual(r["status"], "incomplete")
        self.assertEqual(r["rows"][0]["before"]["reason"], "case-variant")

    def test_unsupported_include_or_continuation_or_malformed_line(self):
        for line in ("#include another.pfl", "@include f", "include = a", "rdisp/a = value\\", "bad syntax"):
            with self.subTest(line=line), self.assertRaises(ReviewError):
                parse_profile(line, "synthetic.PFL")

    def test_unselected_dynamic_startup_assignment_not_executed(self):
        r = self.pair(f"{KEY}=10\nStart_Program_00 = local $(COMMAND)",
                      f"{KEY}=10\nStart_Program_00 = local $(COMMAND)")
        self.assertEqual(r["status"], "unchanged")

    def test_comment_whitespace_line_moves_not_value_changes(self):
        r = self.pair(f"# before\n{KEY} = 10\n", f"# after\n\n{KEY}=10\n")
        self.assertEqual(r["status"], "unchanged")
        self.assertEqual(r["rows"][0]["before"]["line"], 2)
        self.assertEqual(r["rows"][0]["after"]["line"], 3)

    def test_scope_mismatch_rejected(self):
        a = fixture(self.base / "before", f"{KEY}=10", {"app-a": ""})
        b = fixture(self.base / "after", f"{KEY}=10", {"app-b": ""})
        with self.assertRaisesRegex(ReviewError, "instance-scope-mismatch"):
            compare(load_bundle(a, "baseline"), load_bundle(b, "candidate"))

    def test_parameter_scope_mismatch_rejected(self):
        a = fixture(self.base / "before", f"{KEY}=10", {"app": ""})
        b = fixture(self.base / "after", "other=10", {"app": ""}, ["other"])
        with self.assertRaisesRegex(ReviewError, "parameter-scope-mismatch"):
            compare(load_bundle(a, "baseline"), load_bundle(b, "candidate"))

    def test_case_colliding_manifest_and_traversal(self):
        a = fixture(self.base / "before", f"{KEY}=10", {"app": ""})
        obj = json.loads(a.read_text())
        obj["default"] = "../secret"
        a.write_text(json.dumps(obj))
        with self.assertRaisesRegex(ReviewError, "invalid-profile-filename"):
            load_bundle(a, "baseline")

    def test_duplicate_manifest_keys_rejected(self):
        a = self.base / "manifest.json"
        a.write_text('{"schema_version":1,"schema_version":1}')
        with self.assertRaisesRegex(ReviewError, "duplicate-manifest-key"):
            load_bundle(a, "baseline")

    def test_shared_profile_explicit_pairing(self):
        a = fixture(self.base / "before", f"{KEY}=10", {"app-a": ""})
        obj = json.loads(a.read_text())
        obj["instances"].append({"id":"app-b","profile":"APP_0.PFL"})
        a.write_text(json.dumps(obj))
        bundle = load_bundle(a, "baseline")
        self.assertEqual(len(bundle.instances), 2)
        self.assertEqual(compare(bundle,bundle)["counts"]["unchanged"], 2)

    def test_utf16_bom_supported_and_bad_encoding_rejected(self):
        a = fixture(self.base / "before", "", {"app": ""})
        target = a.parent / "DEFAULT.PFL"
        target.write_bytes(f"{KEY}=10".encode("utf-16"))
        b = load_bundle(a, "baseline")
        self.assertEqual(compare(b,b)["status"], "unchanged")
        target.write_bytes(b"\xff\xff")
        with self.assertRaisesRegex(ReviewError, "unsupported-encoding"):
            load_bundle(a, "baseline")

    def test_symlink_fifo_and_size_are_rejected(self):
        p = self.base / "bad"
        if hasattr(os, "mkfifo"):
            os.mkfifo(p)
            with self.assertRaisesRegex(ReviewError, "not-regular-file"):
                stable_bytes(p, 1024)
            p.unlink()
        target = self.base / "target";target.write_bytes(b"data")
        with self.assertRaisesRegex(ReviewError, "input-size-limit"):
            stable_bytes(target, 2)
        try:
            p.symlink_to(target)
        except OSError:
            self.skipTest("cannot create symlink")
        with self.assertRaisesRegex(ReviewError, "not-regular-file"):
            stable_bytes(p, 1024)

    def test_cli_redaction_private_and_error_diagnostics(self):
        a = fixture(self.base / "before", "PRIVATE_PARAM=PRIVATE_OLD", {"PRIVATE_INSTANCE":""}, ["PRIVATE_PARAM"])
        b = fixture(self.base / "after", "PRIVATE_PARAM=PRIVATE_NEW", {"PRIVATE_INSTANCE":""}, ["PRIVATE_PARAM"])
        r = self.cli(a,b,"--json")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertNotIn("PRIVATE_", r.stdout + r.stderr)
        self.assertEqual(json.loads(r.stdout)["counts"]["literal-changed"],1)
        private = self.cli(a,b,"--json","--private")
        self.assertIn("PRIVATE_OLD",private.stdout)
        (b.parent/"DEFAULT.PFL").write_text("PRIVATE_SECRET_BAD_LINE")
        error = self.cli(a,b,"--json","--private")
        self.assertEqual(error.returncode,2)
        self.assertNotIn("PRIVATE_", error.stdout + error.stderr)
        self.assertEqual(json.loads(error.stderr)["error"]["line"],1)

    def test_example_actual_multinstance(self):
        a=BASE/"examples/before/manifest.json";b=BASE/"examples/after/manifest.json"
        r=self.cli(a,b,"--json")
        self.assertEqual(r.returncode,1,r.stderr)
        obj=json.loads(r.stdout)
        self.assertEqual(obj["counts"]["masked-change"],2)
        self.assertEqual(obj["counts"]["source-changed"],1)
        self.assertEqual(obj["counts"]["literal-changed"],3)
        self.assertEqual(obj["counts"]["unchanged"],2)
        self.assertNotIn("rdisp/", r.stdout)

    def test_unchanged_cli_exit(self):
        a=fixture(self.base/"a",f"{KEY}=10",{"app":""})
        r=self.cli(a,a,"--json")
        self.assertEqual(r.returncode,0,r.stderr)

    def test_unsupported_cli_argument_never_echoed(self):
        r=subprocess.run([sys.executable,"-B","-m","pflreview","PRIVATE_UNKNOWN_COMMAND"],
                         cwd=BASE,capture_output=True,text=True)
        self.assertEqual(r.returncode,2)
        self.assertNotIn("PRIVATE_UNKNOWN_COMMAND",r.stderr)

    def test_mixed_unresolved_and_changed_cli_never_success(self):
        params=(KEY,"em/initial_size_MB")
        a=fixture(self.base/"before",f"{KEY}=10\nem/initial_size_MB=$(PHYS_MEMSIZE)",{"app":""},params)
        b=fixture(self.base/"after",f"{KEY}=20\nem/initial_size_MB=$(PHYS_MEMSIZE)",{"app":""},params)
        p=self.cli(a,b,"--json")
        self.assertEqual(p.returncode,2,p.stderr)
        obj=json.loads(p.stdout)
        self.assertEqual(obj["counts"]["unresolved"],1)
        self.assertEqual(obj["counts"]["literal-changed"],1)
        self.assertEqual(obj["status"],"incomplete")

    def test_output_bound_applied_before_row_accumulation(self):
        a=fixture(self.base/"a",f"{KEY}=10",{"app":""})
        b=load_bundle(a,"baseline")
        with patch("pflreview.core.MAX_OUTPUT", 128), self.assertRaisesRegex(ReviewError,"output-size-limit"):
            compare(b,b,True)

    def test_inputs_remain_byte_identical(self):
        import hashlib
        a=fixture(self.base/"before",f"{KEY}=10",{"app":""})
        b=fixture(self.base/"after",f"{KEY}=20",{"app":""})
        files=list(a.parent.iterdir())+list(b.parent.iterdir())
        before={p:hashlib.sha256(p.read_bytes()).digest() for p in files}
        self.assertEqual(self.cli(a,b,"--json").returncode,1)
        self.assertEqual(before,{p:hashlib.sha256(p.read_bytes()).digest() for p in files})

    def test_bundle_wide_recheck_catches_earlier_file_changed(self):
        import pflreview.core as core
        a=fixture(self.base/"a",f"{KEY}=10",{"app":""})
        original=core.stable_bytes
        changed=False
        def interleaved(path, limit):
            nonlocal changed
            data=original(path,limit)
            if path.name=="APP_0.PFL" and not changed:
                (a.parent/"DEFAULT.PFL").write_text(f"{KEY}=20")
                changed=True
            return data
        with patch("pflreview.core.stable_bytes",side_effect=interleaved),self.assertRaisesRegex(ReviewError,"bundle-changed"):
            load_bundle(a,"baseline")

    def test_manifest_recheck_catches_modified_scope(self):
        import pflreview.core as core
        a=fixture(self.base/"a",f"{KEY}=10",{"app":""})
        initial=load_bundle(a,"baseline")
        a.write_text(a.read_text()+"\n")
        with self.assertRaisesRegex(ReviewError,"bundle-changed"):
            core.verify_bundle(initial)

    def test_all_documented_execution_directives_excluded(self):
        for key in ("Stop_Program_00", "STOP_PROGRAM_99", "Restart_Program_01",
                    "Execute_00", "Start_Program_00", "SETENV_00", "_LOCAL"):
            with self.subTest(key=key):
                from pflreview.core import valid_parameter
                self.assertFalse(valid_parameter(key))

    def test_hardlinked_inputs_and_role_alias_rejected(self):
        a = fixture(self.base / "a", f"{KEY}=10", {"app": ""})
        p = a.parent / "APP_0.PFL"
        p.unlink()
        try:
            os.link(a.parent / "DEFAULT.PFL", p)
        except (OSError, NotImplementedError):
            self.skipTest("hardlinks unavailable")
        with self.assertRaisesRegex(ReviewError, "hardlinked-file"):
            load_bundle(a, "baseline")
        p.unlink()
        p.write_text("")
        b = load_bundle(a, "baseline")
        link = a.parent / "alias"
        os.link(a.parent / "DEFAULT.PFL", link)
        from pflreview.core import verify_bundle
        with self.assertRaisesRegex(ReviewError, "hardlinked-file"):
            verify_bundle(b)

    def test_private_option_must_be_explicit(self):
        a = fixture(self.base / "a", "PRIVATE_KEY=PRIVATE_VALUE", {"PRIVATE_ID": ""}, ["PRIVATE_KEY"])
        for opt in ("--pri", "--privat", "--j"):
            result = self.cli(a, a, opt)
            self.assertEqual(result.returncode, 2)
            self.assertNotIn("PRIVATE_", result.stderr + result.stdout)
        result = self.cli(a, a, "--private")
        self.assertEqual(result.returncode, 0)
        self.assertIn("PRIVATE_VALUE", result.stdout)

    def test_reserved_windows_device_filename_rejected_cross_platform(self):
        from pflreview.core import valid_filename
        for name in ("NUL", "con.txt", "COM1.PFL", "lpt9.cfg", "AUX.PFL", "PRN"):
            self.assertFalse(valid_filename(name))
        self.assertTrue(valid_filename("COM10.PFL"))

    def test_regular_file_stable_native_read(self):
        p = self.base / "ordinary.PFL"
        p.write_bytes(b"a=100\r\n")
        self.assertEqual(stable_bytes(p, 7), b"a=100\r\n")
        with self.assertRaisesRegex(ReviewError, "input-size-limit"):
            stable_bytes(p, 6)

    @unittest.skipUnless(os.name == "nt", "Requires Windows native file APIs")
    def test_windows_native_handle_read_without_python_stat(self):
        p = self.base / "ordinary.PFL"
        p.write_bytes(b"a=100\r\n")
        with patch("os.fstat", side_effect=AssertionError("mixed metadata prohibited")), \
             patch.object(Path, "lstat", side_effect=AssertionError("mixed metadata prohibited")):
            self.assertEqual(stable_bytes(p, 7), b"a=100\r\n")
        with self.assertRaises(ReviewError):
            stable_bytes(Path(str(p) + ":synthetic"), 1024)
        with self.assertRaises(ReviewError):
            stable_bytes(p.parent, 1024)
