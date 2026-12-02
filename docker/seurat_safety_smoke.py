#!/usr/bin/env python3
"""Offline fault injection for packaging-only cleanup and recovery contracts."""
import argparse
import importlib.util
from importlib.machinery import SourceFileLoader
import io
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from seurat_paths import PinnedDirectory


def load(name, filename):
    spec = importlib.util.spec_from_loader(name, SourceFileLoader(name, str(filename)))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


g = load("gadget", ROOT / "seurat-gadget.py" if (ROOT / "seurat-gadget.py").exists() else Path("/usr/local/bin/seurat-gadget"))
r = load("resource", ROOT / "seurat-resource.py")
fixtures = load("resource_fixtures", ROOT / "seurat_resource_smoke.py")


class ClosedOutput(io.StringIO):
    def write(self, value):
        raise BrokenPipeError("injected closed output")


class Child:
    pid = 424242
    def __init__(self, status=0):
        self.values = iter((None, None, status))
        self.status = status
    def poll(self):
        return next(self.values, self.status)
    def wait(self, **kwargs):
        return self.status


class Safety(unittest.TestCase):
    def test_group_still_present_fails(self):
        ticks = iter(range(100))
        with patch.object(g, "group_exists", return_value=True), patch.object(g.os, "killpg"), patch.object(g.time, "sleep"), patch.object(g.time, "monotonic", side_effect=lambda: next(ticks)):
            with self.assertRaisesRegex(RuntimeError, "did not stop"):
                g.stop_child(Child())

    def test_child_wait_timeout_fails(self):
        child = Child()
        with patch.object(g, "group_exists", return_value=False), patch.object(child, "wait", side_effect=subprocess.TimeoutExpired("fixture",3)):
            with self.assertRaises(subprocess.TimeoutExpired):
                g.stop_child(child)

    def test_real_broken_pipe_preserves_exit_status(self):
        program = (
            "import sys,time; from importlib.machinery import SourceFileLoader; "
            "from importlib.util import spec_from_loader,module_from_spec; "
            "sys.path.insert(0,sys.argv[1]); "
            "loader=SourceFileLoader('output_probe',sys.argv[2]); "
            "g=module_from_spec(spec_from_loader('output_probe',loader)); loader.exec_module(g); "
            "time.sleep(.1); g.emit('closed pipe'); sys.exit(int(sys.argv[3]))"
        )
        for status in (7, 143):
            child = subprocess.Popen([sys.executable, "-c", program, str(ROOT), str(g.__file__), str(status)],
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            child.stdout.close()
            self.assertEqual(child.wait(timeout=10), status, child.stderr.read().decode())
            child.stderr.close()

    def test_directory_substitution(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            parent = root / "session"
            parent.mkdir()
            (parent / "cache").mkdir()
            guard = PinnedDirectory(parent)
            owned = guard.child_identity("cache")
            parent.rename(root / "saved")
            foreign = root / "foreign"
            (foreign / "cache").mkdir(parents=True)
            sentinel = foreign / "cache/keep"
            sentinel.write_text("foreign")
            parent.symlink_to(foreign,target_is_directory=True)
            try:
                with self.assertRaisesRegex(OSError,"parent changed"):
                    guard.remove("cache",owned,tree=True)
                self.assertEqual(sentinel.read_text(),"foreign")
                self.assertTrue((root / "saved/cache").is_dir())
            finally:
                guard.close()

    def test_leaf_replacement_and_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "cache").mkdir()
            guard = PinnedDirectory(root)
            owned = guard.child_identity("cache")
            (root / "cache").rename(root / "saved")
            (root / "cache").symlink_to(root / "saved",target_is_directory=True)
            try:
                with self.assertRaisesRegex(OSError,"child changed"):
                    guard.remove("cache",owned,tree=True)
                (root / "cache").unlink()
                (root / "saved").rename(root / "cache")
                guard.remove("cache",owned,tree=True)
                guard.remove("cache",owned,tree=True)
            finally:
                guard.close()

    def test_swap_after_check_uses_directory_fd(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            session = root / "session"
            (session / "cache").mkdir(parents=True)
            guard = PinnedDirectory(session)
            owned = guard.child_identity("cache")
            original = g.shutil.rmtree
            def swapped(name, **kwargs):
                session.rename(root / "saved")
                (root / "foreign/cache").mkdir(parents=True)
                (root / "foreign/cache/keep").write_text("foreign")
                session.symlink_to(root / "foreign",target_is_directory=True)
                return original(name, **kwargs)
            try:
                with patch("seurat_paths.shutil.rmtree", side_effect=swapped):
                    guard.remove("cache",owned,tree=True)
                self.assertEqual((root / "foreign/cache/keep").read_text(),"foreign")
                self.assertFalse((root / "saved/cache").exists())
            finally:
                guard.close()

    def run_main(self, *, status=0, sink=None, stop_error=False, unlink_error=False, signum=None):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            script = root / "test.R"
            script.write_text("# synthetic trusted script\n")
            args = argparse.Namespace(script=script,bind="127.0.0.1",port=0,host_port=8787,url_host="127.0.0.1",label="test",timeout=1)
            captured = {}
            def launch(*a, **kw):
                captured["runtime"] = Path(kw["env"]["HOME"]).parent
                return Child(status)
            original_remove = PinnedDirectory.remove
            def remove(obj, name, *a, **kw):
                if unlink_error and name == "tmp":
                    raise PermissionError("injected endpoint removal failure")
                return original_remove(obj,name,*a,**kw)
            original_handle = g.StopRequest.__init__
            def init(stop):
                original_handle(stop)
                stop.signum = signum
            old = {s:signal.getsignal(s) for s in (signal.SIGINT,signal.SIGTERM)}
            try:
                with patch.object(g,"parse_args",return_value=args), patch.object(g,"SERVER",script), patch.object(g.socket,"socket"), patch.object(g.shutil,"which",return_value="Rscript"), patch.object(g.tempfile,"tempdir",str(root)), patch.object(g.subprocess,"Popen",side_effect=launch), patch.object(g,"service_ready",return_value=True), patch.object(g.time,"sleep"), patch.object(g,"stop_child",side_effect=RuntimeError("injected stop failure") if stop_error else None), patch.object(g.StopRequest,"__init__",init), patch.object(PinnedDirectory,"remove",remove), patch.object(g.sys,"stdout",sink or io.StringIO()), patch.object(g.sys,"stderr",sink or io.StringIO()):
                    code = g.main()
                runtime = captured.get("runtime") or next(root.glob("seurat-gadget-*"))
                names = {p.name for p in runtime.iterdir()}
                if stop_error:
                    self.assertIn("tmp", names)
                elif unlink_error:
                    self.assertEqual(names,{"server.log","tmp"})
                else:
                    self.assertEqual(names,{"server.log"})
                return code
            finally:
                for s, handler in old.items(): signal.signal(s,handler)

    def test_success(self): self.assertEqual(self.run_main(),0)
    def test_child_failure(self): self.assertEqual(self.run_main(status=7),7)
    def test_closed_output(self): self.assertNotEqual(self.run_main(sink=ClosedOutput()),0)
    def test_closed_output_stop_failure(self): self.assertNotEqual(self.run_main(sink=ClosedOutput(),stop_error=True),0)
    def test_stop_failure(self): self.assertEqual(self.run_main(stop_error=True),1)
    def test_removal_failure(self): self.assertEqual(self.run_main(unlink_error=True),1)
    def test_early_signal(self): self.assertEqual(self.run_main(signum=signal.SIGTERM),143)
    def test_early_signal_cleanup_failure(self): self.assertEqual(self.run_main(signum=signal.SIGTERM,unlink_error=True),1)

    def test_resource_parent_substitution(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            archive, member, catalog, _ = fixtures.fixture(base)
            root = base / "resource"
            foreign = base / "foreign"
            foreign.mkdir()
            def failed(*args, **kwargs):
                stage = next((root / "snapshots").glob(".staging-*"))
                (root / "snapshots").rename(root / "saved")
                (foreign / stage.name).mkdir()
                (foreign / stage.name / "keep").write_text("foreign")
                (root / "snapshots").symlink_to(foreign,target_is_directory=True)
                raise r.ResourceError("injected interruption")
            with self.assertRaisesRegex(r.ResourceError,"cleanup failed"):
                r.install(root,[member],catalog,downloader=failed)
            self.assertEqual([p.read_text() for p in foreign.glob("*/keep")],["foreign"])
            self.assertTrue(list((root / "saved").glob(".staging-*")))


if __name__ == "__main__":
    unittest.main(verbosity=2)
