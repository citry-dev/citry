"""
Run a task's hidden checks inside the grading container.

The container starts this file with `python -I`, which keeps the working
directory, PYTHONPATH and user site-packages off the import path. This file
adds only its own directory, so pytest can load the grader's plugin.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

if __name__ == "__main__":
    sys.exit(pytest.main(["-p", "plugin", *sys.argv[1:]]))
