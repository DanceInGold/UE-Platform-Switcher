#!/usr/bin/env python3
"""UE Platform Switcher

Switches an Unreal Engine project between Windows and macOS.

Put this file next to your .uproject and run it on the machine you are
switching to. It deletes the build files of the other platform, fixes
#include paths, generates IDE project files and builds the editor.

Run with --help for options. Needs Python 3 only, no extra packages.
"""

import argparse
import codecs
import json
import os
import re
import shutil
import stat
import subprocess
import sys

__version__ = "1.0.0"

# What each host platform is called in the different places we need it.
HOSTS = {
    "Windows": {"label": "Windows", "ubt": "Win64", "uproject": "Windows", "ide": "Visual Studio"},
    "Mac": {"label": "macOS", "ubt": "Mac", "uproject": "Mac", "ide": "Xcode"},
}

SOURCE_EXTENSIONS = (".h", ".hpp", ".hh", ".inl", ".c", ".cc", ".cpp", ".m", ".mm")

# An #include whose path contains a backslash. Works on Windows only.
BACKSLASH_INCLUDE = re.compile(
    rb'^([ \t]*#[ \t]*include[ \t]*["<])([^">\r\n]*\\[^">\r\n]*)([">])', re.MULTILINE
)


class SwitchError(Exception):
    """A problem the user can fix. Shown without a traceback."""


# --------------------------------------------------------------------------
# Project
# --------------------------------------------------------------------------

def detect_host():
    if sys.platform.startswith("win"):
        return "Windows"
    if sys.platform == "darwin":
        return "Mac"
    return None


def find_uproject(folder):
    """Return the single .uproject in `folder`."""
    found = sorted(f for f in os.listdir(folder) if f.lower().endswith(".uproject"))
    if not found:
        raise SwitchError(
            "No .uproject file found in %s\n"
            "Put the tool next to your .uproject, or use --project." % folder
        )
    if len(found) > 1:
        raise SwitchError(
            "More than one .uproject found (%s). Use --project to pick one." % ", ".join(found)
        )
    return os.path.join(folder, found[0])


def read_text(path):
    """Read a text file that may be UTF-8 or UTF-16 (both are used by Unreal)."""
    with open(path, "rb") as handle:
        raw = handle.read()
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return raw.decode("utf-16", errors="replace")
    return raw.decode("utf-8-sig", errors="replace")


def load_uproject(path):
    try:
        data = json.loads(read_text(path))
    except ValueError as error:
        raise SwitchError("Could not read %s: %s" % (os.path.basename(path), error))
    if not isinstance(data, dict):
        raise SwitchError("%s is not a valid project file." % os.path.basename(path))
    return data


def save_uproject(path, data):
    """Write the project file back, keeping its indentation, line endings and BOM."""
    with open(path, "rb") as handle:
        raw = handle.read()
    bom = codecs.BOM_UTF8 if raw.startswith(codecs.BOM_UTF8) else b""
    old = raw[len(bom):].decode("utf-8", errors="replace")
    indent = re.search(r'\n([ \t]+)"', old)
    text = json.dumps(data, indent=indent.group(1) if indent else "\t", ensure_ascii=False)
    if old.endswith("\n"):
        text += "\n"
    if "\r\n" in old:
        text = text.replace("\n", "\r\n")
    with open(path, "wb") as handle:
        handle.write(bom + text.encode("utf-8"))


def missing_target_platform(data, host):
    """Name to add to "TargetPlatforms", or None if the project already allows this host.

    An empty or missing list means "all platforms", so there is nothing to do.
    """
    platforms = data.get("TargetPlatforms")
    if not isinstance(platforms, list) or not platforms:
        return None
    name = HOSTS[host]["uproject"]
    # Unreal Engine 4 used names like "WindowsNoEditor" and "MacNoEditor".
    if any(str(p).endswith("NoEditor") for p in platforms):
        name += "NoEditor"
    return None if name in platforms else name


