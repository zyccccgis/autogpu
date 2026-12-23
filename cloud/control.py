import os
import json
import re
import sqlite3
import threading
import time

from .agents import Agents, DISK_ID, MAX_GIB, NAME, TTL as AGENT_TTL
from .gateway import PORTS

ACTIONS = dict(invite='创建注册令牌', enroll='节点注册', revoke='吊销节点', remove='移除节点',
               publish='开启公网 SSH', unpublish='关闭公网 SSH', reset='重置 SSH 密码',
               createDisk='新建数据盘', resizeDisk='扩容数据盘', deleteDisk='删除数据盘',
               create='创建容器', stop='关机', start='开机', restart='重启容器', rm='删除容器')
COMMAND_FIELDS = {
    'refresh': set(), 'invite': {'name', 'team'}, 'create': {'node', 'name', 'gpu', 'public', 'disk', 'newDisk', 'capacityGiB'},
    'createDisk': {'node', 'name', 'capacityGiB'}, 'resizeDisk': {'node', 'disk', 'capacityGiB'},
    'deleteDisk': {'node', 'disk', 'confirm'},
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
    def __init__(self, path, *, gateway_host, routes):
        if not gateway_host:
            raise ValueError('请配置公网 SSH 网关')
        self.gateway_host = gateway_host
        self.routes = routes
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
            item['revoked'] = not (paired or item['pending'])
            if item['pending'] and now >= expires:
                item['error'] = '令牌已过期'
            elif paired and now-item['updated'] > AGENT_TTL and not item['error']:
                item['error'] = 'Agent 心跳超时'
            items.append(item)
        return items

    def port_pool(self):
        return (443,) if os.environ.get('AUTOGPU_SSH_MODE')=='shared' else PORTS

    def next_port(self):
        with self.lock:
            used = {row[0] for row in self.db.execute('SELECT port FROM public_ssh')}
        for port in self.port_pool():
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
            pool = self.port_pool()
            return dict(gateway=self.gateway_host, nodes=nodes,
                sshPorts=dict(total=len(pool), free=len(set(pool)-set(ports.values()))),
                events=[dict(r) for r in self.db.execute('SELECT * FROM events ORDER BY rowid DESC LIMIT 100')],
                history=[tuple(r) for r in self.db.execute('SELECT * FROM history ORDER BY ts')])

    def log(self, action, subject, result='成功'):
        with self.lock:
            self.db.execute('INSERT INTO events VALUES(?,?,?,?)', (int(time.time()), ACTIONS[action], subject, result))

    def update(self, node, request):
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
                return self.agents.invite(name, team)
            with self.lock:
                n = next((n for n in self.nodes() if str(n['id'])==str(req.get('node'))), None)
            if not n:
                raise ValueError('节点不存在')
            password = None
            subject = n['name']
            try:
                if action=='revoke':
                    if n['pending'] or n['revoked']:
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
                    if action in ('createDisk','deleteDisk','resizeDisk') or 'disk' in req or 'newDisk' in req:
                        if 'disks' not in n:
                            raise ValueError('请先更新节点 Agent 以支持数据盘')
                    if action in ('createDisk','resizeDisk') or 'newDisk' in req:
                        if 'availableGiB' not in n:
                            raise ValueError('该节点不支持容量限制，请更新 Agent')
                        size = req.get('capacityGiB')
                        if type(size) is not int or not 1 <= size <= MAX_GIB:
                            raise ValueError(f'容量应为 1–{MAX_GIB} GiB 的整数')
                        if action != 'resizeDisk' and size > n['availableGiB']:
                            raise ValueError('节点可分配空间不足')
                        payload['capacityGiB'] = size
                    elif 'capacityGiB' in req:
                        raise ValueError('仅新建数据盘时可设置容量')
                    if action=='createDisk':
                        payload['name'] = valid(req.get('name'), NAME, '数据盘名称格式无效')
                        subject += f" / {payload['name']} · {size} GiB"
                    elif action=='resizeDisk':
                        disk = next((d for d in n['disks'] if d['id']==req.get('disk')), None)
                        if not disk or 'capacityGiB' not in disk:
                            raise ValueError('该数据盘不支持扩容')
                        if size <= disk['capacityGiB']:
                            raise ValueError('新容量必须大于原容量')
                        reserved = disk.get('pendingGiB', disk['capacityGiB'])
                        if size < reserved or size > reserved + n['availableGiB']:
                            raise ValueError('容量超出可扩容范围')
                        payload['disk'] = disk['id']
                        subject += f" / {disk['name']} · {disk['capacityGiB']} → {size} GiB"
                    elif action=='deleteDisk':
                        disk = next((d for d in n['disks'] if d['id']==req.get('disk')), None)
                        if not disk or req.get('confirm') != disk['name']:
                            raise ValueError('数据盘不存在或名称不匹配')
                        subject += ' / '+disk['name']
                        if any(c.get('disk') == disk['id'] for c in n['containers']):
                            raise ValueError('请先解除容器与数据盘的绑定')
                        payload['disk'] = disk['id']
                    elif action=='create':
                        public = req.get('public', True)
                        if not isinstance(public, bool):
                            raise ValueError('SSH 访问方式无效')
                        if public:
                            public_port = self.next_port()
                        name = valid(req.get('name'), NAME, '容器名称应以字母或数字开头，最多 48 位')
                        gpu = valid(req.get('gpu'), r'GPU-[a-zA-Z0-9.-]+', '请选择 GPU')
                        payload.update(name=name, gpu=gpu)
                        subject += ' / '+name
                        if 'disk' in req and 'newDisk' in req:
                            raise ValueError('只能选择一个数据盘')
                        if 'disk' in req:
                            payload['disk'] = valid(req['disk'], DISK_ID, '数据盘编号无效')
                            if not any(d['id']==req['disk'] for d in n['disks']):
                                raise ValueError('该节点没有此数据盘')
                        if 'newDisk' in req:
                            payload['newDisk'] = valid(req['newDisk'], NAME, '数据盘名称格式无效')
                            subject += f" / {payload['newDisk']} · {size} GiB"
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
