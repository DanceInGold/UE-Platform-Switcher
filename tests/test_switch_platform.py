"""Tests for SwitchPlatform. Run with: python -m unittest discover -s tests -v

No Unreal Engine is needed: the tests use a fake engine whose build scripts
only write down the arguments they were called with.
"""

import contextlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import SwitchPlatform as sp  # noqa: E402

ON_WINDOWS = os.name == "nt"
REAL_HOST = sp.detect_host()
# On Linux the macOS code path is used, so the whole flow can be tested anywhere.
HOST = REAL_HOST or "Mac"


def write(path, content=""):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    mode = "wb" if isinstance(content, bytes) else "w"
    with open(path, mode) as handle:
        handle.write(content)
    return path


def make_engine(root, installed=True):
    """A fake engine whose scripts log their arguments to calls.log."""
    write(os.path.join(root, "Engine", "Build", "Build.version"),
          json.dumps({"MajorVersion": 5, "MinorVersion": 4, "PatchVersion": 4}))
    if installed:
        write(os.path.join(root, "Engine", "Build", "InstalledBuild.txt"))
    batch = os.path.join(root, "Engine", "Build", "BatchFiles")
    log = os.path.join(root, "calls.log")
    bat = '@echo off\r\necho %%* >> "%s"\r\nif exist "%s" exit /b 3\r\nexit /b 0\r\n'
    fail = os.path.join(root, "fail")
    write(os.path.join(batch, "Build.bat"), (bat % (log, fail)).encode())
    for name in ("Build.sh", "GenerateProjectFiles.sh"):
        script = write(os.path.join(batch, "Mac", name),
                       '#!/bin/sh\necho "%s $*" >> "%s"\n[ -e "%s" ] && exit 3\nexit 0\n'
                       % (name, log, fail))
        os.chmod(script, 0o755)
    return root


def make_project(root, name="MyGame", cpp=True, uproject=None):
    """A fake project with one C++ plugin and one binary-only plugin."""
    data = {"FileVersion": 3, "EngineAssociation": "5.4"} if uproject is None else uproject
    path = write(os.path.join(root, name + ".uproject"), json.dumps(data, indent="\t") + "\n")
    write(os.path.join(root, "Content", "Map.umap"), "content")
    write(os.path.join(root, "Saved", "Config", "Editor.ini"), "saved")
    write(os.path.join(root, "Intermediate", "Build", "old.obj"))
    write(os.path.join(root, name + ".sln"))
    write(os.path.join(root, ".vs", "cache.db"))
    write(os.path.join(root, name + " (Mac).xcworkspace", "contents.xcworkspacedata"))
    if cpp:
        write(os.path.join(root, "Binaries", "Win64", "UnrealEditor-MyGame.dll"))
        write(os.path.join(root, "Source", name + ".Target.cs"),
              "public class T : TargetRules { Type = TargetType.Game; }")
        write(os.path.join(root, "Source", name + "Editor.Target.cs"),
              "public class T : TargetRules { Type = TargetType.Editor; }")
        write(os.path.join(root, "Source", name, "Hero.cpp"),
              b'#include "Hero.h"\r\n#include "Weapons\\Sword.h"\r\n'
              b'  #  include <Core\\Public\\Math.h>\r\nFString P = TEXT("C:\\Temp");\r\n')
    # C++ plugin: rebuilt, so its build files are deleted.
    write(os.path.join(root, "Plugins", "Tools", "CodePlugin", "CodePlugin.uplugin"), "{}")
    write(os.path.join(root, "Plugins", "Tools", "CodePlugin", "Source", "Code", "Code.h"),
          '#include "A\\B.h"\n')
    write(os.path.join(root, "Plugins", "Tools", "CodePlugin", "Binaries", "Win64", "x.dll"))
    write(os.path.join(root, "Plugins", "Tools", "CodePlugin", "Intermediate", "x.obj"))
    # Binary-only plugin: can not be rebuilt, so it must stay untouched.
    write(os.path.join(root, "Plugins", "BinaryPlugin", "BinaryPlugin.uplugin"), "{}")
    write(os.path.join(root, "Plugins", "BinaryPlugin", "Binaries", "Win64", "keep.dll"))
    write(os.path.join(root, "Plugins", "BinaryPlugin", "Intermediate", "keep.precompiled"))
    return path


def run_main(*argv, **kwargs):
    """Run the tool in-process and return (exit code, printed output)."""
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        code = sp.main(list(argv), host=kwargs.get("host", HOST))
    return code, output.getvalue()


