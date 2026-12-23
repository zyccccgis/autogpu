"""Local ext4 image service. Only this process mounts filesystems on the node."""
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import socket
import socketserver
import subprocess

ROOT = Path('/var/lib/autogpu-disks')
SOCKET = '/run/autogpu-storage/control.sock'
ID = r'autogpu-[0-9a-f]{32}'
NAME = r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,47}'
GIB = 1 << 30
MAX_GIB = 16384


def workspace(disk):
    return str(ROOT / disk / 'mnt' / 'workspace')


def request(action, **params):
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(35)
        client.connect(SOCKET)
        client.sendall(json.dumps(dict(action=action, **params)).encode()+b'\n')
        with client.makefile('rb') as stream:
            result = json.loads(stream.readline(262144))
    if 'error' in result:
        raise ValueError(result['error'])
    return result


def run(*args):
    return subprocess.run(args, capture_output=True, text=True, check=True, timeout=25).stdout.strip()


def valid_size(size):
    return type(size) is int and 1 <= size <= MAX_GIB


def save(directory, meta):
    tmp = directory / 'metadata.tmp'
    tmp.write_text(json.dumps(meta))
    tmp.replace(directory / 'metadata.json')


def mount(directory):
    image, target = directory / 'disk.img', directory / 'mnt'
    if not target.is_mount():
        run('mount', '-t', 'ext4', '-o', 'loop,nodev,nosuid', image, target)
    # The Docker bind source exists only inside the mounted filesystem.
    return target


def inventory():
    disks = []
    outstanding = 0
    for directory in ROOT.iterdir():
        if not re.fullmatch(ID, directory.name):
            continue
        # An interrupted create/delete must not prevent healthy disks reporting.
        if not (directory / 'metadata.json').is_file() or not (directory / 'disk.img').is_file():
            continue
        meta = json.loads((directory / 'metadata.json').read_text())
        image = (directory / 'disk.img').stat()
        if image.st_size > meta['capacityGiB'] * GIB:
            meta['pendingGiB'] = image.st_size // GIB
        outstanding += max(0, image.st_size - image.st_blocks * 512)
        target = directory / 'mnt'
        if target.is_mount():
            stats = os.statvfs(target)
            meta['usedBytes'] = (stats.f_blocks - stats.f_bfree) * stats.f_frsize
            meta['totalBytes'] = stats.f_blocks * stats.f_frsize
        disks.append(meta)
    stats = os.statvfs(ROOT)
    # Leave at least one GiB for the host and count unwritten sparse extents.
    available = (stats.f_bavail * stats.f_frsize - outstanding) // GIB - 1
    return dict(disks=disks, availableGiB=max(0, available))


def check_space(size):
    info = inventory()
    if size > info['availableGiB']:
        raise ValueError('节点可分配空间不足')
    return info['disks']


def discard(directory):
    target = directory / 'mnt'
    if target.is_mount():
        run('umount', target)
    target.rmdir()
    for name in ('disk.img', 'metadata.tmp', 'metadata.json'):
        (directory / name).unlink(missing_ok=True)
    directory.rmdir()


def create(name, size):
    if not isinstance(name, str) or not re.fullmatch(NAME, name) or not valid_size(size):
        raise ValueError('数据盘参数无效')
    disks = check_space(size)
    if len(disks) >= 512 or any(d['name'] == name for d in disks):
        raise ValueError('数据盘重名或数量超限')
    disk = 'autogpu-' + secrets.token_hex(16)
    directory = ROOT / disk
    directory.mkdir(mode=0o700)
    (directory / 'mnt').mkdir()
    try:
        image = directory / 'disk.img'
        with image.open('xb') as stream:
            stream.truncate(size * GIB)
        run('mkfs.ext4', '-q', '-b', '4096', '-m', '0', '-i', '65536', image)
        (mount(directory) / 'workspace').mkdir(mode=0o755)
        save(directory, dict(id=disk, name=name, capacityGiB=size))
    except Exception:
        discard(directory)
        raise
    return dict(id=disk)


def grow(directory, size):
    meta = json.loads((directory / 'metadata.json').read_text())
    image = directory / 'disk.img'
    current_bytes = image.stat().st_size
    if not valid_size(size) or size <= meta['capacityGiB'] or size * GIB < current_bytes:
        raise ValueError('新容量必须大于原容量，不能缩容')
    check_space(size - current_bytes // GIB)
    target = mount(directory)
    device = run('findmnt', '-n', '-o', 'SOURCE', '-M', target)
    if not re.fullmatch(r'/dev/loop[0-9]+', device) or not run('losetup', '-j', image).startswith(device+':'):
        raise ValueError('数据盘挂载设备不匹配')
    # Never roll back the image length after a partial resize. Retrying the
    # same target completes the operation without truncating live data.
    if size * GIB > current_bytes:
        with image.open('r+b') as stream:
            stream.truncate(size * GIB)
    run('losetup', '-c', device)
    run('resize2fs', device)
    meta['capacityGiB'] = size
    save(directory, meta)


def handle(req):
    action = req.get('action')
    if action == 'list':
        return inventory()
    if action == 'create':
        return create(req.get('name'), req.get('capacityGiB'))
    disk = req.get('disk')
    if not isinstance(disk, str) or not re.fullmatch(ID, disk):
        raise ValueError('数据盘编号无效')
    directory = ROOT / disk
    if not (directory / 'metadata.json').is_file():
        raise ValueError('数据盘不存在')
    if action == 'ensure':
        mount(directory)
        if not Path(workspace(disk)).is_dir():
            raise ValueError('数据盘挂载失败')
    elif action == 'grow':
        grow(directory, req.get('capacityGiB'))
    elif action == 'delete':
        discard(directory)
    else:
        raise ValueError('存储操作无效')
    return {}


class Handler(socketserver.StreamRequestHandler):
    timeout = 5

    def handle(self):
        try:
            result = handle(json.loads(self.rfile.readline(1024)))
        except ValueError as exc:
            result = dict(error=str(exc))
        except Exception as exc:
            print('Storage operation failed:', exc, flush=True)
            result = dict(error='数据盘操作失败，请检查节点存储服务日志')
        self.wfile.write(json.dumps(result).encode()+b'\n')


if __name__ == '__main__':
    os.umask(0o077)
    ROOT.mkdir(mode=0o700, exist_ok=True)
    with (ROOT / '.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        Path(SOCKET).unlink(missing_ok=True)
        # Restore detached disks too, so their usage is visible after reboot.
        for directory in ROOT.iterdir():
            if re.fullmatch(ID, directory.name) and (directory / 'metadata.json').is_file():
                try:
                    mount(directory)
                except (OSError, subprocess.SubprocessError) as exc:
                    print('Could not mount', directory.name, exc, flush=True)
        with socketserver.UnixStreamServer(SOCKET, Handler) as server:
            os.chmod(SOCKET, 0o660)
            server.serve_forever()
