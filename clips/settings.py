"""Settings for the host-side clip job, which runs outside the bot's container.

The community's name and look are the bot's own settings, so the job reads them from the same .env (in the repository
folder). A variable set in the job's environment wins. Standard library only: the host has no Python packages.
"""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read_env(path):
    cfg = {}
    with open(path, encoding="utf8") as lines:
        for line in lines:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                cfg[k.strip()] = v.strip().strip('"').strip("'")
    return cfg


def _load():
    try:
        return read_env(os.path.join(ROOT, ".env"))
    except OSError:
        return {}


_ENV = _load()


def setting(name, default=""):
    return (os.environ.get(name) or _ENV.get(name) or "").strip() or default


COMMUNITY_NAME = setting("COMMUNITY_NAME")
COMMUNITY_SINCE = setting("COMMUNITY_SINCE")
# The logo in the band above the gameplay. A relative path starts at the repository folder; blank means no logo.
LOGO = os.path.join(ROOT, setting("CLIPS_LOGO")) if setting("CLIPS_LOGO") else None
