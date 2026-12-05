"""Local, aggregate-only operational status (never publicly routed)."""
import json, os, pathlib, tempfile, time

from typing import Any

def write_status(data: str | os.PathLike[str], name: str, payload: dict[str, Any]) -> None:
    directory=pathlib.Path(data)/'health';directory.mkdir(mode=0o700,exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w',dir=directory,prefix='.'+name+'-',delete=False) as f:
        p=pathlib.Path(f.name)
        try:
            json.dump({'time':time.time(),**payload},f);f.flush();os.fsync(f.fileno());p.replace(directory/(name+'.json'))
        finally:p.unlink(missing_ok=True)
