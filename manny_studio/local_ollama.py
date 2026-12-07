"""Start the workspace-local Windows Ollama runtime."""

import os
import subprocess
from pathlib import Path


def main() -> int:
    runtime = Path(__file__).resolve().parent.parent / ".ollama"
    executable = runtime / "portable" / "ollama.exe"
    if not executable.is_file():
        raise SystemExit(f"Portable Ollama was not found at {executable}.")
    profile = runtime / "profile"
    profile.mkdir(parents=True, exist_ok=True)
    # Ollama resolves its settings and identity from the child process profile.
    environment = os.environ.copy()
    environment.pop("MANNY_GEMINI_FREE_API_KEY", None)
    environment.update({
        "USERPROFILE": str(profile),
        "OLLAMA_MODELS": str(runtime / "models"),
        "OLLAMA_HOST": "127.0.0.1:11434",
        "OLLAMA_NO_CLOUD": "1",
        "OLLAMA_VULKAN": "1",
        "OLLAMA_NUM_PARALLEL": "1",
    })
    try:
        return subprocess.call([str(executable), "serve"], env=environment)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