class TempDirTest(unittest.TestCase):
    def setUp(self):
        # A space in the path catches quoting mistakes.
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="ue switcher "))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.project_dir = os.path.join(self.tmp, "My Game")
        self.engine = os.path.join(self.tmp, "Epic Games", "UE_5.4")

    def exists(self, *parts):
        return os.path.exists(os.path.join(self.project_dir, *parts))

    def calls(self):
        log = os.path.join(self.engine, "calls.log")
        if not os.path.exists(log):
            return []
        with open(log) as handle:
            return [line.strip() for line in handle if line.strip()]


class SwitchTests(TempDirTest):
    def test_full_switch(self):
        uproject = make_project(self.project_dir)
        make_engine(self.engine)
        code, output = run_main("--project", uproject, "--engine", self.engine, "-y")
        self.assertEqual(code, 0, output)

        # Old build files are gone, including the C++ plugin's.
        for parts in (("Binaries",), ("Intermediate",), (".vs",), ("MyGame.sln",),
                      ("MyGame (Mac).xcworkspace",),
                      ("Plugins", "Tools", "CodePlugin", "Binaries"),
                      ("Plugins", "Tools", "CodePlugin", "Intermediate")):
            self.assertFalse(self.exists(*parts), parts)
        # Everything else is untouched.
        for parts in (("Content", "Map.umap"), ("Saved", "Config", "Editor.ini"),
                      ("Plugins", "BinaryPlugin", "Binaries", "Win64", "keep.dll"),
                      ("Plugins", "BinaryPlugin", "Intermediate", "keep.precompiled")):
            self.assertTrue(self.exists(*parts), parts)

        # Includes are fixed; line endings and other backslashes are kept.
        with open(os.path.join(self.project_dir, "Source", "MyGame", "Hero.cpp"), "rb") as handle:
            self.assertEqual(
                handle.read(),
                b'#include "Hero.h"\r\n#include "Weapons/Sword.h"\r\n'
                b'  #  include <Core/Public/Math.h>\r\nFString P = TEXT("C:\\Temp");\r\n')

        # Project files were generated first, then the editor was built.
        calls = self.calls()
        self.assertEqual(len(calls), 2, calls)
        self.assertIn("MyGame.uproject", calls[0])
        self.assertIn("-game", calls[0])
        self.assertIn("MyGameEditor %s Development" % sp.HOSTS[HOST]["ubt"], calls[1])
        self.assertIn(os.path.join("My Game", "MyGame.uproject"), calls[1])
        if HOST == "Windows":
            self.assertIn("-projectfiles", calls[0])
            self.assertIn("-rocket", calls[0])

    def test_dry_run_changes_nothing(self):
        uproject = make_project(self.project_dir)
        make_engine(self.engine)
        code, output = run_main("--project", uproject, "--engine", self.engine, "--dry-run")
        self.assertEqual(code, 0, output)
        self.assertIn("Dry run", output)
        self.assertTrue(self.exists("Binaries", "Win64", "UnrealEditor-MyGame.dll"))
        self.assertTrue(self.exists("MyGame.sln"))
        self.assertEqual(self.calls(), [])

    def test_clean_only_needs_no_engine(self):
        uproject = make_project(self.project_dir)
        code, output = run_main("--project", uproject, "--clean-only", "-y")
        self.assertEqual(code, 0, output)
        self.assertFalse(self.exists("Binaries"))
        with open(os.path.join(self.project_dir, "Source", "MyGame", "Hero.cpp"), "rb") as handle:
            self.assertIn(b"Weapons\\Sword.h", handle.read())  # source is not touched

    def test_no_build(self):
        uproject = make_project(self.project_dir)
        make_engine(self.engine)
        code, output = run_main("--project", uproject, "--engine", self.engine, "--no-build", "-y")
        self.assertEqual(code, 0, output)
        self.assertEqual(len(self.calls()), 1)

    def test_blueprint_project_needs_no_engine(self):
        uproject = make_project(self.project_dir, cpp=False)
        code, output = run_main("--project", uproject, "-y")
        self.assertEqual(code, 0, output)
        self.assertFalse(self.exists("Intermediate"))
        self.assertTrue(self.exists("Content", "Map.umap"))

    def test_failed_build_is_reported(self):
        uproject = make_project(self.project_dir)
        make_engine(self.engine)
        write(os.path.join(self.engine, "fail"))
        code, output = run_main("--project", uproject, "--engine", self.engine, "-y")
        self.assertEqual(code, 1)
        self.assertIn("failed", output)

    def test_missing_engine_stops_before_any_change(self):
        uproject = make_project(self.project_dir, uproject={"EngineAssociation": "0.0-missing"})
        code, output = run_main("--project", uproject, "-y")
        self.assertEqual(code, 1)
        self.assertIn("--engine", output)
        self.assertTrue(self.exists("Binaries", "Win64", "UnrealEditor-MyGame.dll"))

    def test_read_only_files_are_deleted(self):
        uproject = make_project(self.project_dir)
        os.chmod(os.path.join(self.project_dir, "Binaries", "Win64", "UnrealEditor-MyGame.dll"),
                 stat.S_IREAD)
        code, output = run_main("--project", uproject, "--clean-only", "-y")
        self.assertEqual(code, 0, output)
        self.assertFalse(self.exists("Binaries"))

    def test_unsupported_host(self):
        uproject = make_project(self.project_dir)
        code, output = run_main("--project", uproject, "-y", host="Linux")
        self.assertEqual(code, 1)
        self.assertIn("Windows and macOS only", output)

    def test_no_project(self):
        os.makedirs(self.project_dir)
        code, output = run_main("--project", self.project_dir, "-y")
        self.assertEqual(code, 1)
        self.assertIn("No .uproject", output)


