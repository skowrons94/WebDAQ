"""Back up an experiment's records, and restore them, from a terminal.

    python scripts/backup.py create [--dir <experiment>] [--without-credentials] [--with-trends]
    python scripts/backup.py list [--dir <experiment>]
    python scripts/backup.py verify <archive>
    python scripts/backup.py restore <archive> <new directory>

An archive holds the run database, conf/, calib/ and the small record files
of every run (metadata.json, roi.json, current.txt ...). It does NOT hold the
raw data, and holds the trends (metrics.db, the built-in store of rates and
trends) only with --with-trends: they can be hundreds of megabytes. See
app/services/backup.py and doc/installation.md.

`create` works on the current directory unless --dir names another, and
writes to its backups/. `restore` unpacks only into a directory that does not
exist or is empty: it never overwrites an experiment. Copy the raw data into
its data/run<N>/ directories afterwards, and start the server there.

Uses no Flask app at all, so it is safe to run while the DAQ server is taking
data: it does not open the digitizers or the picoammeter, and the database is
copied with SQLite's own backup, consistent whatever is being written.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.utils.console import tolerant_output            # noqa: E402
tolerant_output()

from app.services import backup                          # noqa: E402


def _size(n: int) -> str:
    for unit in ('B', 'kB', 'MB', 'GB'):
        if n < 1024 or unit == 'GB':
            return f'{n:.0f} {unit}' if unit == 'B' else f'{n:.1f} {unit}'
        n /= 1024
    return ''


def _database(args):
    """The run database of the experiment: where the server would look."""
    if args.dir is None:
        # In the environment the server was started with, this is its database.
        named = backup.database_path(os.environ.get('DATABASE_URL'))
        if named:
            return named
    return os.path.join(args.dir or '.', backup.DATABASE_MEMBER)


def _summary(manifest) -> str:
    included = manifest.get('included') or {}
    def count(n, one, many):
        return f"{n} {one if n == 1 else many}"
    parts = ['the run database' if included.get('database') else 'NO run database',
             count(included.get('conf', 0), 'settings file', 'settings files'),
             count(included.get('calib', 0), 'calibration file', 'calibration files'),
             count(included.get('logbook', 0), 'logbook attachment', 'logbook attachments'),
             f"{count(included.get('run_files', 0), 'record file', 'record files')} of "
             f"{count(included.get('runs', 0), 'run', 'runs')}"]
    text = ', '.join(parts) + '; no raw data'
    if manifest.get('includes_trends'):
        text += '; with the trends (metrics.db)'
    if manifest.get('includes_credentials') is False:
        text += '; without the settings that hold passwords'
    return text


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog='backup.py', description=__doc__.split('\n\n')[0])
    sub = parser.add_subparsers(dest='command', required=True)
    create = sub.add_parser('create', help='write an archive of the experiment to its backups/')
    create.add_argument('--without-credentials', action='store_true',
                        help='leave out the settings files that hold a password or a token ('
                             + ', '.join(backup.CREDENTIAL_FILES) + ')')
    create.add_argument('--with-trends', action='store_true',
                        help='add the built-in store of rates and trends (metrics.db); it can be large')
    listing = sub.add_parser('list', help='show the archives of the experiment')
    for command in (create, listing):
        command.add_argument('--dir', metavar='DIRECTORY', default=None,
                             help="the experiment's working directory (default: the current one)")
    sub.add_parser('verify', help='check an archive against its checksums').add_argument('archive')
    restore = sub.add_parser('restore', help='unpack an archive as a new experiment directory')
    restore.add_argument('archive')
    restore.add_argument('directory', help='where to; it must not exist yet, or be empty')
    restore.add_argument('--without-attachments', action='store_true',
                         help="restore an automatic backup although some of the logbook's attachments, "
                              'which it keeps next to itself in backups/attachments/, are not there')
    args = parser.parse_args(argv)

    try:
        if args.command == 'create':
            directory = args.dir or '.'
            if not os.path.isdir(os.path.join(directory, 'conf')):
                raise backup.BackupError(
                    f'{os.path.abspath(directory)} does not look like an experiment (it has no '
                    f'conf/). Run this in the working directory, or name it with --dir.')
            made = backup.create(directory, database=_database(args),
                                 with_credentials=not args.without_credentials,
                                 with_trends=args.with_trends)
            path = os.path.join(backup.backups_dir(directory), made['name'])
            print(f"Written {path} ({_size(made['size'])})")
            print('  ' + _summary(made))
            if made['includes_credentials']:
                print('  It holds the passwords and tokens of conf/: keep it private.')
        elif args.command == 'list':
            found = backup.list_backups(args.dir or '.')
            if not found:
                print(f"No backups in {backup.backups_dir(args.dir or '.')}.")
            for b in found:
                note = '' if b['readable'] else '  (NOT READABLE)'
                if b['includes_credentials'] is False:
                    note += '  (without credentials)'
                if b.get('includes_trends'):
                    note += '  (with trends)'
                print(f"{b['name']:<40} {b['kind']:<7} {_size(b['size']):>10}{note}")
        elif args.command == 'verify':
            manifest = backup.verify(args.archive)
            print(f"{args.archive} is intact: {len(manifest['files'])} files match their checksums.")
            outside = manifest.get('attachments_outside') or {}
            if outside:
                print(f"  {len(outside)} logbook attachments are kept next to it, in "
                      f"{os.path.join(os.path.dirname(os.path.abspath(args.archive)), backup.ATTACHMENT_STORE)}, "
                      f"and match their checksums too. Keep that folder with the archive.")
            print(f"  Experiment {manifest.get('experiment')!r}, made {manifest.get('created')} "
                  f"by WebDAQ {manifest.get('webdaq_version')}")
            print('  ' + _summary(manifest))
        elif args.command == 'restore':
            done = backup.restore(args.archive, args.directory,
                                  without_attachments=args.without_attachments)
            manifest = done['manifest']
            print(f"Restored {done['files']} files to {done['directory']}")
            print('  ' + _summary(manifest))
            if manifest.get('includes_credentials') is False:
                print('  The logbook and notification settings were not in the archive: set them '
                      'again under Settings.')
            if done.get('attachments_missing'):
                print(f"  NOT restored: {len(done['attachments_missing'])} logbook attachments that were "
                      f"not next to the archive. Their entries are there and name them.")
            print('  The raw data are not part of a backup: copy them into data/run<N>/ there.')
            print(f"  Then start the server in that directory.")
    except backup.BackupError as e:
        print(f'✗ {e}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