def find_code_roots(project_dir):
    """The project and every plugin that has C++ source, project first.

    Plugins without a Source folder are binary-only: their Binaries can not
    be rebuilt, so they are never returned (and never cleaned).
    """
    roots = []
    if os.path.isdir(os.path.join(project_dir, "Source")):
        roots.append(project_dir)
    plugins_dir = os.path.join(project_dir, "Plugins")
    for folder, subfolders, files in os.walk(plugins_dir):
        if any(f.lower().endswith(".uplugin") for f in files):
            if os.path.isdir(os.path.join(folder, "Source")):
                roots.append(folder)
            subfolders[:] = []  # plugins do not contain other plugins
        else:
            subfolders[:] = sorted(d for d in subfolders if not d.startswith("."))
    return roots


def find_clean_targets(project_dir, project_name, code_roots):
    """Existing folders and files that belong to the previous platform."""
    targets = [os.path.join(project_dir, "Intermediate")]
    for root in code_roots:
        targets.append(os.path.join(root, "Binaries"))
        targets.append(os.path.join(root, "Intermediate"))
    targets.append(os.path.join(project_dir, ".vs"))
    targets.append(os.path.join(project_dir, project_name + ".sln"))
    for entry in sorted(os.listdir(project_dir)):
        if entry.startswith(project_name) and entry.endswith((".xcworkspace", ".xcodeproj")):
            targets.append(os.path.join(project_dir, entry))

    result = []
    for path in targets:
        if os.path.lexists(path) and path not in result:
            result.append(path)
    return result


def is_link(path):
    """True for symbolic links and Windows junctions."""
    if os.path.islink(path):
        return True
    try:
        tag = getattr(os.lstat(path), "st_reparse_tag", 0)
    except OSError:
        return False
    return tag != 0 and tag == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)


def delete(path):
    """Delete a file or folder. Links are skipped so nothing outside the project is touched."""
    if is_link(path):
        print("  skipped (link): %s" % path)
        return
    if not os.path.isdir(path):
        os.remove(path)
        return

    def retry_writable(function, failed_path, _error):
        # Read-only files (common with Perforce) need the flag cleared first.
        os.chmod(failed_path, stat.S_IWRITE)
        function(failed_path)

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=retry_writable)
    else:
        shutil.rmtree(path, onerror=retry_writable)


# --------------------------------------------------------------------------
# C++ source
# --------------------------------------------------------------------------

def find_backslash_includes(code_roots):
    """Return [(file, count)] for source files with backslashes in #include paths."""
    result = []
    for root in code_roots:
        for folder, _subfolders, files in os.walk(os.path.join(root, "Source")):
            for name in sorted(files):
                if not name.lower().endswith(SOURCE_EXTENSIONS):
                    continue
                path = os.path.join(folder, name)
                try:
                    with open(path, "rb") as handle:
                        count = len(BACKSLASH_INCLUDE.findall(handle.read()))
                except OSError:
                    continue
                if count:
                    result.append((path, count))
    return result


def fix_backslash_includes(path):
    """Replace backslashes with forward slashes in the #include paths of one file."""
    with open(path, "rb") as handle:
        content = handle.read()
    fixed = BACKSLASH_INCLUDE.sub(
        lambda m: m.group(1) + m.group(2).replace(b"\\", b"/") + m.group(3), content
    )
    if fixed != content:
        if not os.access(path, os.W_OK):
            os.chmod(path, os.stat(path).st_mode | stat.S_IWRITE)
        with open(path, "wb") as handle:
            handle.write(fixed)


def find_editor_target(project_dir, project_name):
    """Name of the editor build target (usually "<Project>Editor"), or None."""
    source_dir = os.path.join(project_dir, "Source")
    if not os.path.isdir(source_dir):
        return None
    editor_targets = []
    for name in sorted(os.listdir(source_dir)):
        if name.endswith(".Target.cs"):
            if re.search(r"TargetType\s*\.\s*Editor\b", read_text(os.path.join(source_dir, name))):
                editor_targets.append(name[: -len(".Target.cs")])
    if project_name + "Editor" in editor_targets:
        return project_name + "Editor"
    return editor_targets[0] if editor_targets else None


