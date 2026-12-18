"""Forced SSH command for the data-plane key. Never read commands from stdin."""
import json
import os
import re
import subprocess
import sys

# Run inside the selected container's network namespace as its ordinary user.
# Both endpoints are fixed. No guest-supplied shell command or destination.
CONNECT = '''
import os, select, socket, sys
with socket.create_connection(('127.0.0.1',22),5) as ssh:
    ssh.settimeout(None)
    while True:
        ready, _, _ = select.select([0,ssh], [], [])
        if 0 in ready:
            data=os.read(0,65536)
            if not data: break
            ssh.sendall(data)
        if ssh in ready:
            data=ssh.recv(65536)
            if not data: break
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()
'''


def target(command):
    if not re.fullmatch(r'connect [0-9a-f]{64}', command):
        raise ValueError('invalid destination')
    cid = command.split()[1]
    info, = json.loads(subprocess.check_output(
        ['/usr/bin/docker', 'inspect', '--type', 'container', cid], timeout=6))
    if (info['Id'] != cid or info['Config']['Labels'].get('io.autogpu.managed') != '1'
            or info['Config']['Image'] != 'autogpu-ssh:1' or info['State']['Status'] != 'running'
            or info['HostConfig']['NetworkMode'] not in ('bridge', 'default')):
        raise ValueError('not a running managed instance')
    return cid


if __name__ == '__main__':
    try:
        cid = target(os.environ.get('SSH_ORIGINAL_COMMAND', ''))
    except (ValueError, TypeError, KeyError, AttributeError, OSError, subprocess.SubprocessError):
        sys.exit(1)
    os.execl('/usr/bin/docker', 'docker', 'exec', '-i', '--user', 'gpu', cid,
             '/usr/bin/python3', '-I', '-S', '-c', CONNECT)
