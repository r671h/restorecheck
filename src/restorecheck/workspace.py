"""Private working directories for a run.

Downloaded backups can contain production data, so they live in a directory only the current user
can read (0700), which is removed when the run ends, also after an error or Ctrl+C.
"""

import shutil
import stat
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import structlog

_log = structlog.get_logger(__name__)


@contextmanager
def private_directory(prefix: str = "restorecheck-") -> Iterator[Path]:
    """A new directory readable only by the current user, removed on exit."""
    path = Path(tempfile.mkdtemp(prefix=prefix))
    try:
        # mkdtemp already creates it with 0700; stating it keeps the guarantee visible here.
        path.chmod(0o700)
        yield path
    finally:
        shutil.rmtree(path, onexc=_retry_or_log)


def _retry_or_log(function: Callable[[str], object], name: str, error: BaseException) -> None:
    # Windows refuses to delete read-only files; clearing the flag and retrying handles that.
    # Anything else is logged rather than raised, so it never hides the error that ended the run.
    try:
        if isinstance(error, PermissionError):
            Path(name).chmod(stat.S_IWRITE)
            function(name)
            return
    except OSError as retry_error:
        error = retry_error
    _log.warning("could not remove temporary file", path=name, error=str(error))
