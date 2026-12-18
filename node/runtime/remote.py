"""Docker and GPU operations for the node agent and SSH transports. Uses only Python's standard library on the GPU host."""
import csv
import fcntl
import json
import os
import subprocess
import secrets

IMAGE = 'autogpu-ssh:1'
LABEL = 'io.autogpu.'


def run(*args, stdin=None):
    result = subprocess.run(args, input=stdin, capture_output=True, text=True, timeout=25)
    if result.returncode:
        raise RuntimeError(result.stderr.strip()[:500] or f'{args[0]} 执行失败')
    return result.stdout.strip()


def snapshot():
    fields = 'uuid,name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw'
    raw = run('nvidia-smi', '--query-gpu=' + fields, '--format=csv,noheader,nounits')
    gpus = []
    for uid, name, util, used, total, temp, power in csv.reader(raw.splitlines(), skipinitialspace=True):
        gpus.append(dict(id=uid, name=name, util=int(util), used=int(used), total=int(total),
                         temp=int(temp), power=round(float(power)) if power[:1].isdigit() else None))
    if not gpus:
        raise RuntimeError('没有发现 NVIDIA GPU')
    ids = run('docker', 'ps', '-aq', '--filter', 'label=' + LABEL + 'managed=1').split()
    containers = []
    if ids:
        for c in json.loads(run('docker', 'inspect', '--type', 'container', *ids)):
            labels = c['Config']['Labels']
            containers.append(dict(id=c['Id'], name=c['Name'].lstrip('/'), gpu=labels[LABEL+'gpu'],
                                   image=c['Config']['Image'], port=int(labels[LABEL+'port']),
                                   state=c['State']['Status'], host=labels[LABEL+'host'],
                                   internal=labels.get(LABEL+'internal') == '1'))
    return dict(gpus=gpus, containers=containers)


def check_create(data, request):
    if request['gpu'] not in {g['id'] for g in data['gpus']}:
        raise ValueError('找不到指定显卡，请刷新后重试')
    for c in data['containers']:
        if c['gpu'] == request['gpu']:
            raise ValueError('该 GPU 已分配，停止的容器也保留显卡')
        if c['port'] == request['port'] or c['name'] == request['name']:
            raise ValueError('容器名称或 SSH 端口已占用')


def check_action(data, request):
    target = next((c for c in data['containers'] if c['id'] == request['id']), None)
    if not target:
        raise ValueError('找不到受管容器')
    allowed = {'reset': ('running',), 'stop': ('running',), 'restart': ('running',), 'start': ('created', 'exited'),
               'rm': ('created', 'exited', 'dead')}
    if target['state'] not in allowed.get(request['action'], ()):
        raise ValueError('当前状态不支持此操作')
    return target


def apply(request):
    data = snapshot()
    action = request['action']
    if action == 'inspect':
        return data
    if action == 'create':
        check_create(data, request)
        labels = []
        for key in ('gpu', 'port', 'host'):
            labels += ['--label', LABEL + key + '=' + str(request[key])]
        if request.get('internal'):
            labels += ['--label', LABEL+'internal=1']
        else:
            labels += ['--publish', f"{request['host']}:{request['port']}:22"]
        cid = run('docker', 'run', '--detach', '--pull=never', '--name', request['name'],
            '--label', LABEL+'managed=1', *labels, '--gpus', 'device='+request['gpu'],
            '--cpus=4', '--memory=16g', '--pids-limit=1024', '--shm-size=2g',
            '--security-opt=no-new-privileges', IMAGE)
    else:
        target = check_action(data, request)
        cid = target['id']
        if action != 'reset':
            run('docker', action, cid)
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
