"""Read an owner-private model route from Saru runner custody."""

import json
import os
import stat


def load_free_provider_config(path):
    if path is None:
        raise ValueError("The free benchmark needs its Saru-local model route")
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
    ):
        raise PermissionError("The model route must be an owner-private regular file")
    config = json.loads(path.read_bytes())
    required = {
        "M13_MODEL_BASE",
        "M13_MODEL_KEY",
        "M13_MODEL_ALIAS",
        "M13_VERIFIER_ALIAS",
        "M13_VERIFIER_RESOLVED",
    }
    if (
        not isinstance(config, dict)
        or set(config) != required
        or any(
            not isinstance(value, str) or not value.strip() or not value.isprintable()
            for value in config.values()
        )
    ):
        raise ValueError("The Saru-local model route is incomplete")
    os.environ.update(config)
