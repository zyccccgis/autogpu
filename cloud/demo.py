"""Synthetic hosts. This module never runs SSH or Docker commands."""
import math
import random
import secrets


def create(data, req):
    if not any(g['id'] == req['gpu'] for g in data['gpus']):
        raise ValueError('找不到指定显卡')
    for c in data['containers']:
        if c['gpu'] == req['gpu']:
            raise ValueError('该 GPU 已分配')
        if c['name'] == req['name']:
            raise ValueError('容器名称已占用')
    data['containers'].append(dict(id=secrets.token_hex(32), state='running', image='autogpu-ssh:1',
                                   name=req['name'], gpu=req['gpu']))


def change(data, req):
    if req['action'] == 'create':
        create(data, req)
    elif req['action'] != 'inspect':
        target = next(c for c in data['containers'] if c['id'] == req['id'])
        expected = 'exited' if req['action'] in ('start', 'rm') else 'running'
        if target['state'] != expected:
            raise ValueError('当前状态不支持此操作')
        if req['action'] == 'rm':
            data['containers'].remove(target)
        elif req['action'] != 'reset':
            target['state'] = 'exited' if req['action'] == 'stop' else 'running'
    return data


def node(index, model='RTX 4090', count=1, names=()):
    data = {'gpus': [], 'containers': []}
    for i in range(count):
        uid = f'GPU-DEMO-{index}-{i}'
        data['gpus'].append(dict(id=uid, name='NVIDIA '+model, total=24576, util=0, used=0, temp=31, power=23))
        if i < len(names):
            create(data, dict(name=names[i], gpu=uid))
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
