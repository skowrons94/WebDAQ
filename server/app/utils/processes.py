"""
Asking about other processes, the same way on Linux, macOS and Windows.

The one thing that must not be written naively: `os.kill(pid, 0)` is the POSIX
way to ask "is this process there?" and sends nothing. On Windows the same call
*terminates* the process — there, any signal number other than the two console
events means TerminateProcess. So nothing outside this module probes a pid.

psutil answers everything here on every platform and is used when installed
(it is in requirements.txt and environment.yml). Without it, Linux still works
from /proc as it always has; Windows can then only say "cannot tell", which
callers already treat as the careful answer.
"""

import os
import signal
from typing import List, Optional

try:
    import psutil
except ImportError:                                    # pragma: no cover
    psutil = None

IS_WINDOWS = os.name == 'nt'


def process_alive(pid: int) -> bool:
    """Whether a process with this pid exists (whoever owns it)."""
    if pid <= 0:
        return False
    if psutil is not None:
        try:
            return psutil.pid_exists(pid)
        except Exception:
            pass
    if IS_WINDOWS:
        return _windows_process_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True                 # there, owned by someone else
    except OSError:
        return False
    return True


def _windows_process_alive(pid: int) -> bool:
    import ctypes
    SYNCHRONIZE, STILL_ACTIVE = 0x00100000, 259
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, False, pid)
    if not handle:
        # 5 = access denied: it exists, and is not ours to open.
        return kernel32.GetLastError() == 5
    try:
        code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return True
        return code.value == STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def command_line(pid: int) -> Optional[str]:
    """
    A process's command line. '' when the process is gone; None when it cannot
    be read (another user's process, or no way to ask on this system).
    """
    if psutil is not None:
        try:
            return ' '.join(psutil.Process(pid).cmdline())
        except psutil.NoSuchProcess:
            return ''
        except Exception:
            return None
    try:
        with open(f'/proc/{pid}/cmdline', 'rb') as f:
            return f.read().replace(b'\0', b' ').decode('utf-8', 'replace').strip()
    except FileNotFoundError:
        return '' if os.path.isdir('/proc') else None
    except OSError:
        return None


def working_directory(pid: int) -> Optional[str]:
    """The directory a process runs in, or None when it cannot be found out."""
    if psutil is not None:
        try:
            return psutil.Process(pid).cwd()
        except Exception:
            return None
    try:
        return os.readlink(f'/proc/{pid}/cwd')
    except OSError:
        return None


def listening_pids(port: int) -> Optional[List[int]]:
    """
    The pids LISTENing on a TCP port, or None when this cannot be found out
    here (the caller then reads /proc itself, where there is one).
    """
    if psutil is None:
        return None
    try:
        connections = psutil.net_connections(kind='tcp')
    except Exception:
        # macOS and some hardened systems refuse this to an ordinary user.
        return None
    return sorted({c.pid for c in connections
                   if c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == port and c.pid})


def interrupt(pid: int) -> bool:
    """Request graceful SIGINT cleanup on POSIX; never terminate a Windows process.

    Unlike SIGTERM, SIGINT lets the adaptive tuner restore registers and write
    its report. Callers must verify the process identity before asking.
    """
    if IS_WINDOWS:
        return False
    if not process_alive(pid):
        return True
    try:
        os.kill(pid, signal.SIGINT)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    return True


def terminate(pid: int) -> bool:
    """Ask a process to stop (SIGTERM; on Windows that is an immediate end). False if it could not be asked."""
    if not process_alive(pid):
        return True                 # nothing to ask (Windows reports this as a plain OSError)
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    return True


def kill(pid: int) -> None:
    """Insist (SIGKILL where there is one)."""
    try:
        os.kill(pid, getattr(signal, 'SIGKILL', signal.SIGTERM))
    except OSError:
        pass
