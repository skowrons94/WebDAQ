"""
The RUReader conversion of a run's data to ROOT, in the background, one
conversion per run at a time.
"""

import logging
import os
import re
import shutil
import subprocess
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from ..utils import platform_hints
from .files import TIME_UNITS, conversion_settings, list_files, root_output, run_dir

logger = logging.getLogger(__name__)

# The converter installed by install.sh. Overridable for unusual setups.
RUREADER_BIN = os.getenv("RUREADER_BIN", "RUReader")

# Optional environment prefix (e.g. a conda env) whose bin/ is prepended to the
# converter's PATH. Needed when RUReader was built against a ROOT living in a
# different environment from the one the server runs in — see _annotate_log.
RUREADER_ENV_PREFIX = os.getenv("RUREADER_ENV_PREFIX", "")

# ROOT's interpreter probes the compiler it was built with to find the C++
# standard headers. When that compiler is not on PATH it prints this and carries
# on; RUReader only uses compiled ROOT I/O, so the conversion still completes.
_CLING_SIGNATURE = "cannot extract standard library include paths"

# ─────────────────────────────────────────────────────── RUReader conversion

# The ROOT compression algorithms RUReader accepts after -a.
COMPRESSION_ALGOS = ("zlib", "lzma", "lz4", "zstd")
# The board id in a CAEN board aggregate header is five bits wide, matching
# RUReader::kMaxBoards.
MAX_BOARD_ID = 31


def _whole(value: Any, low: int, high: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def check_options(options: Dict[str, Any]) -> Optional[str]:
    """What is wrong with conversion options a user sent, or None.

    Unset (None or "") means RUReader's own default. A value outside what
    RUReader takes is refused rather than changed quietly.
    """
    def unset(key: str) -> bool:
        return options.get(key) in (None, "")

    if not unset("source") and options["source"] not in ("raw", "coincidences"):
        return "source is raw or coincidences."
    if not unset("ts_unit") and options["ts_unit"] not in TIME_UNITS:
        return f"ts_unit is one of {', '.join(TIME_UNITS)}."
    if not unset("algo") and options["algo"] not in COMPRESSION_ALGOS:
        return f"algo is one of {', '.join(COMPRESSION_ALGOS)}."
    if not unset("compression") and not _whole(options["compression"], 0, 9):
        return "compression is a whole number from 0 to 9."
    if not unset("buffer_mb") and not _whole(options["buffer_mb"], 1, 1024):
        return "buffer_mb is a whole number from 1 to 1024."
    waves = options.get("wave_select")
    if waves not in (None, "", {}):
        if not isinstance(waves, dict):
            return "wave_select maps a board id to trace 1 or 2."
        for board_id, wave in waves.items():
            if not (str(board_id).isdigit() and int(board_id) <= MAX_BOARD_ID) or wave not in (1, 2) \
                    or isinstance(wave, bool):
                return f"wave_select maps a board id (0 to {MAX_BOARD_ID}) to trace 1 or 2."
    return None


def _clamp_int(value: Any, low: int, high: int) -> int:
    """Coerce an option to an int inside [low, high]. Never raises."""
    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError):
        return low


def _wave_selection(options: Dict[str, Any]) -> Dict[int, int]:
    """
    Parse the per-board trace choice for -w, dropping anything unusable.

    Accepts ``{"wave_select": {"<board id>": 1|2}}``. RUReader only knows waves
    1 and 2 and board ids 0..31, and a bad pair makes it exit rather than
    convert, so anything else is silently left out instead of being passed on.
    """
    raw = options.get("wave_select") or {}
    if not isinstance(raw, dict):
        return {}

    selection: Dict[int, int] = {}
    for board_id, wave in raw.items():
        try:
            board_id, wave = int(board_id), int(wave)
        except (TypeError, ValueError):
            continue
        if 0 <= board_id <= MAX_BOARD_ID and wave in (1, 2):
            selection[board_id] = wave
    return selection


_BOARD_NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$')


def _board_argument(board) -> Tuple[str, str]:
    """A board of the run's record as RUReader's "-d name id": a model name
    and a number, nothing that could read as another option."""
    if not isinstance(board, dict):
        raise ValueError("a board of the run record is not an object")
    name, bid = str(board.get("name", "")), board.get("id")
    if isinstance(bid, bool) or not _BOARD_NAME.match(name):
        raise ValueError(f"the board name {name[:40]!r} is not a model name")
    try:
        number = int(str(bid))
    except (TypeError, ValueError):
        raise ValueError(f"the board id {str(bid)[:20]!r} is not a number")
    if not 0 <= number <= MAX_BOARD_ID:
        raise ValueError(f"the board id {number} is out of range")
    return name, str(number)