# --------------------------------------------------------------------------
# Engine
# --------------------------------------------------------------------------

def normalize_engine_dir(path):
    """Return the engine root for `path`, or None if it is not an Unreal Engine folder."""
    if not path:
        return None
    path = os.path.abspath(os.path.expanduser(path.strip().strip('"').strip("'")))
    if os.path.basename(path) == "Engine":  # accept ".../UE_5.4/Engine" as well as ".../UE_5.4"
        path = os.path.dirname(path)
    if os.path.isfile(os.path.join(path, "Engine", "Build", "Build.version")):
        return path
    return None


def engine_version(engine_dir):
    try:
        info = json.loads(read_text(os.path.join(engine_dir, "Engine", "Build", "Build.version")))
        return "%s.%s.%s" % (info["MajorVersion"], info["MinorVersion"], info["PatchVersion"])
    except (OSError, ValueError, KeyError, TypeError):
        return "unknown version"


def _same_id(a, b):
    return a.strip().strip("{}").upper() == b.strip().strip("{}").upper()


def _engine_from_launcher(dat_file, association):
    """Engines installed with the Epic Games Launcher."""
    try:
        installed = json.loads(read_text(dat_file)).get("InstallationList", [])
    except (OSError, ValueError, AttributeError):
        return
    for item in installed:
        if isinstance(item, dict) and item.get("AppName") == "UE_" + association:
            yield item.get("InstallLocation")


def _engine_from_ini(ini_file, association):
    """Source builds registered on macOS (Install.ini)."""
    try:
        lines = read_text(ini_file).splitlines()
    except OSError:
        return
    section = ""
    for line in lines:
        line = line.strip()
        if line.startswith("["):
            section = line.strip("[]")
        elif section == "Installations" and "=" in line:
            key, value = line.split("=", 1)
            if _same_id(key, association):
                yield value


def _engine_from_registry(association):
    """Launcher installs and registered source builds on Windows."""
    try:
        import winreg
    except ImportError:
        return
    lookups = (
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Epic Games\Unreal Engine\Builds", association),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\EpicGames\Unreal Engine\%s" % association,
         "InstalledDirectory"),
    )
    for hive, key, value in lookups:
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hive, key, 0, winreg.KEY_READ | view) as handle:
                    yield str(winreg.QueryValueEx(handle, value)[0])
            except OSError:
                continue


def find_engine(association, project_dir, host, env=None, home=None):
    """Find the engine a project is associated with on this machine, or None."""
    env = os.environ if env is None else env
    home = os.path.expanduser("~") if home is None else home
    association = (association or "").strip()

    if not association:
        # No association: the project lives inside the engine's folder.
        folder = project_dir
        while True:
            engine = normalize_engine_dir(folder)
            parent = os.path.dirname(folder)
            if engine or parent == folder:
                return engine
            folder = parent

    candidates = []
    if host == "Windows":
        program_data = env.get("PROGRAMDATA", r"C:\ProgramData")
        program_files = env.get("ProgramFiles", r"C:\Program Files")
        candidates.extend(_engine_from_launcher(
            os.path.join(program_data, "Epic", "UnrealEngineLauncher", "LauncherInstalled.dat"),
            association))
        candidates.extend(_engine_from_registry(association))
        candidates.append(os.path.join(program_files, "Epic Games", "UE_" + association))
    else:
        support = os.path.join(home, "Library", "Application Support", "Epic")
        candidates.extend(_engine_from_launcher(
            os.path.join(support, "UnrealEngineLauncher", "LauncherInstalled.dat"), association))
        candidates.extend(_engine_from_ini(
            os.path.join(support, "UnrealEngine", "Install.ini"), association))
        candidates.append(os.path.join("/Users/Shared/Epic Games", "UE_" + association))

    for candidate in candidates:
        engine = normalize_engine_dir(candidate)
        if engine:
            return engine
    return None


