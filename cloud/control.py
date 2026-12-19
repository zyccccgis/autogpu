import os
import json
import re
import sqlite3
import secrets
import threading
import time

from . import demo
from .agents import Agents, TTL as AGENT_TTL
from .gateway import PORTS

ACTIONS = dict(invite='创建注册令牌', enroll='节点注册', revoke='吊销节点', remove='移除节点',
               publish='开启公网 SSH', unpublish='关闭公网 SSH', reset='重置 SSH 密码',
               create='创建容器', stop='停止容器', start='启动容器', restart='重启容器', rm='删除容器')
COMMAND_FIELDS = {
    'refresh': set(), 'invite': {'name', 'team'}, 'create': {'node', 'name', 'gpu', 'public'},
    'remove': {'node'}, 'revoke': {'node'}, 'rm': {'node', 'id', 'confirm'},
    **{action: {'node', 'id'} for action in ('reset','stop','start','restart','publish','unpublish')},
}


def valid(value, pattern, msg):
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError(msg)
    return value


def summary(nodes):
    cards = [g for n in nodes if not n['error'] for g in n['gpus']]
    if not cards:
        return None, None
    return (round(sum(g['util'] for g in cards)/len(cards)),
            round(100*sum(g['used'] for g in cards)/max(1, sum(g['total'] for g in cards))))


