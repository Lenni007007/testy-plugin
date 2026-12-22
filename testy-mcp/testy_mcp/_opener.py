"""Best-effort local browser opening for admin invitations."""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from typing import Any


def open_admin(url: str, port: int, token: str, opener: str | None) -> dict[str, Any]:
    """Open an invitation without ever including its URL in an error response."""
    if opener:
        try:
            command = opener.replace("{url}", shlex.quote(url)).replace("{port}", shlex.quote(str(port))).replace(
                "{token}", shlex.quote(token)
            )
            if len(command) > 8192:
                raise ValueError("opener command is too long")
            result = subprocess.run(["sh", "-c", command], capture_output=True, text=True, timeout=10)
            if result.returncode == 0:
                return {"opened": True, "opened_via": "opener"}
            return {"opened": False, "opened_via": None, "opener_error": f"opener exited with code {result.returncode}"}
        except subprocess.TimeoutExpired:
            return {"opened": False, "opened_via": None, "opener_error": "opener timed out"}
        except (OSError, ValueError) as exc:
            return {"opened": False, "opened_via": None, "opener_error": str(exc)[:160]}

    desktop_allowed = bool(os.getenv("WAYLAND_DISPLAY")) or sys.platform == "darwin" or os.getenv("TESTY_ADMIN_OPEN_DESKTOP") == "1"
    if not desktop_allowed:
        return {"opened": False, "opened_via": None}
    command = "open" if sys.platform == "darwin" else shutil.which("xdg-open")
    if not command:
        return {"opened": False, "opened_via": None}
    try:
        subprocess.run([command, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=False)
        return {"opened": True, "opened_via": "desktop"}
    except (OSError, subprocess.TimeoutExpired):
        return {"opened": False, "opened_via": None}