class TargetPlatformTests(TempDirTest):
    def test_names(self):
        self.assertIsNone(sp.missing_target_platform({}, "Mac"))
        self.assertIsNone(sp.missing_target_platform({"TargetPlatforms": []}, "Mac"))
        self.assertIsNone(sp.missing_target_platform({"TargetPlatforms": ["Mac"]}, "Mac"))
        self.assertEqual(sp.missing_target_platform({"TargetPlatforms": ["Windows"]}, "Mac"), "Mac")
        self.assertEqual(sp.missing_target_platform({"TargetPlatforms": ["Mac"]}, "Windows"),
                         "Windows")
        self.assertEqual(
            sp.missing_target_platform({"TargetPlatforms": ["WindowsNoEditor"]}, "Mac"),
            "MacNoEditor")

    def test_project_file_keeps_its_format(self):
        other = "Mac" if HOST == "Windows" else "Windows"
        text = ('{\r\n\t"FileVersion": 3,\r\n\t"EngineAssociation": "5.4",\r\n'
                '\t"Description": "Gr\u00fc\u00dfe",\r\n'
                '\t"TargetPlatforms": [\r\n\t\t"%s"\r\n\t]\r\n}' % other)
        uproject = write(os.path.join(self.project_dir, "MyGame.uproject"),
                         b"\xef\xbb\xbf" + text.encode("utf-8"))
        code, output = run_main("--project", uproject, "-y")
        self.assertEqual(code, 0, output)
        with open(uproject, "rb") as handle:
            raw = handle.read()
        expected = text.replace('"%s"\r\n' % other,
                                '"%s",\r\n\t\t"%s"\r\n' % (other, sp.HOSTS[HOST]["uproject"]))
        self.assertEqual(raw, b"\xef\xbb\xbf" + expected.encode("utf-8"))

        # A second run has nothing left to do.
        code, output = run_main("--project", uproject, "-y")
        self.assertEqual(code, 0, output)
        self.assertIn("Nothing to do", output)