class Control:
    def __init__(self, path, *, gateway_host=None, routes=None, demo_mode=False):
        if not demo_mode and not gateway_host:
            raise ValueError('请配置公网 SSH 网关')
        self.demo = demo_mode
        self.gateway_host = 'connect.example.org' if self.demo else gateway_host
        self.routes = None if self.demo else routes
        self.lock = threading.RLock()
        self.work = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS nodes(id INTEGER PRIMARY KEY AUTOINCREMENT,name TEXT UNIQUE,
                team TEXT NOT NULL, data TEXT, updated INTEGER, error TEXT,
                invitation TEXT UNIQUE, expires INTEGER, credential TEXT UNIQUE, channel TEXT UNIQUE);
            CREATE TABLE IF NOT EXISTS events(ts INTEGER,action TEXT,subject TEXT,result TEXT);
            CREATE TABLE IF NOT EXISTS public_ssh(node INTEGER, cid TEXT, port INTEGER UNIQUE,
                PRIMARY KEY(node,cid));
            CREATE TABLE IF NOT EXISTS history(ts INTEGER PRIMARY KEY,util INTEGER,mem INTEGER);
        ''')
        self.agents = Agents(self)
        if self.demo and not self.db.execute('SELECT 1 FROM events LIMIT 1').fetchone():
            self.seed()

    def seed(self):
        now = int(time.time())
        specs = [('RTX 4090', 4, ['llama-finetune', 'comfyui-dev', 'torch-lab']),
                 ('RTX 3090', 2, ['vision-train']), ('RTX 4090', 2, ['cuda-dev', 'sd-webui'])]
        for i, (model, count, names) in enumerate(specs, 1):
            data = demo.node(i, model, count, names)
            node = self.simulate(f'gpu-node-{i:02}', '', data)
            for c in data['containers']:
                self.publish(node, c['id'], self.next_port())
        nodes = self.nodes()
        points = []
        for ts in range(now-21600, now, 30):
            for n in nodes:
                demo.tick(n, ts)
            points.append((ts, *summary(nodes)))
        self.db.executemany('INSERT INTO history VALUES(?,?,?)', points)

    def simulate(self, name, team, data):
        with self.lock:
            try:
                node = self.db.execute('INSERT INTO nodes(name,team,data,updated,error) VALUES(?,?,?,?,?)',
                    (name,team,json.dumps(data),int(time.time()),'')).lastrowid
            except sqlite3.IntegrityError:
                raise ValueError('节点名称已存在') from None
            self.log('enroll', name)
            return node

    def nodes(self):
        items = []
        now = time.time()
        for row in self.db.execute('''SELECT id,name,team,updated,error,data,expires,
                invitation IS NOT NULL pending, credential IS NOT NULL paired FROM nodes ORDER BY id'''):
            item = dict(row)
            paired = item.pop('paired')
            expires = item.pop('expires')
            item.update(json.loads(item.pop('data')))
            item['pending'] = bool(item['pending'])
            item['revoked'] = not (self.demo or paired or item['pending'])
            if item['pending'] and now >= expires:
                item['error'] = '令牌已过期'
            elif paired and now-item['updated'] > AGENT_TTL and not item['error']:
                item['error'] = 'Agent 心跳超时'
            items.append(item)
        return items

    def next_port(self):
        with self.lock:
            used = {row[0] for row in self.db.execute('SELECT port FROM public_ssh')}
        pool = (443,) if not self.demo and os.environ.get('AUTOGPU_SSH_MODE')=='shared' else PORTS
        for port in pool:
            if port not in used:
                return port
        raise ValueError('公网 SSH 端口已用完，请释放端口或选择暂不开启 SSH')

    def publish(self, node_id, cid, port):
        valid(cid, '[0-9a-f]{64}', '无效的容器 ID')
        self.db.execute('INSERT INTO public_ssh VALUES(?,?,?)', (node_id,cid,port))

    def sync_routes(self):
        with self.lock:
            active = {}
            for n in self.nodes():
                if n['error']:
                    continue
                states = {c['id']:c['state'] for c in n['containers']}
                rows = self.db.execute('SELECT cid,port,channel FROM public_ssh JOIN nodes ON node=nodes.id WHERE node=?', (n['id'],))
                for cid, port, channel in rows.fetchall():
                    if cid not in states:
                        self.db.execute('DELETE FROM public_ssh WHERE node=? AND cid=?', (n['id'],cid))
                    elif states[cid] == 'running' and channel:
                        active[port] = channel + ':' + cid
            if not self.routes:
                return
            tmp = self.routes.with_suffix('.tmp')
            tmp.write_text(json.dumps(dict(updated=time.time(), routes=active)))
            tmp.replace(self.routes)

    def view(self):
        with self.lock:
            nodes = self.nodes()
            ports = {(node,cid):port for node,cid,port in self.db.execute('SELECT * FROM public_ssh')}
            for n in nodes:
                for c in n['containers']:
                    c['publicPort'] = ports.get((n['id'],c['id']))
            return dict(demo=self.demo, gateway=self.gateway_host, nodes=nodes,
                events=[dict(r) for r in self.db.execute('SELECT * FROM events ORDER BY rowid DESC LIMIT 100')],
                history=[tuple(r) for r in self.db.execute('SELECT * FROM history ORDER BY ts')])

    def log(self, action, subject, result='成功'):
        with self.lock:
            self.db.execute('INSERT INTO events VALUES(?,?,?,?)', (int(time.time()), ACTIONS[action], subject, result))

    def update(self, node, request):
        if self.demo:
            data = demo.change({k: node[k] for k in ('gpus','containers')}, request)
            demo.tick(data, int(time.time()))
            if request['action'] in ('create','reset'):
                data['password'] = secrets.token_urlsafe(18)
        else:
            data = self.agents.request(node['id'], request)
            if 'error' in data:
                raise ValueError(data['error'])
        password = data.pop('password', None)
        with self.lock:
            self.agents.save(node['id'], data)
        return password

    def record(self):
        ts = int(time.time())
        with self.lock:
            self.db.execute('INSERT OR REPLACE INTO history VALUES(?,?,?)', (ts, *summary(self.nodes())))
            self.db.execute('DELETE FROM history WHERE ts<?', (ts-21600,))

    def refresh(self):
        with self.work:
            if self.demo:
                for node in self.nodes():
                    self.update(node, {'action':'inspect'})
            self.sync_routes()
            self.record()

    def command(self, req):
        action = req.get('action')
        if action not in COMMAND_FIELDS:
            raise ValueError('不支持该操作')
        if req.keys() - {'action'} - COMMAND_FIELDS[action]:
            raise ValueError('操作参数无效')
        if action == 'refresh':
            self.refresh()
            return
        with self.work:
            if action=='invite':
                name = valid(req.get('name'), r'[\w.-]{1,40}', '节点名称格式无效')
                team = valid(req.get('team',''), r'[\w. -]{0,40}', '节点分组格式无效')
                if self.demo:
                    self.simulate(name, team, demo.node(secrets.token_hex(4)))
                    return
                return self.agents.invite(name, team)
            with self.lock:
                n = next((n for n in self.nodes() if str(n['id'])==str(req.get('node'))), None)
            if not n:
                raise ValueError('节点不存在')
            password = None
            subject = n['name']
            try:
                if action=='revoke':
                    if self.demo or n['pending'] or n['revoked']:
                        raise ValueError('此节点未注册 Agent')
                    with self.lock:
                        self.db.execute('UPDATE nodes SET credential=NULL,channel=NULL,error=? WHERE id=?',
                                        ('已吊销凭证',n['id']))
                        self.db.execute('DELETE FROM public_ssh WHERE node=?',(n['id'],))
                elif action=='remove':
                    if n['containers'] and not n['revoked']:
                        raise ValueError('节点还有受管容器，无法移除')
                    with self.lock:
                        self.db.execute('DELETE FROM public_ssh WHERE node=?',(n['id'],))
                        self.db.execute('DELETE FROM nodes WHERE id=?', (n['id'],))
                else:
                    if n['error'] and action != 'unpublish':
                        raise ValueError('节点离线，请先刷新')
                    payload = dict(action=action)
                    if action=='create':
                        public = req.get('public', True)
                        if not isinstance(public, bool):
                            raise ValueError('SSH 访问方式无效')
                        if public:
                            public_port = self.next_port()
                        name = valid(req.get('name'), r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,47}', '容器名称应以字母或数字开头，最多 48 位')
                        gpu = valid(req.get('gpu'), r'GPU-[a-zA-Z0-9.-]+', '请选择 GPU')
                        payload.update(name=name, gpu=gpu)
                        subject += ' / '+name
                    else:
                        target = next((c for c in n['containers'] if c['id']==req.get('id')), None)
                        if not target:
                            raise ValueError('找不到受管容器')
                        subject += ' / '+target['name']
                        payload['id'] = target['id']
                    if action in ('publish','unpublish'):
                        with self.lock:
                            key = (n['id'],target['id'])
                            if action == 'publish':
                                if self.db.execute('SELECT 1 FROM public_ssh WHERE node=? AND cid=?',key).fetchone():
                                    raise ValueError('已开启公网 SSH')
                                self.publish(n['id'], target['id'], self.next_port())
                            else:
                                self.db.execute('DELETE FROM public_ssh WHERE node=? AND cid=?',key)
                    else:
                        if action == 'rm':
                            if req.get('confirm',target['name']) != target['name']:
                                raise ValueError('容器名称不匹配')
                            if target['state'] == 'running':
                                if req.get('confirm') != target['name']:
                                    raise ValueError('请输入容器名称确认停止并删除')
                                self.update(n,dict(action='stop',id=target['id']))
                                self.sync_routes()
                                with self.lock:
                                    current = next(x for x in self.nodes() if x['id']==n['id'])
                                if not any(c['id']==target['id'] and c['state']=='exited' for c in current['containers']):
                                    raise ValueError('未确认停止，已取消删除')
                        password = self.update(n, payload)
                        if action == 'create' and public:
                            with self.lock:
                                current = next(item for item in self.nodes() if item['id']==n['id'])
                                new = next((c for c in current['containers'] if c['name']==name and c['gpu']==gpu), None)
                                if not new:
                                    raise ValueError('节点未返回新实例，请刷新后检查')
                                self.publish(n['id'], new['id'], public_port)
                self.sync_routes()
            except (ValueError,OSError) as e:
                self.log(action, subject, str(e))
                raise
            self.log(action, subject)
            self.record()
            return password
