"""Send your own readings to WebDAQ, from any computer.

A slow-control script (a pressure gauge, a thermometer, a power supply) can
have its values on the Stats page, in the alerts and in each run's stats.csv
without a Graphite server: it sends them to WebDAQ, which keeps them.

    python send_values.py http://daq-pc:5001 operator-name

Uses only Python's standard library. Edit read_values() for your instruments.

A value has a name made of dotted words (letters, digits, _ and -), e.g.
"lab.vacuum.target_chamber". Choose a first word of your own ("lab", the name
of the set-up): on the Stats page, Add metric shows them as a tree.
"""
import getpass
import json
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


def post(url, body, token=None):
    headers = {'Content-Type': 'application/json'}
    if token:
        headers['Authorization'] = f'Bearer {token}'
    request = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers, method='POST')
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read().decode())


def log_in(server, username, password):
    return post(f'{server}/login', {'username': username, 'password': password})['token']


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    server, username = sys.argv[1].rstrip('/'), sys.argv[2]
    # An account with the operator role; make one for the script in
    # Settings -> Accounts rather than using a person's.
    password = getpass.getpass(f'Password of {username}: ')
    token = log_in(server, username, password)

    while True:
        metrics = [{'name': name, 'value': value} for name, value in read_values().items()]
        try:
            answer = post(f'{server}/metrics/push', {'metrics': metrics}, token)
            if answer.get('rejected'):
                print('not taken:', answer['rejected'])
        except urllib.error.HTTPError as e:
            if e.code == 401:
                # The session ended (they last a limited time): log in again.
                token = log_in(server, username, password)
            else:
                print(f'WebDAQ answered {e.code}: {e.read().decode()[:200]}')
        except OSError as e:
            # The DAQ computer is off or restarting: keep measuring, try again.
            print(f'WebDAQ did not answer: {e}')
        time.sleep(5)


# On the DAQ computer itself no login is needed: write Graphite lines to the
# port shown in Settings -> Monitoring (2003 unless it was changed).
#
#     import socket, time
#     with socket.create_connection(('127.0.0.1', 2003), timeout=2) as s:
#         s.sendall(f'lab.vacuum.target_chamber 2.5e-6 {int(time.time())}\n'.encode())

if __name__ == '__main__':
    sys.exit(main())
