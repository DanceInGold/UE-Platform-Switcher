# UE Platform Switcher

Moves an Unreal Engine project from Windows to macOS, or back, with one command.

Copy the tool next to your `.uproject`, run it on the computer you are switching to, and open the project.

## Install

1. Download `UE-Platform-Switcher.zip` from the [latest release](https://github.com/DanceInGold/UE-Platform-Switcher/releases/latest).
2. Unzip it into your project folder, next to the `.uproject` file.

```
MyGame/
├── MyGame.uproject
├── SwitchPlatform.bat       <- Windows
├── SwitchPlatform.command   <- macOS
└── SwitchPlatform.py
```

## Use

Close Unreal Editor and your IDE first.

| You are now on | Do this |
| --- | --- |
| Windows | Double-click `SwitchPlatform.bat` |
| macOS | Open Terminal in the project folder and run `sh SwitchPlatform.command` |

The tool shows what it will do and asks before changing anything. When it says `Done`, open your `.uproject`.

## What it does

1. **Deletes old build files**: `Binaries`, `Intermediate`, `.vs`, the `.sln` and the Xcode workspace, for the project and for every plugin that has C++ source.
2. **Fixes C++ includes**: `#include "Folder\File.h"` becomes `#include "Folder/File.h"`. Backslashes only compile on Windows; forward slashes work everywhere.
3. **Updates the `.uproject`**: adds the new platform to `TargetPlatforms`, if the project limits its platforms.
4. **Generates project files** for Visual Studio (Windows) or Xcode (macOS).
5. **Builds the editor** for the new platform.

`Content`, `Config`, `Saved` and plugins without source code are never touched.

Blueprint-only projects are just cleaned; there is nothing to build.

## Options

| Option | What it does |
| --- | --- |
| `--dry-run` | Show what would happen, change nothing |
| `--clean-only` | Only delete old build files |
| `--no-build` | Skip building the editor |
| `--engine <folder>` | Use this Unreal Engine folder |
| `--project <file>` | Use this `.uproject` |
| `-y` | Do not ask for confirmation |

Example: `SwitchPlatform.bat --dry-run`

## Requirements

- Unreal Engine 4 or 5
- Windows: Visual Studio with the C++ game development tools
- macOS: Xcode
- Python 3. If it is missing, the tool uses the Python bundled with a Launcher-installed Unreal Engine.

## Troubleshooting

**"Unreal Engine was not found"**
Engines installed with the Epic Games Launcher are found automatically. For a source build, pass the folder: `--engine "D:\UnrealEngine"`.

**"Could not delete ..."**
Unreal Editor or your IDE is still open. Close them and run the tool again.

**macOS will not open `SwitchPlatform.command` with a double-click**
macOS blocks downloaded scripts. Run it from Terminal as shown above.

**The build fails**
The compiler output is printed above the error. Code that only exists on one platform (for example `Windows.h`) has to be fixed by hand.

## Development

Run the tests (no Unreal Engine needed):

```
python -m unittest discover -s tests -v
```
