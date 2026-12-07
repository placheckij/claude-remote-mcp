"""Fails on `from <first-party module> import _name`: ruff's SLF001 sees `module._name`, not
this. Takes the Python files to check as arguments."""

import ast
import sys

FIRST_PARTY = ("agent_bridge", "mcp_gateway")


def _private(name: str) -> bool:
    return name.startswith("_") and not name.endswith("__")


def main(paths: list[str]) -> int:
    found = 0
    for path in paths:
        with open(path, encoding="utf-8") as file:
            tree = ast.parse(file.read(), path)
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom):
                continue
            module = node.module or ""
            if node.level == 0 and module.split(".")[0] not in FIRST_PARTY:
                continue
            for alias in node.names:
                if _private(alias.name):
                    print(
                        f"{path}:{node.lineno}: imports private {alias.name} from {module}"
                    )
                    found += 1
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
