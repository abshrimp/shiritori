"""systemd ExecStopPost records outcome, including timeout or SIGKILL."""
import os, pathlib, time
from monitor import save
save(pathlib.Path('/var/lib/shiritori-offsite/status.json'),{'ok':os.getenv('SERVICE_RESULT')=='success','time':time.time()},0o644)
