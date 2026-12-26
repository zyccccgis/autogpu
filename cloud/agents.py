"""One-use enrollment and bounded, node-scoped tasks. Secrets never enter snapshots."""
import hashlib
import json
import re
import secrets
import threading
import time


TTL = 45
HEX = r'[a-f0-9]{64}'
DISK_ID = r'autogpu-[0-9a-f]{32}'
MAX_GIB = 16384
NAME = r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,47}'


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def require(ok):
    if not ok:
        raise ValueError('Agent 数据无效')


def snapshot(data):
    # No agent-supplied attributes can overwrite node identity or routing metadata.
    require(isinstance(data, dict))
    gpus, containers = data.get('gpus'), data.get('containers')
    require(isinstance(gpus, list) and 0 < len(gpus) <= 128)
    require(isinstance(containers, list) and len(containers) <= 512)
    result = {'gpus': [], 'containers': []}
    if data.get('releaseOnStop') is True:
        result['releaseOnStop'] = True
    if 'availableGiB' in data:
        require(type(data['availableGiB']) is int and 0 <= data['availableGiB'] <= 2**32)
        result['availableGiB'] = data['availableGiB']
    disk_ids = set()
    if 'disks' in data:
        require(isinstance(data['disks'], list) and len(data['disks']) <= 512)
        result['disks'] = []
        for disk in data['disks']:
            require(isinstance(disk, dict) and isinstance(disk.get('id'), str)
                    and re.fullmatch(DISK_ID, disk['id']) and isinstance(disk.get('name'), str)
                    and re.fullmatch(NAME, disk['name']))
            disk_ids.add(disk['id'])
            entry = dict(id=disk['id'], name=disk['name'])
            if 'capacityGiB' in disk:
                size = disk['capacityGiB']
                require(type(size) is int and 1 <= size <= MAX_GIB)
                entry['capacityGiB'] = size
                if 'pendingGiB' in disk:
                    pending = disk['pendingGiB']
                    require(type(pending) is int and size < pending <= MAX_GIB)
                    entry['pendingGiB'] = pending
                if 'usedBytes' in disk or 'totalBytes' in disk:
                    used, total = disk.get('usedBytes'), disk.get('totalBytes')
                    require(type(used) is int and type(total) is int and 0 <= used <= total <= MAX_GIB * 2**30)
                    entry.update(usedBytes=used, totalBytes=total)
            result['disks'].append(entry)
    for g in gpus:
        require(isinstance(g, dict) and re.fullmatch('GPU-[a-fA-F0-9-]{36}', str(g.get('id'))))
        require(isinstance(g.get('name'), str) and 0 < len(g['name']) <= 128)
        for field in ['util','used','total','temp','power']:
            v = g.get(field)
            require((field == 'power' and v is None) or (type(v) is int and -100 <= v <= 10**9))
        require(0 <= g['util'] <= 100 and g['total'] > 0 and g['used'] >= 0)
        result['gpus'].append({k:g.get(k) for k in ('id','name','total','used','temp','power','util')})
    for c in containers:
        require(isinstance(c, dict) and re.fullmatch(HEX, str(c.get('id'))))
        require(re.fullmatch(NAME, str(c.get('name',''))))
        require(isinstance(c.get('name'),str) and isinstance(c.get('id'),str))
        require(re.fullmatch('GPU-[a-fA-F0-9-]{36}', str(c.get('gpu'))))
        require(c.get('state') in ('running','created','paused','exited','dead','removing','restarting'))
        require(c.get('image') == 'autogpu-ssh:1')
        item = {k:c[k] for k in ('id','gpu','state','image','name')}
        if 'systemUsedBytes' in c:
            size = c['systemUsedBytes']
            require(type(size) is int and 0 <= size <= 2**53 - 1)
            item['systemUsedBytes'] = size
        if 'disk' in c:
            require(isinstance(c['disk'], str) and c['disk'] in disk_ids)
            item['disk'] = c['disk']
        result['containers'].append(item)
    for items in (result['gpus'], result['containers'], result.get('disks', [])):
        require(len({x['id'] for x in items}) == len(items))
    return result