def engine_commands(host, engine_dir, uproject, target):
    """Return (generate project files, build editor) command lines for this host."""
    batch_files = os.path.join(engine_dir, "Engine", "Build", "BatchFiles")
    project = "-project=" + uproject
    platform = HOSTS[host]["ubt"]
    if host == "Windows":
        build = os.path.join(batch_files, "Build.bat")
        # Launcher (installed) engines and source builds need different flags.
        installed = os.path.isfile(os.path.join(engine_dir, "Engine", "Build", "InstalledBuild.txt"))
        generate = [build, "-projectfiles", project, "-game",
                    "-rocket" if installed else "-engine", "-progress"]
    else:
        build = os.path.join(batch_files, "Mac", "Build.sh")
        generate = [os.path.join(batch_files, "Mac", "GenerateProjectFiles.sh"), project, "-game"]
    compile_editor = [build, target, platform, "Development", project, "-waitmutex"]
    return generate, compile_editor


def run(command, host):
    """Run an engine script and return its exit code."""
    sys.stdout.flush()
    if not os.path.isfile(command[0]):
        raise SwitchError("Engine script not found: %s" % command[0])
    if host == "Windows":
        # .bat files run through cmd.exe. The extra pair of quotes with /s keeps
        # paths with spaces intact.
        return subprocess.call('cmd.exe /d /s /c "%s"' % subprocess.list2cmdline(command))
    if not os.access(command[0], os.X_OK):
        command = ["/bin/bash"] + command
    return subprocess.call(command)


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def ask(question):
    try:
        return input(question).strip()
    except EOFError:
        return ""


def parse_args(argv):
    parser = argparse.ArgumentParser(
        prog="SwitchPlatform",
        description="Switch an Unreal Engine project to the platform you run this on "
                    "(Windows or macOS).",
    )
    parser.add_argument("--project", metavar="FILE",
                        help="path to the .uproject (default: the one next to this tool)")
    parser.add_argument("--engine", metavar="DIR",
                        help="Unreal Engine folder (default: found automatically)")
    parser.add_argument("--clean-only", action="store_true",
                        help="only delete build files, change nothing else")
    parser.add_argument("--no-build", action="store_true",
                        help="do everything except compiling the editor")
    parser.add_argument("--dry-run", action="store_true",
                        help="show what would be done without changing anything")
    parser.add_argument("-y", "--yes", action="store_true",
                        help="do not ask for confirmation")
    parser.add_argument("--version", action="version", version="%(prog)s " + __version__)
    return parser.parse_args(argv)


