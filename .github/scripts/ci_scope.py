"""Which tests CI runs for the paths a change touches, as lines for $GITHUB_OUTPUT.

Reads the changed paths on stdin, each ended by a NUL as git diff -z lists them, so a name
holding any character comes as it is; --all runs everything. bridge and gateway
run that package's own tests; root runs the root step, on tests/ and the test folders of the
packages that run, for any change.
"""

import sys
from collections.abc import Iterable
from pathlib import PurePosixPath

# Changing one of these can break either package: everything runs.
SHARED = {"uv.lock", "pyproject.toml", ".gitattributes", ".github/workflows/ci.yml"}
SHARED_FOLDERS = (".github/scripts",)


def scope(paths: Iterable[str]) -> dict[str, str]:
    bridge = gateway = root = False
    for path in map(PurePosixPath, paths):
        top = path.parts[0] if path.parts else ""
        if str(path) in SHARED or any(
            path.is_relative_to(folder) for folder in SHARED_FOLDERS
        ):
            bridge = gateway = root = True
        elif top == "agent-bridge":
            bridge = root = True
        elif top == "mcp-gateway":
            gateway = root = True
        # Any other path runs the root tests: the docs' link check follows links to any
        # file (LICENSE, a workflow), so any change can break one.
        else:
            root = True
    # In the root pyproject's testpaths order, so a run of all three is the local
    # `uv run --exact pytest`.
    folders = ["agent-bridge/tests"] if bridge else []
    folders += ["mcp-gateway/tests"] if gateway else []
    folders += ["tests"]
    return {
        "bridge": str(bridge).lower(),
        "gateway": str(gateway).lower(),
        "root": str(root).lower(),
        "root_paths": " ".join(folders),
    }


def main(argv: list[str]) -> None:
    # --all: as if the shared files changed, which runs everything.
    paths = sorted(SHARED) if "--all" in argv else sys.stdin.read().split("\0")
    for key, value in scope(path for path in paths if path).items():
        print(f"{key}={value}")


if __name__ == "__main__":
    main(sys.argv[1:])
