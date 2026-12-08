"""
The runs domain: the run state, one start and one stop sequence, closing a
run record, run directories, startup recovery and the run files.

What other packages use:

    state        is_running(), anything_going(), run_lock(), needs_idle(what),
                 not_during_transition
    controller   start(), stop(), reset(), add_recording(), set_flask_app()
    records      lock (notes and labels), set_charge(), append_note(),
                 run_exists(), CARRIED_OVER_FIELDS
    directories  run_dir(), DATA_DIR
    recovery     recover() (at startup)
    files        what a run directory holds, its current and stats
    convert      the RUReader conversion

Imported module by module (from app.runs import records): importing this
package starts nothing.
"""
