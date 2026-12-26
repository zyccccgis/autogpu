"""Docker and GPU operations for the node agent. Uses only Python's standard library on the GPU host."""
import csv
import fcntl
import json
import os
import re
import secrets
import subprocess

if __package__:
    from . import storage
else:
    import storage

IMAGE = 'autogpu-ssh:1'
LABEL = 'io.autogpu.'
DISK_ID = storage.ID
NAME = storage.NAME


def run(*args, stdin=None, timeout=25):
    result = subprocess.run(args, input=stdin, capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(result.stderr.strip()[:500] or f'{args[0]} 执行失败')
    return result.stdout.strip()


def list_disks():
    names = run('docker', 'volume', 'ls', '-q', '--filter', 'label='+LABEL+'disk').split()
    names = [name for name in names if re.fullmatch(DISK_ID, name)]
    if not names:
        return []
    disks = []
    for volume in json.loads(run('docker', 'volume', 'inspect', *names)):
        name = (volume.get('Labels') or {}).get(LABEL+'disk', '')
        # Never accept arbitrary paths, driver options or unrelated Docker volumes.
        if (volume['Name'] in names and volume['Driver'] == 'local' and not volume.get('Options')
                and re.fullmatch(NAME, name)):
            disks.append(dict(id=volume['Name'], name=name))
    return sorted(disks, key=lambda disk: disk['name'])


def inspect_containers(ids):
    # SizeRw counts the writable layer, excluding the image and mounted disks.
    command = ('docker', 'inspect', '--type', 'container')
    try:
        return json.loads(run(*command, '--size', *ids, timeout=5))
    except (RuntimeError, subprocess.TimeoutExpired):
        # A slow filesystem scan must not prevent the node from reporting.
        return json.loads(run(*command, *ids))


def snapshot():
    fields = 'uuid,name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw'
    raw = run('nvidia-smi', '--query-gpu=' + fields, '--format=csv,noheader,nounits')
    gpus = []
    for uid, name, util, used, total, temp, power in csv.reader(raw.splitlines(), skipinitialspace=True):
        gpus.append(dict(id=uid, name=name, util=int(util), used=int(used), total=int(total),
                         temp=int(temp), power=round(float(power)) if power[:1].isdigit() else None))
    if not gpus:
        raise RuntimeError('没有发现 NVIDIA GPU')
    # Older Docker volumes remain usable but never claim to have a quota.
    info = storage.request('list') if os.path.exists(storage.SOCKET) else dict(disks=[], availableGiB=0)
    disks = list_disks() + info['disks']
    sources = {storage.workspace(d['id']): d['id'] for d in info['disks']}
    disk_ids = {d['id'] for d in disks}
    ids = run('docker', 'ps', '-aq', '--no-trunc', '--filter', 'label=' + LABEL + 'managed=1').split()
    containers = []
    if ids:
        for c in inspect_containers(ids):
            labels = c['Config']['Labels']
            item = dict(id=c['Id'], name=c['Name'].lstrip('/'), gpu=labels[LABEL+'gpu'],
                        image=c['Config']['Image'], state=c['State']['Status'])
            size = c.get('SizeRw')
            if type(size) is int and 0 <= size <= 2**53 - 1:
                item['systemUsedBytes'] = size
            for mount in c.get('Mounts', []):
                if mount['Destination'] != '/workspace':
                    continue
                if mount.get('Type') == 'bind':
                    source = mount['Source']
                    if source not in sources:
                        raise ValueError('数据盘服务不可用或挂载异常')
                    item['disk'] = sources[source]
                elif mount.get('Name') in disk_ids:
                    item['disk'] = mount['Name']
            containers.append(item)
    return dict(gpus=gpus, containers=containers, disks=disks, releaseOnStop=True, availableGiB=info['availableGiB'])


def create_disk(data, name, size):
    if any(d['name'] == name for d in data['disks']):
        raise ValueError('该节点已有同名数据盘，请选择已有盘或换一个名称')
    if len(data['disks']) >= 512:
        raise ValueError('节点数据盘数量已达上限')
    if not storage.valid_size(size) or size > data['availableGiB']:
        raise ValueError('容量无效或节点可分配空间不足')
    return storage.request('create', name=name, capacityGiB=size)['id']


def lookup(data, disk):
    item = next((d for d in data['disks'] if d['id'] == disk), None)
    if not item:
        raise ValueError('该节点没有此数据盘')
    return item


def check_disk(data, disk):
    lookup(data, disk)
    if any(c.get('disk') == disk for c in data['containers']):
        raise ValueError('数据盘已绑定容器，关机后仍保留绑定')


def check_gpu(data, gpu, exclude=None):
    if gpu not in {g['id'] for g in data['gpus']}:
        raise ValueError('找不到指定显卡，请检查节点上的 GPU')
    for c in data['containers']:
        if c['gpu'] == gpu and c['id'] != exclude and c['state'] not in ('exited', 'created'):
            raise ValueError(f"显卡正由 {c['name']} 占用，请先关机释放显卡")


def check_create(data, request):
    check_gpu(data, request['gpu'])
    if len(data['containers']) >= 512:
        raise ValueError('节点容器数量已达上限')
    for c in data['containers']:
        if c['name'] == request['name']:
            raise ValueError('容器名称已占用')
    if 'disk' in request:
        check_disk(data, request['disk'])


def check_action(data, request):
    target = next((c for c in data['containers'] if c['id'] == request['id']), None)
    if not target:
        raise ValueError('找不到受管容器')
    allowed = {'reset': ('running',), 'stop': ('running',), 'restart': ('running',), 'start': ('created', 'exited'),
               'rm': ('created', 'exited', 'dead')}
    if target['state'] not in allowed.get(request['action'], ()):
        raise ValueError('当前状态不支持此操作')
    if request['action'] in ('start', 'restart'):
        check_gpu(data, target['gpu'], target['id'])
    return target


def setup_ssh_directory(cid):
    # Keep HOME intact and leave remote commands and SFTP sessions alone.
    profile = '''if [ -n "$SSH_TTY" ] && [ -d /workspace ]; then
    cd /workspace
fi
'''
    run('docker', 'exec', '-i', '--user', '0', cid, '/bin/sh', '-c',
        'file=/etc/profile.d/autogpu-workspace.sh; if [ ! -e "$file" ]; then set -C; cat > "$file"; fi',
        stdin=profile)


def apply(request):
    data = snapshot()
    action = request['action']
    if action == 'inspect':
        return data
    if action == 'createDisk':
        create_disk(data, request['name'], request['capacityGiB'])
        return snapshot()
    if action == 'resizeDisk':
        disk = lookup(data, request['disk'])
        if 'capacityGiB' not in disk or request['capacityGiB'] <= disk['capacityGiB']:
            raise ValueError('仅限额盘支持扩容，且新容量必须大于原容量')
        storage.request('grow', disk=disk['id'], capacityGiB=request['capacityGiB'])
        return snapshot()
    if action == 'deleteDisk':
        check_disk(data, request['disk'])
        if 'capacityGiB' in lookup(data, request['disk']):
            storage.request('delete', disk=request['disk'])
        else:
            run('docker', 'volume', 'rm', request['disk'])
        return snapshot()
    if action == 'create':
        check_create(data, request)
        disk = request.get('disk')
        mount = []
        if 'newDisk' in request:
            disk = create_disk(data, request['newDisk'], request['capacityGiB'])
        if disk:
            if 'newDisk' in request or 'capacityGiB' in lookup(data, disk):
                storage.request('ensure', disk=disk)
                mount = ['--mount', f'type=bind,source={storage.workspace(disk)},target=/workspace']
            else:
                mount = ['--mount', f'type=volume,source={disk},target=/workspace,volume-nocopy']
        cid = run('docker', 'run', '--detach', '--pull=never', '--name', request['name'],
            '--label', LABEL+'managed=1', '--label', LABEL+'gpu='+request['gpu'], '--gpus', 'device='+request['gpu'],
            '--cpus=4', '--memory=16g', '--pids-limit=1024', '--shm-size=2g',
            '--security-opt=no-new-privileges', *mount, IMAGE)
        if disk:
            # Only the mount root. Preserve permissions on all user files.
            run('docker', 'exec', '--user', '0', cid, 'chown', 'gpu:gpu', '/workspace')
            setup_ssh_directory(cid)
    else:
        target = check_action(data, request)
        cid = target['id']
        if action in ('start', 'restart') and target.get('disk'):
            if 'capacityGiB' in lookup(data, target['disk']):
                storage.request('ensure', disk=target['disk'])
        if action != 'reset':
            run('docker', action, cid)
        if action in ('start', 'restart') and target.get('disk'):
            setup_ssh_directory(cid)
    if action in ('create', 'reset'):
        # Keep the plaintext out of Docker metadata, command arguments and logs.
        password = secrets.token_urlsafe(18)
        try:
            run('docker', 'exec', '-i', '--user', '0', cid, '/usr/sbin/chpasswd',
                stdin='gpu:' + password + '\n')
            run('docker', 'exec', cid, 'python3', '-c', WAIT_SSH)
        except Exception:
            raise RuntimeError('SSH 初始化未完成，请刷新检查容器，启动后重置密码') from None
        return dict(snapshot(), password=password)
    return snapshot()


WAIT_SSH = '''
import socket, time
for _ in range(40):
    try:
        with socket.create_connection(('127.0.0.1', 22), timeout=1) as conn:
            if conn.recv(64).startswith(b'SSH-'):
                break
    except OSError:
        pass
    time.sleep(0.25)
else:
    raise RuntimeError('sshd not ready')
'''


def main(request):
    try:
        with open(os.path.expanduser('~/.autogpu.lock'), 'a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            print(json.dumps(apply(request)))
    except Exception as error:
        print(json.dumps({'error': str(error)[:500]}))
