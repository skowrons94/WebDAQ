"""Make a support bundle, or print the diagnostics, from a terminal.

    python scripts/support_bundle.py [--dir <experiment>] [--out <file.zip>]
    python scripts/support_bundle.py --print [--dir <experiment>]

For when the server will not start, so that there is no System page to
download the bundle from. The bundle is the same one (app/services/
support_bundle.py): the diagnostics, the end of server.log, the settings files
with every secret removed, the installed packages. No run data, no accounts.
What only the running server knows (the boards, the current monitor) is marked
"unknown".

Needs nothing but Python: it does not import Flask or the application, so it
works in an environment that is broken, and is safe while the server runs.
"""
import argparse
import os
import sys
import types

SERVER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load():
    """The three modules it needs, without running app/__init__.py (which
    imports Flask): the packages are declared empty and only what is asked for
    is read from them."""
    for name, path in (('app', os.path.join(SERVER, 'app')),
                       ('app.services', os.path.join(SERVER, 'app', 'services')),
                       ('app.utils', os.path.join(SERVER, 'app', 'utils'))):
        if name not in sys.modules:
            package = types.ModuleType(name)
            package.__path__ = [path]
            sys.modules[name] = package
    from app.services import diagnostics, redaction, support_bundle
    return diagnostics, redaction, support_bundle


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors='replace')
        except (AttributeError, ValueError):
            pass
    parser = argparse.ArgumentParser(prog='support_bundle.py', description=__doc__.split('\n\n')[0])
    parser.add_argument('--dir', default='.', help='the experiment directory (default: the current one)')
    parser.add_argument('--out', metavar='FILE', help='where to write the zip (default: in the current directory)')
    parser.add_argument('--print', dest='print_only', action='store_true',
                        help='only print the diagnostics; write no file')
    args = parser.parse_args(argv)

    directory = os.path.abspath(args.dir)
    if not os.path.isdir(directory):
        print(f'{directory} is not a directory.', file=sys.stderr)
        return 2
    diagnostics, _redaction, support_bundle = _load()
    log_file = os.path.join(directory, 'server.log')

    if args.print_only:
        # What is printed gets pasted into a message: cleaned as the bundle is.
        scrubber = support_bundle.scrubber_for(directory)
        report = diagnostics.build(directory, live=False, scrub=scrubber.text)
        report['items'] = [i for i in report['items'] if i['id'] != 'log'] + \
            [diagnostics.check_log(scrubber.text, path=log_file)]
        print(scrubber.text(diagnostics.as_text(report)))
        return 0

    out = os.path.abspath(args.out or support_bundle.file_name(os.path.basename(directory)))
    # The checks read conf/ and data/ relative to the experiment.
    started_in = os.getcwd()
    os.chdir(directory)
    try:
        # The diagnostics are made inside build(), once the secrets are known.
        with open(out, 'wb') as f:
            manifest = support_bundle.build(f, directory='.', live=False, log_file=log_file)
    finally:
        os.chdir(started_in)
    print(f'Support bundle written: {out}')
    print(f"  {len(manifest['settings_files'])} settings files, cleaned of passwords and tokens")
    for entry in manifest['left_out']:
        print(f"  left out: {entry['file']} ({entry['why']})")
    print('It holds no run data and no accounts. README.txt inside says what it does hold.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