class EngineLookupTests(TempDirTest):
    def test_folder_and_version(self):
        make_engine(self.engine)
        self.assertEqual(sp.normalize_engine_dir(self.engine), self.engine)
        self.assertEqual(sp.normalize_engine_dir(os.path.join(self.engine, "Engine")), self.engine)
        self.assertEqual(sp.normalize_engine_dir('"%s"' % self.engine), self.engine)
        self.assertIsNone(sp.normalize_engine_dir(self.tmp))
        self.assertIsNone(sp.normalize_engine_dir(""))
        self.assertEqual(sp.engine_version(self.engine), "5.4.4")

    def test_project_inside_engine(self):
        make_engine(self.engine)
        project_dir = os.path.join(self.engine, "Games", "MyGame")
        os.makedirs(project_dir)
        self.assertEqual(sp.find_engine("", project_dir, HOST), self.engine)
        self.assertIsNone(sp.find_engine("", self.project_dir, HOST))

    def test_launcher_install_on_mac(self):
        make_engine(self.engine)
        home = os.path.join(self.tmp, "home")
        write(os.path.join(home, "Library", "Application Support", "Epic", "UnrealEngineLauncher",
                           "LauncherInstalled.dat"),
              json.dumps({"InstallationList": [
                  {"AppName": "UE_5.3", "InstallLocation": os.path.join(self.tmp, "nope")},
                  {"AppName": "UE_5.4", "InstallLocation": self.engine}]}))
        self.assertEqual(sp.find_engine("5.4", self.project_dir, "Mac", home=home), self.engine)
        self.assertIsNone(sp.find_engine("5.3", self.project_dir, "Mac", home=home))

    def test_source_build_on_mac(self):
        make_engine(self.engine, installed=False)
        home = os.path.join(self.tmp, "home")
        guid = "{1A2B3C4D-0000-1111-2222-333344445555}"
        write(os.path.join(home, "Library", "Application Support", "Epic", "UnrealEngine",
                           "Install.ini"),
              "[Other]\n%s=/nope\n[Installations]\n%s=%s\n" % (guid, guid.lower(), self.engine))
        self.assertEqual(sp.find_engine(guid, self.project_dir, "Mac", home=home), self.engine)

    def test_launcher_install_on_windows(self):
        make_engine(self.engine)
        env = {"PROGRAMDATA": os.path.join(self.tmp, "ProgramData"),
               "ProgramFiles": os.path.join(self.tmp, "Program Files")}
        write(os.path.join(env["PROGRAMDATA"], "Epic", "UnrealEngineLauncher",
                           "LauncherInstalled.dat"),
              json.dumps({"InstallationList": [
                  {"AppName": "UE_5.4", "InstallLocation": self.engine}]}))
        self.assertEqual(sp.find_engine("5.4", self.project_dir, "Windows", env=env), self.engine)

    def test_default_folder_on_windows(self):
        env = {"PROGRAMDATA": os.path.join(self.tmp, "ProgramData"),
               "ProgramFiles": os.path.join(self.tmp, "Program Files")}
        engine = make_engine(os.path.join(env["ProgramFiles"], "Epic Games", "UE_0.1-test"))
        self.assertEqual(sp.find_engine("0.1-test", self.project_dir, "Windows", env=env), engine)

    def test_commands(self):
        make_engine(self.engine, installed=False)
        generate, build = sp.engine_commands("Windows", self.engine, "P.uproject", "PEditor")
        self.assertTrue(generate[0].endswith("Build.bat"))
        self.assertEqual(generate[1:], ["-projectfiles", "-project=P.uproject", "-game",
                                        "-engine", "-progress"])
        self.assertEqual(build[1:], ["PEditor", "Win64", "Development", "-project=P.uproject",
                                     "-waitmutex"])
        generate, build = sp.engine_commands("Mac", self.engine, "P.uproject", "PEditor")
        self.assertTrue(generate[0].endswith("GenerateProjectFiles.sh"))
        self.assertEqual(generate[1:], ["-project=P.uproject", "-game"])
        self.assertTrue(build[0].endswith("Build.sh"))
        self.assertEqual(build[1:], ["PEditor", "Mac", "Development", "-project=P.uproject",
                                     "-waitmutex"])

    def test_editor_target(self):
        make_project(self.project_dir)
        self.assertEqual(sp.find_editor_target(self.project_dir, "MyGame"), "MyGameEditor")
        os.remove(os.path.join(self.project_dir, "Source", "MyGameEditor.Target.cs"))
        self.assertIsNone(sp.find_editor_target(self.project_dir, "MyGame"))


class LauncherTests(TempDirTest):
    """Runs the real launcher the way a user would."""

    def launch(self, folder, *args):
        if ON_WINDOWS:
            # Same quoting as typing the command into a Command Prompt window.
            line = subprocess.list2cmdline(
                [os.path.join(folder, "SwitchPlatform.bat")] + list(args))
            command = 'cmd.exe /d /s /c "%s"' % line
        else:
            command = ["sh", os.path.join(folder, "SwitchPlatform.command")] + list(args)
        result = subprocess.run(command, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                universal_newlines=True)
        return result.returncode, result.stdout

    def test_version(self):
        code, output = self.launch(REPO, "--version")
        self.assertEqual(code, 0, output)
        self.assertIn(sp.__version__, output)

    @unittest.skipUnless(REAL_HOST, "needs Windows or macOS")
    def test_tool_next_to_uproject(self):
        make_project(self.project_dir)
        make_engine(self.engine)
        for name in ("SwitchPlatform.py", "SwitchPlatform.bat", "SwitchPlatform.command"):
            shutil.copy(os.path.join(REPO, name), self.project_dir)
        code, output = self.launch(self.project_dir, "--engine", self.engine, "-y")
        self.assertEqual(code, 0, output)
        self.assertIn("Done.", output)
        self.assertFalse(self.exists("Binaries"))
        self.assertEqual(len(self.calls()), 2, output)

        # Errors are passed on as the exit code.
        write(os.path.join(self.engine, "fail"))
        code, output = self.launch(self.project_dir, "--engine", self.engine, "-y")
        self.assertEqual(code, 1, output)


if __name__ == "__main__":
    unittest.main()
