"""Single-writer process guard (Linux/macOS). Lock file must not be deleted while in use."""
import fcntl, os

def acquire(path: str | os.PathLike[str]) -> int:
    fd=os.open(path,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise RuntimeError('Another process owns the database lock') from None
    return fd  # held for process lifetime; released by OS on exit
