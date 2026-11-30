"""Send your own readings to WebDAQ, from any computer.

A slow-control script (a pressure gauge, a thermometer, a power supply) can
have its values on the Stats page, in the alerts and in each run's stats.csv
without a Graphite server: it sends them to WebDAQ, which keeps them.

    WEBDAQ_TOKEN=wdq_...  python send_values.py http://daq-pc:5001

The script identifies itself with an API token, not with a person's
password. Make one under Settings -> My account -> API tokens (role:
operator, since sending values changes something), or from a terminal on the
DAQ computer:

    python server/scripts/users.py token create <account> "slow control" --role operator

The token is shown once; give it to the script in the WEBDAQ_TOKEN variable
(or in a file only the script's account can read) and never write it into
the script itself. Taking the token away again (Settings, or `token revoke`)
stops the script without touching anybody's password. See doc/api.md.

Uses only Python's standard library. Edit read_values() for your instruments.

A value has a name made of dotted words (letters, digits, _ and -), e.g.
"lab.vacuum.target_chamber". Choose a first word of your own ("lab", the name
of the set-up): on the Stats page, Add metric shows them as a tree.
"""
import json
import os
import random
import sys
import time
import urllib.error
import urllib.request


def read_values():
    """The readings to send now: {name: number}. Replace with your own."""
    return {
        'lab.vacuum.target_chamber': 2.5e-6 * (1 + random.uniform(-0.05, 0.05)),
        'lab.cooling.water_flow': 3.4 + random.uniform(-0.1, 0.1),
    }


def post(url, body, token):
    headers = {'Content-Type': 'application/json', 'Authorization': f'Bearer {token}'}
    request = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers, method='POST')
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read().decode())


def main():
    token = os.environ.get('WEBDAQ_TOKEN', '').strip()
    if len(sys.argv) < 2 or not token:
        print(__doc__)
        return 2
    server = sys.argv[1].rstrip('/')

    while True:
        metrics = [{'name': name, 'value': value} for name, value in read_values().items()]
        try:
            answer = post(f'{server}/metrics/push', {'metrics': metrics}, token)
            if answer.get('rejected'):
                print('not taken:', answer['rejected'])
        except urllib.error.HTTPError as e:
            said = e.read().decode('utf-8', 'replace')[:300]
            if e.code in (401, 403):
                # The token was revoked, has expired, only reads, or its
                # account lost the operator role: nothing a retry can fix.
                print(f'WebDAQ does not accept this token ({e.code}): {said}')
                return 1
            if e.code == 429:
                # Too many refused requests from this address: wait as told.
                time.sleep(int(e.headers.get('Retry-After') or 60))
            else:
                print(f'WebDAQ answered {e.code}: {said}')
        except OSError as e:
            # The DAQ computer is off or restarting: keep measuring, try again.
            print(f'WebDAQ did not answer: {e}')
        time.sleep(5)


# On the DAQ computer itself no token is needed: write Graphite lines to the
# port shown in Settings -> Monitoring (2003 unless it was changed).
#
#     import socket, time
#     with socket.create_connection(('127.0.0.1', 2003), timeout=2) as s:
#         s.sendall(f'lab.vacuum.target_chamber 2.5e-6 {int(time.time())}\n'.encode())

if __name__ == '__main__':
    sys.exit(main())
