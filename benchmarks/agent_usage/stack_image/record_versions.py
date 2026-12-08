"""Record the tools a first-round image holds, so each attempt can name its environment."""

import json
import platform
import subprocess
import sys
from pathlib import Path


def output(*command: str) -> str:
    return subprocess.check_output(command, text=True).strip()


def frozen(python: str) -> dict[str, str]:
    """List an environment's packages as name -> version."""
    lines = output(python, "-m", "pip", "freeze", "--all").splitlines()
    return dict(line.split("==", 1) for line in lines if "==" in line)


def main() -> None:
    # The stage name tells the base layer's record from a stack's; each stack
    # image overwrites the base's file with its own, larger record.
    versions = {
        "stage": sys.argv[1],
        "python": platform.python_version(),
        "node": output("/usr/local/bin/node", "--version"),
        "claude_code": output("/usr/local/bin/claude", "--version"),
        "git": output("git", "--version"),
        "packages": frozen(sys.executable),
        "grader_packages": frozen("/opt/grader/bin/python"),
        "chromium": sorted(path.name for path in Path("/opt/playwright").iterdir()),
    }
    Path("/opt/agent-eval/versions.json").write_text(json.dumps(versions, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