def switch(args, host):
    if host not in HOSTS:
        raise SwitchError("This tool runs on Windows and macOS only.")
    names = HOSTS[host]

    if args.project:
        uproject = os.path.abspath(args.project)
        if os.path.isdir(uproject):
            uproject = find_uproject(uproject)
        elif not os.path.isfile(uproject):
            raise SwitchError("Project not found: %s" % uproject)
    else:
        uproject = find_uproject(os.path.dirname(os.path.abspath(__file__)))
    project_dir = os.path.dirname(uproject)
    project_name = os.path.splitext(os.path.basename(uproject))[0]
    project = load_uproject(uproject)

    print("UE Platform Switcher %s" % __version__)
    print("")
    print("Project : %s" % uproject)
    print("Platform: %s" % names["label"])

    # ---- Work out what has to be done --------------------------------
    code_roots = find_code_roots(project_dir)
    clean_targets = find_clean_targets(project_dir, project_name, code_roots)
    includes = [] if args.clean_only else find_backslash_includes(code_roots)
    new_platform = None if args.clean_only else missing_target_platform(project, host)
    target = None if args.clean_only else find_editor_target(project_dir, project_name)

    engine = None
    if target:
        if args.engine:
            engine = normalize_engine_dir(args.engine)
            if not engine:
                raise SwitchError("Not an Unreal Engine folder: %s" % args.engine)
        else:
            association = str(project.get("EngineAssociation", ""))
            engine = find_engine(association, project_dir, host)
            if not engine:
                print('Unreal Engine "%s" was not found on this machine.' % association)
                if not args.yes and sys.stdin and sys.stdin.isatty():
                    engine = normalize_engine_dir(ask("Engine folder (Enter to cancel): "))
                if not engine:
                    raise SwitchError(
                        "No engine to build with. Pass it with --engine <folder>, "
                        "or use --clean-only."
                    )

    if engine:
        print("Engine  : %s (%s)" % (engine, engine_version(engine)))
    print("")

    # ---- Show the plan -----------------------------------------------

    steps = []
    if clean_targets:
        steps.append("Delete old build files:")
        steps.extend("    " + os.path.relpath(path, project_dir) for path in clean_targets)
    if includes:
        steps.append("Fix %d #include path(s) with backslashes in %d file(s)"
                     % (sum(count for _path, count in includes), len(includes)))
    if new_platform:
        steps.append('Add "%s" to TargetPlatforms in %s' % (new_platform, os.path.basename(uproject)))
    if target:
        steps.append("Generate %s project files" % names["ide"])
        if not args.no_build:
            steps.append("Build %s (%s, Development)" % (target, names["ubt"]))

    if not steps:
        print("Nothing to do. The project is ready for %s." % names["label"])
        return 0
    print("Steps:")
    for step in steps:
        print("  " + step if step.startswith("    ") else "  - " + step)
    print("")

    if args.dry_run:
        print("Dry run: nothing was changed.")
        return 0
    if not args.yes and ask("Continue? [y/N] ").lower() not in ("y", "yes"):
        print("Cancelled.")
        return 1

    # ---- Do it -------------------------------------------------------
    if clean_targets:
        print("Deleting old build files...")
        for path in clean_targets:
            try:
                delete(path)
            except OSError as error:
                raise SwitchError(
                    "Could not delete %s\n  %s\n"
                    "Close Unreal Editor and your IDE, then run this again." % (path, error)
                )

    if includes:
        print("Fixing #include paths...")
        for path, _count in includes:
            fix_backslash_includes(path)
            print("  " + os.path.relpath(path, project_dir))

    if new_platform:
        print("Updating %s..." % os.path.basename(uproject))
        project["TargetPlatforms"].append(new_platform)
        save_uproject(uproject, project)

    if target:
        if host == "Mac" and not shutil.which("xcodebuild"):
            print("Warning: Xcode was not found. Install it from the App Store to build C++.")
        generate, compile_editor = engine_commands(host, engine, uproject, target)

        print("Generating %s project files..." % names["ide"])
        if run(generate, host) != 0:
            raise SwitchError("Generating project files failed. See the output above.")

        if not args.no_build:
            print("Building %s..." % target)
            if run(compile_editor, host) != 0:
                raise SwitchError("The build failed. See the output above.")
    elif code_roots and not args.clean_only:
        print("No editor target found in Source, so nothing was built. Unreal Editor "
              "will offer to build missing modules when you open the project.")

    print("")
    if args.clean_only:
        print("Done. Build files were deleted.")
    else:
        print("Done. %s is ready for %s. Open %s to start."
              % (project_name, names["label"], os.path.basename(uproject)))
    return 0


def main(argv=None, host=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")  # never crash on unusual characters in paths
    args = parse_args(argv)
    try:
        return switch(args, host or detect_host())
    except SwitchError as error:
        print("")
        print("Error: %s" % error)
        return 1
    except KeyboardInterrupt:
        print("")
        print("Cancelled.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