def _converter_env() -> Optional[Dict[str, str]]:
    """Environment for the converter, or None to inherit the server's.

    RUReader must find the ROOT it was linked against. When that ROOT lives in a
    different environment from the one running the server, point at it with
    RUREADER_ENV_PREFIX and its bin/ goes to the front of PATH.
    """
    if not RUREADER_ENV_PREFIX:
        return None
    bin_dir = os.path.join(RUREADER_ENV_PREFIX, "bin")
    if not os.path.isdir(bin_dir):
        logger.warning(f"RUREADER_ENV_PREFIX={RUREADER_ENV_PREFIX} has no bin/ — ignoring")
        return None
    env = os.environ.copy()
    env["PATH"] = bin_dir + os.pathsep + env.get("PATH", "")
    return env


def _annotate_log(lines: List[str], produced_output: bool) -> List[str]:
    """Explain converter output that looks alarming but is not.

    The cling message is the common one: ROOT prints a multi-line ERROR when it
    cannot locate the C++ standard headers, which happens whenever the compiler
    ROOT was built with is absent from the environment. RUReader does not use
    the interpreter, so the ROOT file is written correctly regardless — but an
    operator reading "ERROR" at the end of a log has no way to know that.
    """
    if not any(_CLING_SIGNATURE in line for line in lines):
        return lines

    if produced_output:
        note = (
            "NOTE: the 'cling ... cannot extract standard library include paths' error "
            "above is harmless — the ROOT file was written correctly. It means RUReader "
            "was built against a ROOT installation whose compiler is not on PATH here "
            "(typically RUReader built in one conda environment, server running in "
            "another). To silence it, rebuild RUReader in the environment the server "
            "runs in with ./install.sh, or set RUREADER_ENV_PREFIX to the environment "
            "that provides its ROOT.")
    else:
        note = (
            "NOTE: ROOT could not locate the C++ standard headers (the 'cling' error "
            "above). RUReader was built against a ROOT whose compiler is not on PATH "
            "here. Rebuild RUReader in the environment the server runs in with "
            "./install.sh, or set RUREADER_ENV_PREFIX to the environment providing "
            "its ROOT.")
    return [note] + lines



def _recording(run_number: int) -> bool:
    """Whether this run is the one being written now."""
    try:
        from . import state
        daq = state.daq()
        return bool(daq.is_running() and daq.get_save_data() and int(daq.get_run_number()) == int(run_number))
    except Exception:
        return False

