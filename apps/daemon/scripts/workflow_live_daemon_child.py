"""Production daemon lifecycle with isolated config supplied over stdin, never persisted credentials."""
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

if __name__ == "__main__":
    payload = json.loads(sys.stdin.readline())
    os.environ["WORKSTEP_CONFIG_DIR"] = payload["config_dir"]
    os.environ["WORKSTEP_DAEMON_URL"] = payload["url"]
    os.environ["WORKSTEP_DESKTOP_TOKEN"] = payload["desktop_token"]
    os.environ["WORKSTEP_SKIP_CUSTOM_ENGINES"] = "1"
    from services.config import config_store
    config_store._cache = payload["config"]
    save = config_store._save
    def safe_save():
        current = config_store._cache
        try:
            config_store._cache = {k: current[k] for k in ("projects", "user", "device") if k in current}
            save()
        finally:
            config_store._cache = current
    config_store._save = safe_save
    import main
    import uvicorn
    uvicorn.run(main.app, host="127.0.0.1", port=payload["port"], log_level="warning")
