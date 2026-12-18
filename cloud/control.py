import ipaddress
import os
import json
import re
import sqlite3
import secrets
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import demo
from .agents import Agents, TTL as AGENT_TTL
from .gateway import PORTS

# SSH-only installations receive the same helper shipped with the node agent.
REMOTE = (Path(__file__).resolve().parents[1] / 'node/runtime/remote.py').read_text()
NETWORKS = [ipaddress.ip_network(net) for net in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '100.64.0.0/10')]
ACTIONS = dict(invite='创建注册令牌', enroll='节点注册', revoke='吊销节点', publish='开启公网 SSH', unpublish='关闭公网 SSH', reset='重置 SSH 密码', create='创建容器', stop='停止容器', start='启动容器', restart='重启容器', rm='删除容器', add='添加节点', remove='移除节点', inspect='检查节点')


def valid(value, pattern, msg):
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError(msg)
    return value


def ssh(node, request, identity):
    relay = node['host'] == os.environ.get('AUTOGPU_RELAY_HOST')
    options = []
    if os.environ.get('AUTOGPU_KNOWN_HOSTS'):
        options += ['-o','UserKnownHostsFile='+os.environ['AUTOGPU_KNOWN_HOSTS']]
    if relay:
        if node['user'] != 'autogpu-node' or node['port'] != 22:
            raise ValueError('中继节点请使用 autogpu-node 和端口 22')
        options += ['-o', 'ProxyCommand=/bin/nc -U /relay/ssh.sock']
    cmd = ['ssh', *options, '-F', '/dev/null', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
           '-o', 'ConnectTimeout=6', '-o', 'IdentitiesOnly=yes', '-o', 'ClearAllForwardings=yes',
           '-i', identity, '-p', str(node['port']), node['user']+'@'+node['host'], 'autogpu' if relay else 'python3 -']
    script = REMOTE + '\nmain(json.loads(' + repr(json.dumps(request)) + '))\n'
    if relay:
        script = json.dumps(request)
    try:
        p = subprocess.run(cmd, input=script, text=True, capture_output=True, timeout=55)
    except subprocess.TimeoutExpired:
        raise ValueError('节点响应超时，请刷新确认实际状态')
    if p.returncode:
        raise ValueError(p.stderr.strip()[:500] or 'SSH 连接失败')
    try:
        result = json.loads(p.stdout)
    except ValueError:
        raise ValueError('节点响应格式异常，请检查远端 Python 及登录脚本')
    if 'error' in result:
        raise ValueError(result['error'])
    return result


def summary(nodes):
    cards = [g for n in nodes if not n['error'] for g in n['gpus']]
    if not cards:
        return None, None
    return (round(sum(g['util'] for g in cards)/len(cards)),
            round(100*sum(g['used'] for g in cards)/max(1, sum(g['total'] for g in cards))))


