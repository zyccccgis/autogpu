"""Run only inside a disposable Linux test environment with loop and ext4."""
import errno
import os
from pathlib import Path
import subprocess
import sys
import time

from unittest.mock import patch
from node.runtime import storage, remote
from node.runtime.node import validate
from cloud.agents import snapshot


def lab_run(*args):
    if args[0] == 'nvidia-smi':
        return 'GPU-' + 'e'*36 + ', NVIDIA Test, 0, 2, 8192, 35, 31'
    assert args[:2] in [('docker', 'volume'), ('docker', 'ps')]
    return ''


def command(**task):
    with patch.object(remote, 'run', lab_run):
        return snapshot(remote.apply(validate(task)))


assert sys.platform == 'linux' and not storage.ROOT.exists() and not Path(storage.SOCKET).exists()
os.mkdir(Path(storage.SOCKET).parent)
def start():
    proc = subprocess.Popen([sys.executable, '-I', storage.__file__])
    for _ in range(100):
        if Path(storage.SOCKET).is_socket():
            return proc
        time.sleep(.05)
    raise AssertionError('storage socket not ready')


proc = start()
request = storage.request
try:
    before = request('list')['availableGiB']
    disk = command(action='createDisk', name='training', capacityGiB=1)['disks'][0]['id']
    request('ensure', disk=disk)
    target = Path(storage.workspace(disk))
    (target / 'keep').write_text('checkpoint')
    with (target / 'full').open('wb') as stream:
        try:
            os.posix_fallocate(stream.fileno(), 0, 1100 * 1024**2)
        except OSError as err:
            assert err.errno == errno.ENOSPC
        else:
            raise AssertionError('write beyond quota was allowed')
        os.posix_fallocate(stream.fileno(), 0, 64 * 1024**2)
        os.fsync(stream.fileno())
        info = request('list')
        assert info['disks'][0]['usedBytes'] >= 64 * 1024**2, info
        assert info['availableGiB'] < before
        command(action='resizeDisk', disk=disk, capacityGiB=2)
        os.posix_fallocate(stream.fileno(), 0, 1100 * 1024**2)
        os.fsync(stream.fileno())
    info = request('list')['disks'][0]
    assert info['capacityGiB'] == 2 and info['totalBytes'] > storage.GIB
    try:
        request('grow', disk=disk, capacityGiB=1)
    except ValueError:
        pass
    else:
        raise AssertionError('shrink was allowed')
    proc.terminate()
    proc.wait()
    Path(storage.SOCKET).unlink()
    storage.run('umount',target.parent)
    proc = start()
    assert (target / 'keep').read_text() == 'checkpoint'
    command(action='deleteDisk',disk=disk)
    assert request('list')['disks'] == []
    print('ext4 hard limit, usage, live growth, shrink refusal, remount and cleanup passed')
finally:
    proc.terminate()
    proc.wait()
