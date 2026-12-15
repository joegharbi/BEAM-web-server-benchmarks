"""Meter plugins: how a server's energy is measured. One file per meter, with a class `Plugin`.

Two roles (METERS=scaphandre psys tc66: the first name is the primary meter, the others are side meters):

  Meter      the primary meter (`primary = True`): fills the main Container and Host Energy columns and the idle
             and warm-up fields; chosen with measure_core --meter.
  SideMeter  a meter next to it: its own columns at the end of the CSV (`columns`), so meters can be compared run by
             run. measure_core and run_benchmarks.sh name no side meter: they go through the methods below, so a
             new side meter is one file here.
"""


class Meter:
    """Records power over the whole measurement; the energy of a time window is worked out afterwards."""
    tool = ""                   # the program it needs on PATH (checked before anything starts)

    def __init__(self, output_json):
        self.output_json = output_json

    @classmethod
    def check(cls, settings):
        """make doctor: its program on PATH (plugins/__init__.py)."""
        import shutil
        if not cls.tool:
            return []
        if shutil.which(cls.tool):
            return [("ok", f"{cls.tool} found", "")]
        return [("fail", f"{cls.tool} is not installed (not on PATH)", f"make help {cls.tool}")]

    def prepare(self):
        """Before the server starts: nothing of an earlier run may still be recording."""

    def start(self):
        raise NotImplementedError

    def stop(self):
        raise NotImplementedError

    def energy(self, name, energy_id, t0, t1):
        """The server's and the host's energy over [t0, t1] (dict, see scaphandre_energy.compute_window_energy)."""
        raise NotImplementedError

    def finish(self, name, energy_id, t0, t1, energy, idle, warmup_s):
        """After the energy is worked out: (the idle and warm-up CSV fields, the raw log's final path)."""
        raise NotImplementedError


class SideMeter:
    """A meter next to the primary one, with its own CSV columns.

    Two ways to record:
      per run      (per_session = False) its recorder starts and stops with every run (start_run, stop_run);
      per session  (per_session = True) one recorder for the whole measurement, started by run_benchmarks.sh
                   with session_command(); each run cuts its window out of that recorder's log. The log has one
                   reading per line; lines starting with # are notes.
    `required`: True = a meter that gives no readings stops the measurement; False = its columns stay empty and the
    run goes on.
    """
    name = ""
    columns = ()               # its CSV columns, in order (csv_columns.OTHER_METERS is built from them)
    per_session = False
    required = False

    @classmethod
    def check(cls, settings):
        """make doctor: what it needs on this machine (plugins/__init__.py); none by default."""
        return []

    @classmethod
    def for_run(cls, raw_prefix, session_log=""):
        """The meter for one run (raw_prefix: the run's raw file path without extension; session_log: the
        session's log, per-session meters only). None: it does not record this run (no session log)."""
        raise NotImplementedError

    def start_run(self):
        """Before the load (per-run meters); raises RuntimeError or OSError when it cannot start."""

    def stop_run(self):
        """After the load."""

    def fields(self, t0, t1, cpu_s):
        """{column: value} for the window [t0, t1]; cpu_s = {"server": CPU seconds of the server, or None}.
        An empty string for a value it could not work out."""
        raise NotImplementedError

    def discard_raw(self):
        """RAW_DATA=delete: remove what it recorded for this run."""

    @classmethod
    def session_command(cls, log_file, settings, python):
        """Per-session meters: the command (run as root) that records into log_file until it is stopped."""
        raise NotImplementedError

    @classmethod
    def session_label(cls, settings):
        """Per-session meters: a few words for messages, e.g. "TC66 on /dev/ttyACM0"."""
        return cls.name