class Agents:
    def __init__(self, control):
        self.app = control
        self.db = control.db
        self.cv = threading.Condition(control.lock)
        self.jobs = {}

    def invite(self, name, team):
        token = secrets.token_hex(32)
        expiry = int(time.time()) + 1800
        with self.cv:
            if self.db.execute('SELECT 1 FROM nodes WHERE name=?',(name,)).fetchone():
                raise ValueError('节点名称已存在')
            node = self.db.execute('INSERT INTO nodes(name,team,data,updated,error,invitation,expires) VALUES(?,?,?,?,?,?,?)',
                (name,team,'{"gpus":[],"containers":[]}',0,'等待注册',digest(token),expiry)).lastrowid
            self.app.log('invite',name)
            return dict(node=node, token=token, expires=expiry)

    def enroll(self, token, body):
        secret = body.get('secret')
        require(isinstance(secret,str) and re.fullmatch(HEX,secret) and secret != token)
        data = snapshot(body.get('data'))
        key, channel = digest(secret), digest(digest('ssh:'+secret))
        with self.cv:
            row = self.db.execute('SELECT id,name FROM nodes '
                'WHERE invitation=? AND expires>?',(digest(token),int(time.time()))).fetchone()
            if not row or self.db.execute('SELECT 1 FROM nodes WHERE credential=?',(key,)).fetchone():
                raise PermissionError()
            self.db.execute('UPDATE nodes SET credential=?,channel=?,invitation=NULL,expires=NULL WHERE id=?', (key,channel,row['id']))
            self.save(row['id'],data)
            self.app.log('enroll',row['name'])
        return {}

    def save(self, node, data):
        self.db.execute('UPDATE nodes SET updated=?, data=?, error="" WHERE id=?',
            (int(time.time()),json.dumps(data),node))

    def request(self, node, payload):
        # At most one delivery. Never automatically retry a destructive action.
        with self.cv:
            job = dict(id=secrets.token_hex(16), task=payload)
            self.jobs[node] = job
            self.cv.notify_all()
            try:
                if not self.cv.wait_for(lambda:'result' in job,timeout=55):
                    raise ValueError('Agent 操作超时，请检查实例状态后再操作')
                return job['result']
            finally:
                del self.jobs[node]
                self.cv.notify_all()

    def handle(self, path, token, body):
        if not re.fullmatch(HEX,token):
            raise PermissionError()
        if path == 'enroll':
            return self.enroll(token, body)
        with self.cv:
            key = digest(token)
            row = self.db.execute('SELECT id FROM nodes WHERE credential=?',(key,)).fetchone()
            if not row:
                raise PermissionError()
            node = row['id']
            job = self.jobs.get(node)
            if path == 'result':
                if not job or not job.get('sent') or job['id'] != body.get('id') or 'result' in job:
                    raise ValueError('任务已失效')
                if body.get('error'):
                    job['result'] = {'error':str(body['error'])[:300]}
                else:
                    data = snapshot(body.get('data'))
                    if job['task']['action'] in ('create','reset'):
                        password = body['data'].get('password')
                        require(isinstance(password,str) and re.fullmatch('[A-Za-z0-9_-]{24}',password))
                        data['password'] = password
                    job['result'] = data
                self.cv.notify_all()
                return {}
            require(path == 'poll')
            if not job or not job.get('sent'):
                last = self.db.execute('SELECT error,updated FROM nodes WHERE id=?',(node,)).fetchone()
                was_offline = last['error'] or time.time()-last['updated'] > TTL
                if body.get('error'):
                    self.db.execute('UPDATE nodes SET error=? WHERE id=?',('Agent 采集失败：'+str(body['error'])[:240],node))
                    self.app.sync_routes()
                    return {'retry': True}
                self.save(node,snapshot(body.get('data')))
                if was_offline:
                    self.app.sync_routes()
            def ready():
                current = self.jobs.get(node)
                return current and not current.get('sent')
            if self.cv.wait_for(ready,timeout=10):
                job = self.jobs[node]
                job['sent'] = True
                return dict(task=job['task'],id=job['id'])
            return {}
