"""Source entry point; packaged executable uses the same application."""
import importlib.util
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parent
sys.path.insert(0, str(PROJECT / "src"))


def _missing_qt():
    """Explain a bare-Python launch before it becomes an import traceback."""
    venv_python = PROJECT / ".venv" / "Scripts" / "python.exe"
    if not venv_python.is_file():
        venv_python = PROJECT / ".venv" / "bin" / "python"
    print(
        "Media Tool needs PySide6, which is not installed for this interpreter:\n"
        f"  {sys.executable}\n\n"
        "Run it with the project's virtual environment instead:\n"
        f"  \"{venv_python}\" run.py --v2",
        file=sys.stderr,
    )


if importlib.util.find_spec("PySide6") is None:
    _missing_qt()
    raise SystemExit(1)

from media_tool.app import main  # noqa: E402 - after the Qt availability check

if __name__ == "__main__":
    raise SystemExit(main())
