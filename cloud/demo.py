"""Synthetic hosts. This module never runs SSH or Docker commands."""
import math
import random
import secrets
from node.runtime.remote import check_create, check_action, IMAGE


def create(data, req):
    check_create(data, req)
    data['containers'].append(dict(id=secrets.token_hex(12), state='running', image=IMAGE,
        **{k: req[k] for k in ('name', 'gpu', 'host', 'port')}))


def change(data, req):
    if req['action'] == 'create':
        create(data, req)
    elif req['action'] != 'inspect':
        target = check_action(data, req)
        if req['action'] == 'rm':
            data['containers'].remove(target)
        elif req['action'] != 'reset':
            target['state'] = 'exited' if req['action'] == 'stop' else 'running'
    return data


def node(index, host, model='RTX 4090', count=1, names=()):
    data = {'gpus': [], 'containers': []}
    for i in range(count):
        uid = f'GPU-DEMO-{index}-{i}'
        data['gpus'].append(dict(id=uid, name='NVIDIA '+model, total=24576, util=0, used=0, temp=31, power=23))
        if i < len(names):
            create(data, dict(name=names[i], gpu=uid, port=22001+i, host=host))
    return data


def tick(data, ts):
    for g in data['gpus']:
        rng = random.Random(f"{g['id']}-{ts//15}")
        active = any(c['state']=='running' and c['gpu']==g['id'] for c in data['containers'])
        t = ts / 170
        load = 71 + 13*math.sin(t) + 9*math.cos(t*2.9) + 6*math.sin(t*4.4)
        util = min(100, round(load + rng.uniform(-13, 13))) if active else 0
        mem = 57 + 7*math.cos(t*.75) + 5*math.sin(t*1.7) + rng.uniform(-5, 5)
        g.update(util=util, used=round(g['total']*mem/100) if active else 12,
                 power=round(22+util*3.4), temp=round(31+util*.44))