class ConversionManager:
    """
    Runs RUReader in the background, one conversion per run at a time.

    Conversions take minutes on a large run, so the request only starts the job
    and the dashboard polls ``status``. Output goes to ``run<N>.root`` in the
    folder of the conversion settings (files.root_folder), by default the run
    directory.
    """

    def __init__(self) -> None:
        self._jobs: Dict[int, Dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._capabilities: Optional[Dict[str, bool]] = None

    def available(self) -> Optional[str]:
        """Path to the RUReader binary, or None when it is not installed."""
        return shutil.which(RUREADER_BIN)

    def capabilities(self) -> Dict[str, bool]:
        """
        Which optional flags the *installed* binary understands.

        The binary on PATH is not necessarily built from the pinned submodule —
        an older RUReader has no --ts-unit or --compression, and passing them
        makes it exit with "Unknown option" instead of converting. So ask it
        once (via --help) and only send flags it advertises.
        """
        if self._capabilities is not None:
            return self._capabilities

        caps = {"ts_unit": False, "compression": False, "ignore_fail": False,
                "header_boards": False, "algo": False, "buffer": False,
                "wave": False, "force_dual_trace": False,
                "ignore_psd_boards": False, "verbose": False, "wdqc": False}
        binary = self.available()
        if binary:
            help_text = ""
            for flag in ("--help", "-h"):
                try:
                    proc = subprocess.run([binary, flag], capture_output=True,
                                          text=True, timeout=15)
                    help_text = (proc.stdout or "") + (proc.stderr or "")
                    if help_text.strip():
                        break
                except Exception as e:      # binary missing, not executable, hangs
                    logger.warning(f"Could not query {binary} {flag}: {e}")
            caps["ts_unit"] = "--ts-unit" in help_text
            caps["compression"] = "--compression" in help_text
            caps["ignore_fail"] = "--ignore-fail" in help_text
            caps["algo"] = "--algo" in help_text
            caps["buffer"] = "--buffer" in help_text
            caps["wave"] = "--wave" in help_text
            caps["force_dual_trace"] = "--force-dual-trace" in help_text
            caps["ignore_psd_boards"] = "--ignore-psd-boards" in help_text
            caps["verbose"] = "--verbose" in help_text
            # Converts WebDAQ coincidence files: a coincidence-only run gets
            # the same tree and run record as any other.
            caps["wdqc"] = ".wdqc" in help_text
            # Newer builds read the board list from the .caendat header and only
            # accept -d as an override; older ones REQUIRE it and abort with
            # "No digitizer specified" without it.
            caps["header_boards"] = "Override the board type" in help_text
            if not any(caps.values()):
                logger.warning(
                    f"{binary} advertised no known options — treating it as a "
                    "minimal build and passing only -i/-o.")

        self._capabilities = caps
        return caps

    def status(self, run_number: int) -> Dict[str, Any]:
        run_number = int(run_number)
        with self._lock:
            job = self._jobs.get(run_number)
            state = dict(job) if job else {"state": "idle"}
        # An earlier conversion (or one from a previous server run) shows up as
        # a .root file even with no job in memory.
        outputs = [f["name"] for f in list_files(run_number)["root"]]
        state["outputs"] = outputs
        state["converted"] = any(not o.endswith("_coinc.root") for o in outputs)
        state["coincidences_converted"] = any(o.endswith("_coinc.root") for o in outputs)
        state["binary"] = self.available()
        # Lets the UI offer only the options this build actually accepts.
        state["capabilities"] = self.capabilities()
        return state

    def converting(self, run_number: int) -> bool:
        """Whether a conversion of this run is writing its ROOT file now."""
        with self._lock:
            job = self._jobs.get(int(run_number))
            return bool(job and job.get("state") == "running")

    def start(self, run_number: int, options: Optional[Dict[str, Any]] = None) -> Tuple[bool, str]:
        """Kick off a conversion. Returns (started, message)."""
        run_number = int(run_number)
        # Keys with "_" are set here only (the input and output paths).
        options = {k: v for k, v in (options or {}).items() if not str(k).startswith("_")}

        if not os.path.isdir(run_dir(run_number)):
            return False, f"Run {run_number} has no data directory."
        chosen = conversion_settings()
        if chosen["root_dir"] and not os.path.isdir(chosen["root_dir"]):
            return False, f"The ROOT folder {chosen['root_dir']} does not exist (a disk not mounted?)."
        # The timestamp unit last chosen, when the request names none (Analysis).
        if options.get("ts_unit") in (None, ""):
            options["ts_unit"] = chosen["ts_unit"]
        if _recording(run_number):
            return False, f"Run {run_number} is still recording. Convert it after Stop."
        names = [f["name"] for f in list_files(run_number)["data"]]
        # A run saved as coincidences only: RUReader converts its coincidence
        # file when it can (same tree and run record as any run); otherwise
        # uproot does, with the same branches but no run record. With a
        # .caendat next to it, the .caendat is what is converted (every hit).
        coincidences_only = not any(n.endswith(".caendat") for n in names) \
            and any(n.endswith(".wdqc") for n in names)
        # A plug-in driver's run (the demo boards, boards/drivers): its list-mode
        # files go to ROOT with uproot, in the same tree layout.
        listmode_only = not any(n.endswith((".caendat", ".wdqc", ".h5")) for n in names) \
            and any(n.endswith(".wdlm") for n in names)
        if listmode_only:
            with self._lock:
                job = self._jobs.get(run_number)
                if job and job.get("state") == "running":
                    return False, f"Run {run_number} is already being converted."
                self._jobs[run_number] = {"state": "running", "started_at": time.time(),
                                          "output": None, "log": [], "returncode": None}
            threading.Thread(target=self._convert_listmode, args=(run_number,),
                             name=f"listmode-run{run_number}", daemon=True).start()
            return True, f"Converting run {run_number}…"
        # A run with both files: options source="coincidences" converts the
        # coincidence file, to run<N>_coinc.root beside run<N>.root.
        if options.get("source") == "coincidences" and not coincidences_only:
            from ..services.coincidence_file import run_parts
            parts = run_parts(run_dir(run_number), run_number)
            if not parts:
                return False, f"Run {run_number} has no coincidence file."
            if len(parts) > 1:
                return False, f"Run {run_number}'s coincidence file is split in {len(parts)} parts; convert them with RUReader by hand."
            binary = self.available()
            if not (binary and self.capabilities().get("wdqc")):
                return False, "The installed RUReader cannot read coincidence files. " + platform_hints.rureader_rebuild_hint()
            options = dict(options, _input=parts[0], _output=root_output(run_number, coincidences=True))
        binary = None if "_input" not in options else binary
        if coincidences_only and self.available() and self.capabilities().get("wdqc"):
            coincidences_only, binary = False, self.available()
        elif not coincidences_only and "_input" not in options:
            binary = self.available()
            if not binary:
                return False, platform_hints.rureader_missing_hint(RUREADER_BIN)
            if not any(n.endswith(".caendat") for n in names):
                return False, f"Run {run_number} contains no .caendat files to convert."

        with self._lock:
            job = self._jobs.get(run_number)
            if job and job.get("state") == "running":
                return False, f"Run {run_number} is already being converted."
            self._jobs[run_number] = {
                "state": "running", "started_at": time.time(),
                "output": None, "log": [], "returncode": None,
            }

        thread = threading.Thread(
            target=self._convert_coincidences if coincidences_only else self._convert,
            args=(run_number,) if coincidences_only else (run_number, binary, options),
            name=f"rureader-run{run_number}", daemon=True)
        thread.start()
        return True, f"Converting run {run_number}…"

    def _convert(self, run_number: int, binary: str, options: Dict[str, Any]) -> None:
        # Anything that goes wrong, also while the command is put together,
        # ends the job as failed: a job left "running" refuses every new
        # conversion of the run until the server restarts.
        try:
            self._convert_job(run_number, binary, options)
        except Exception as e:
            self._fail(run_number, [f"Conversion failed: {e}"])

    def _convert_job(self, run_number: int, binary: str, options: Dict[str, Any]) -> None:
        directory = run_dir(run_number)
        output = options.get("_output") or root_output(run_number)
        # RUReader accepts a directory and converts every .caendat inside it in
        # name order, which is how a run split across files keeps its time order.
        cmd = [binary, "-i", options.get("_input") or directory, "-o", output]

        # Only send options this build understands (see capabilities()).
        caps = self.capabilities()
        skipped = []

        ts_unit = options.get("ts_unit")
        if ts_unit in TIME_UNITS:
            if caps["ts_unit"]:
                cmd += ["-t", str(ts_unit)]
            else:
                skipped.append(f"timestamp unit '{ts_unit}'")

        level = options.get("compression")
        if level is not None:
            if caps["compression"]:
                cmd += ["-c", str(_clamp_int(level, 0, 9))]
            else:
                skipped.append("ROOT compression level")

        algo = options.get("algo")
        if algo in COMPRESSION_ALGOS:
            if caps["algo"]:
                cmd += ["-a", str(algo)]
            else:
                skipped.append(f"compression algorithm '{algo}'")

        buffer_mb = options.get("buffer_mb")
        if buffer_mb is not None:
            if caps["buffer"]:
                cmd += ["-b", str(_clamp_int(buffer_mb, 1, 1024))]
            else:
                skipped.append("read buffer size")

        # Traces. --force-dual-trace keeps both analog traces; without it a board
        # that records two of them keeps one, and --wave says which. The two are
        # mutually exclusive in effect, so sending the selection alongside the
        # force flag would only be noise.
        if options.get("force_dual_trace"):
            if caps["force_dual_trace"]:
                cmd.append("--force-dual-trace")
            else:
                skipped.append("dual trace")
        else:
            for board_id, wave in sorted(_wave_selection(options).items()):
                if caps["wave"]:
                    cmd += ["-w", str(wave), str(board_id)]
                else:
                    skipped.append("trace selection")
                    break

        if options.get("ignore_psd_boards"):
            if caps["ignore_psd_boards"]:
                cmd.append("--ignore-psd-boards")
            else:
                skipped.append("skipping PSD boards")

        # One -v prints more about the run, two prints a line per event, which
        # on a real run is millions of lines. The tail we keep is 60 lines, so
        # the second level would bury everything useful: cap it at one.
        if options.get("verbose"):
            if caps["verbose"]:
                cmd.append("-v")
            else:
                skipped.append("verbose output")

        # The boards from the run's own record, always: the file header does
        # not tell every model apart (an 8-channel 4 ns PSD board reads as a
        # V1720, whose data layout differs from a DT5725's), and an older
        # RUReader aborts with "No digitizer specified" without them.
        boards = options.get("boards") or []
        for board in boards:
            name, bid = _board_argument(board)
            cmd += ["-d", name, bid]
        if not caps["header_boards"]:
            if not boards:
                skipped.append(
                    "board list (this RUReader cannot read it from the file header, "
                    "and the run has no board record to supply it from)")

        # A board-failure flag makes RUReader stop and ask; the dashboard has no
        # console to answer on, so always pass through and report it in the log.
        if caps["ignore_fail"]:
            cmd.append("--ignore-fail")

        logger.info(f"Run {run_number}: {' '.join(cmd)}")
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=3 * 3600,
                                  env=_converter_env())
            log = (proc.stdout or "") + (proc.stderr or "")
            # Keep the tail: enough to diagnose, small enough to ship as JSON.
            lines = [l for l in log.splitlines() if l.strip()][-60:]
            lines = _annotate_log(lines, produced_output=os.path.isfile(output))
            if skipped:
                lines.insert(0, (
                    "NOTE: the installed RUReader does not support "
                    + ", ".join(skipped)
                    + " — converted without it. " + platform_hints.rureader_rebuild_hint()))
            ok = proc.returncode == 0 and os.path.isfile(output)
            with self._lock:
                self._jobs[run_number] = {
                    "state": "done" if ok else "failed",
                    "started_at": self._jobs[run_number].get("started_at"),
                    "finished_at": time.time(),
                    "output": os.path.basename(output) if ok else None,
                    "returncode": proc.returncode,
                    "log": lines,
                }
            logger.info(f"Run {run_number}: conversion {'succeeded' if ok else 'failed'}")
        except subprocess.TimeoutExpired:
            self._fail(run_number, ["Conversion timed out after 3 hours."])
        except Exception as e:
            self._fail(run_number, [f"Conversion failed: {e}"])

    def _convert_coincidences(self, run_number: int) -> None:
        """A run whose events are in its coincidence file only: the file to
        ROOT, in the tree layout the Analysis page reads."""
        from ..services import coincidence_file
        directory = run_dir(run_number)
        output = root_output(run_number)
        try:
            parts = coincidence_file.run_parts(directory, run_number)
            done = coincidence_file.to_root(parts, output)
            with self._lock:
                self._jobs[run_number] = {
                    "state": "done",
                    "started_at": self._jobs[run_number].get("started_at"),
                    "finished_at": time.time(),
                    "output": os.path.basename(output),
                    "returncode": 0,
                    "log": [f"Converted the coincidence file ({len(parts)} part(s)): "
                            f"{done['events']} events, {done['hits']} hits, tree Data."],
                }
            logger.info(f"Run {run_number}: coincidence file converted")
        except Exception as e:
            self._fail(run_number, [f"Conversion of the coincidence file failed: {e}"])

    def _convert_listmode(self, run_number: int) -> None:
        """A plug-in driver's run: its list-mode files (.wdlm) to ROOT."""
        from ..boards.drivers import listmode
        directory = run_dir(run_number)
        output = root_output(run_number)
        try:
            paths = sorted(os.path.join(directory, n) for n in os.listdir(directory) if n.endswith(".wdlm"))
            done = listmode.to_root(paths, output)
            with self._lock:
                self._jobs[run_number] = {
                    "state": "done",
                    "started_at": self._jobs[run_number].get("started_at"),
                    "finished_at": time.time(),
                    "output": os.path.basename(output),
                    "returncode": 0,
                    "log": [f"Converted {done['files']} list-mode file(s): {done['events']} events, tree Data."],
                }
            logger.info(f"Run {run_number}: list-mode files converted")
        except Exception as e:
            self._fail(run_number, [f"Conversion of the list-mode files failed: {e}"])

    def _fail(self, run_number: int, log: List[str]) -> None:
        logger.error(f"Run {run_number}: {log[0] if log else 'conversion failed'}")
        with self._lock:
            self._jobs[run_number] = {
                "state": "failed", "finished_at": time.time(),
                "output": None, "returncode": None, "log": log,
            }


_conversion_manager: Optional[ConversionManager] = None


def get_conversion_manager() -> ConversionManager:
    global _conversion_manager
    if _conversion_manager is None:
        _conversion_manager = ConversionManager()
    return _conversion_manager