class Control:
    def __init__(self, path, identity=None, gateway_host=None, relay_host=None, routes=None):
        self.gateway_host = gateway_host
        self.relay_host = relay_host
        self.routes = routes
        self.identity = identity
        self.lock = threading.RLock()
        self.work = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS nodes(id INTEGER PRIMARY KEY AUTOINCREMENT,name TEXT UNIQUE,
                host TEXT UNIQUE,user TEXT,port INTEGER,data TEXT,updated INTEGER,error TEXT);
            CREATE TABLE IF NOT EXISTS events(ts INTEGER,action TEXT,subject TEXT,result TEXT);
            CREATE TABLE IF NOT EXISTS public_ssh(node INTEGER, cid TEXT, port INTEGER UNIQUE,
                PRIMARY KEY(node,cid));
            CREATE TABLE IF NOT EXISTS history(ts INTEGER PRIMARY KEY,util INTEGER,mem INTEGER);
        ''')
        self.agents = Agents(self)
        if not identity and not self.db.execute('SELECT 1 FROM events LIMIT 1').fetchone():
            self.seed()

    def seed(self):
        now = int(time.time())
        specs = [('RTX 4090', 4, ['llama-finetune', 'comfyui-dev', 'torch-lab']),
                 ('RTX 3090', 2, ['vision-train']), ('RTX 4090', 2, ['cuda-dev', 'sd-webui'])]
        for i, (model, count, names) in enumerate(specs, 1):
            host = '192.168.1.' + str(100+i)
            data = demo.node(i, host, model, count, names)
            self.insert(f'gpu-node-{i:02}', host, 'ops', 22, data)
        nodes = self.nodes()
        points = []
        for ts in range(now-21600, now, 30):
            for n in nodes:
                demo.tick(n, ts)
            points.append((ts, *summary(nodes)))
        self.db.executemany('INSERT INTO history VALUES(?,?,?)', points)

    def nodes(self):
        items = []
        now = time.time()
        for n in self.db.execute('SELECT nodes.*,agents.node,team,expires,invitation IS NOT NULL pending,credential IS NOT NULL paired FROM nodes LEFT JOIN agents ON agents.node=nodes.id ORDER BY nodes.id'):
            item = dict(id=n['id'], name=n['name'], host=n['host'], user=n['user'], port=n['port'],
                        updated=n['updated'], error=n['error'], **json.loads(n['data']))
            if n['node']:
                item.update(agent=True, team=n['team'], pending=bool(n['pending']), revoked=not (n['paired'] or n['pending']))
                if n['pending'] and now >= n['expires']:
                    item['error'] = '令牌已过期'
                elif n['paired'] and now-n['updated'] > AGENT_TTL and not item['error']:
                    item['error'] = 'Agent 心跳超时'
            items.append(item)
        return items

    def supports_gateway(self, node):
        return bool(self.identity and self.gateway_host and (node.get('agent') or (
                    node['host'] == self.relay_host and node['user'] == 'autogpu-node' and node['port'] == 22)))

    def next_port(self):
        with self.lock:
            used = {row[0] for row in self.db.execute('SELECT port FROM public_ssh')}
        pool = (443,) if os.environ.get('AUTOGPU_SSH_MODE')=='shared' else PORTS
        for port in pool:
            if port not in used:
                return port
        raise ValueError('公网 SSH 端口已用完，请释放端口或选择暂不开启 SSH')

    def publish(self, node, cid, port):
        valid(cid, '[0-9a-f]{64}', '无效的容器 ID')
        self.db.execute('INSERT INTO public_ssh VALUES(?,?,?)', (node['id'],cid,port))

    def sync_routes(self):
        if not self.routes:
            return
        with self.lock:
            active = {}
            for n in self.nodes():
                if n['error'] or not self.supports_gateway(n):
                    continue
                states = {c['id']:c['state'] for c in n['containers']}
                for cid, port in self.db.execute('SELECT cid,port FROM public_ssh WHERE node=?', (n['id'],)).fetchall():
                    if cid not in states:
                        self.db.execute('DELETE FROM public_ssh WHERE node=? AND cid=?', (n['id'],cid))
                    elif states[cid] == 'running':
                        if n.get('agent'):
                            channel = self.db.execute('SELECT channel FROM agents WHERE node=?',(n['id'],)).fetchone()[0]
                            if channel:
                                active[port] = channel + ':' + cid
                        else:
                            active[port] = cid
            tmp = self.routes.with_suffix('.tmp')
            tmp.write_text(json.dumps(dict(updated=time.time(), routes=active)))
            tmp.replace(self.routes)

    def view(self):
        with self.lock:
            nodes = self.nodes()
            ports = {(node,cid):port for node,cid,port in self.db.execute('SELECT * FROM public_ssh')}
            for n in nodes:
                n['gateway'] = self.gateway_host if self.supports_gateway(n) else None
                for c in n['containers']:
                    c['publicPort'] = ports.get((n['id'],c['id'])) if n['gateway'] else None
            return dict(demo=not self.identity, nodes=nodes,
                events=[dict(r) for r in self.db.execute('SELECT * FROM events ORDER BY rowid DESC LIMIT 100')],
                history=[tuple(r) for r in self.db.execute('SELECT * FROM history ORDER BY ts')])

    def log(self, action, subject, result='成功'):
        with self.lock:
            self.db.execute('INSERT INTO events VALUES(?,?,?,?)', (int(time.time()), ACTIONS[action], subject, result))

    def insert(self, name, host, user, port, data):
        with self.lock:
            self.db.execute('INSERT INTO nodes(name,host,user,port,data,updated,error) VALUES(?,?,?,?,?,?,?)',
                            (name,host,user,port,json.dumps(data),int(time.time()),''))
            self.log('add', name)

    def add(self, req):
        name = valid(req.get('name'), r'[\w.-]{1,40}', '节点名称只能包含文字、数字、点、横线和下划线')
        user = valid(req.get('user'), r'[a-z_][a-z0-9_-]{0,31}', '请填写 Linux 用户名')
        host = str(ipaddress.IPv4Address(str(req.get('host'))))
        if not any(ipaddress.ip_address(host) in net for net in NETWORKS):
            raise ValueError('仅支持局域网或 VPN 内网 IPv4 地址')
        port = int(str(req.get('port')))
        if not 1 <= port <= 65535:
            raise ValueError('SSH 端口无效')
        with self.lock:
            if any(n['name']==name or n['host']==host for n in self.nodes()):
                raise ValueError('节点名或地址已存在')
        if self.identity:
            data = ssh(dict(host=host,user=user,port=port), {'action':'inspect'}, self.identity)
        else:
            data = demo.node(host, host)
        self.insert(name, host, user, port, data)

    def update(self, node, request):
        try:
            if node.get('agent'):
                data = self.agents.request(node['id'], request)
                if 'error' in data:
                    raise ValueError(data['error'])
            elif self.identity:
                data = ssh(node, request, self.identity)
            else:
                data = demo.change({k: node[k] for k in ('gpus','containers')}, request)
                demo.tick(data, int(time.time()))
        except (ValueError, OSError) as e:
            if request['action']=='inspect':
                with self.lock:
                    self.db.execute('UPDATE nodes SET error=? WHERE id=?', (str(e),node['id']))
                return
            raise
        password = data.pop('password', None)
        if not self.identity and request['action'] in ('create','reset'):
            password = secrets.token_urlsafe(18)
        with self.lock:
            self.db.execute('UPDATE nodes SET data=?,updated=?,error="" WHERE id=?',
                            (json.dumps(data),int(time.time()),node['id']))

        return password

    def record(self):
        ts = int(time.time())
        with self.lock:
            self.db.execute('INSERT OR REPLACE INTO history VALUES(?,?,?)', (ts, *summary(self.nodes())))
            self.db.execute('DELETE FROM history WHERE ts<?', (ts-21600,))

    def refresh(self):
        with self.work:
            with self.lock:
                nodes = [n for n in self.nodes() if not n.get('agent')]
            with ThreadPoolExecutor(max_workers=6) as pool:
                list(pool.map(lambda n:self.update(n, {'action':'inspect'}), nodes))
            self.sync_routes()
            self.record()

    def command(self, req):
        action = req.get('action')
        if action == 'refresh':
            self.refresh()
            return
        if action not in ACTIONS or action=='inspect':
            raise ValueError('不支持该操作')
        with self.work:
            if action=='invite':
                if not self.identity or not self.gateway_host:
                    raise ValueError('请在 HTTPS 管理端注册 Agent')
                name = valid(req.get('name'), r'[\w.-]{1,40}', '节点名称格式无效')
                team = valid(req.get('team',''), r'[\w. -]{0,40}', '节点分组格式无效')
                return self.agents.invite(name, team)
            if action=='add':
                self.add(req)
                self.record()
                return
            with self.lock:
                n = next((n for n in self.nodes() if str(n['id'])==str(req.get('node'))), None)
            if not n:
                raise ValueError('节点不存在')
            password = None
            subject = n['name']
            try:
                if action=='revoke':
                    if not n.get('agent') or n.get('pending') or n.get('revoked'):
                        raise ValueError('此节点未注册 Agent')
                    with self.lock:
                        self.db.execute('UPDATE agents SET credential=NULL,channel=NULL WHERE node=?',(n['id'],))
                        self.db.execute('UPDATE nodes SET error=? WHERE id=?',('已吊销凭证',n['id']))
                        self.db.execute('DELETE FROM public_ssh WHERE node=?',(n['id'],))
                elif action=='remove':
                    if n['containers'] and not n.get('revoked'):
                        raise ValueError('节点还有受管容器，无法移除')
                    with self.lock:
                        self.db.execute('DELETE FROM public_ssh WHERE node=?',(n['id'],))
                        self.db.execute('DELETE FROM agents WHERE node=?',(n['id'],))
                        self.db.execute('DELETE FROM nodes WHERE id=?', (n['id'],))
                else:
                    if n['error'] and action != 'unpublish':
                        raise ValueError('节点离线，请先刷新')
                    payload = dict(action=action)
                    if action=='create':
                        public = self.supports_gateway(n) and req.get('public', 'port' not in req) is True
                        private_agent = n.get('agent') and not public
                        if private_agent and req.get('deferred') is not True:
                            raise ValueError('Agent 节点不支持宿主机端口映射')
                        if public or private_agent:
                            if public:
                                public_port = self.next_port()
                            used = {c['port'] for c in n['containers']}
                            port = next((p for p in range(22000,23000) if p not in used), 0)
                            payload['internal'] = True
                        else:
                            port = int(str(req.get('port')))
                        if not 22000 <= port <= 22999 or port==n['port']:
                            raise ValueError('请选择 22000–22999 中未占用的端口')
                        name = valid(req.get('name'), r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,47}', '容器名称应以字母或数字开头，最多 48 位')
                        gpu = valid(req.get('gpu'), r'GPU-[a-zA-Z0-9.-]+', '请选择 GPU')
                        payload.update(name=name,port=port,gpu=gpu,host='127.0.0.1' if n.get('agent') else n['host'])
                        subject += ' / '+name
                    else:
                        target = next((c for c in n['containers'] if c['id']==req.get('id')), None)
                        if not target:
                            raise ValueError('找不到受管容器')
                        subject += ' / '+target['name']
                        payload['id'] = target['id']
                    if action in ('publish','unpublish'):
                        if not self.supports_gateway(n):
                            raise ValueError('此节点未配置公网网关')
                        with self.lock:
                            key = (n['id'],target['id'])
                            if action == 'publish':
                                if self.db.execute('SELECT 1 FROM public_ssh WHERE node=? AND cid=?',key).fetchone():
                                    raise ValueError('已开启公网 SSH')
                                self.publish(n, target['id'], self.next_port())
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
                        if action == 'create' and (public or private_agent):
                            with self.lock:
                                current = next(item for item in self.nodes() if item['id']==n['id'])
                                new = next((c for c in current['containers'] if c['name']==name and c.get('internal')), None)
                                if not new:
                                    raise ValueError('节点未确认网关模式，请检查实例并更新节点程序')
                                if public:
                                    self.publish(n, new['id'], public_port)
                self.sync_routes()
            except (ValueError,OSError) as e:
                self.log(action, subject, str(e))
                raise
            self.log(action, subject)
            self.record()
            return password
