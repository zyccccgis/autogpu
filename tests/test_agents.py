import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from cloud.agents import digest, snapshot, TTL
from cloud.control import Control
from cloud.gateway import Gateway, read_routes

GPU = dict(id='GPU-'+'f'*36, name='NVIDIA Test', util=11, temp=35, used=24, total=16384, power=55)
CID = 'd'*64
CONTAINER = dict(id=CID, gpu=GPU['id'], name='training', state='running', image='autogpu-ssh:1')
EMPTY = dict(gpus=[GPU], containers=[])
RUN = dict(gpus=[GPU], containers=[CONTAINER])
STOP = dict(gpus=[GPU], containers=[dict(CONTAINER,state='exited')])


class AgentTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.routes = Path(folder.name)/'routes.json'
        self.app = Control(Path(folder.name)/'live.db', gateway_host='example.test', routes=self.routes)
        self.addCleanup(self.app.db.close)
        self.agent = self.app.agents
        self.issue = lambda name: self.app.command(dict(action='invite', name=name, team='testing'))
        self.token = self.issue('first')['token']
        self.secret = '9'*64

    def register(self, data=EMPTY):
        self.agent.handle('enroll', self.token, dict(secret=self.secret, data=data))

    def test_node_stays_empty_until_enrolled(self):
        node, = self.app.view()['nodes']
        self.assertEqual(node['team'], 'testing')
        self.assertTrue(node['pending'])
        self.assertEqual(node['gpus'], [])
        self.assertEqual(node['containers'], [])
        self.app.refresh()
        self.assertEqual(self.app.view()['nodes'], [node])
        self.register(RUN)
        node, = self.app.view()['nodes']
        self.assertFalse(node['pending'])
        self.assertEqual(node['gpus'], [GPU])

    def test_bad_targets_and_parameters(self):
        self.register(RUN)
        create = dict(action='create', node=1, gpu=GPU['id'], name='other')
        for req in [dict(create, host='example.test'), dict(create, port=22),
                    dict(create, name='bad name'), dict(create, public='invalid'),
                    dict(action='stop', node=1, id='unmanaged'), dict(action='remove', node=1)]:
            with self.subTest(req=req), self.assertRaises(ValueError):
                self.app.command(req)

    def test_one_time_and_revocation(self):
        self.assertNotIn(self.token,' '.join(self.app.db.iterdump()))
        self.register(RUN)
        self.assertNotIn(self.secret,' '.join(self.app.db.iterdump()))
        with self.assertRaises(PermissionError): self.register()
        with self.assertRaises(PermissionError): self.agent.handle('poll', self.token, {})
        self.app.command(dict(action='publish',node=1,id=CID))
        self.assertTrue(read_routes(self.routes))
        self.app.command(dict(action='revoke',node=1))
        with self.assertRaises(PermissionError): self.agent.handle('poll',self.secret,{})
        self.assertFalse(read_routes(self.routes))
        self.assertTrue(self.app.nodes()[0]['revoked'])
        self.app.command(dict(action='remove',node=1))
        self.assertFalse(self.app.nodes())

    def test_expiry_and_cancellation(self):
        with patch('cloud.agents.time.time',return_value=time.time()+1801):
            with self.assertRaises(PermissionError): self.register()
        self.app.command(dict(action='remove',node=1))
        with self.assertRaises(PermissionError): self.register()

    def test_bad_snapshot(self):
        for data in [dict(RUN, containers=[dict(CONTAINER,image='other')]),
                     dict(RUN, containers=[dict(CONTAINER,id='abc')]),
                     dict(RUN,gpus=[dict(GPU,power='bad')])]:
            with self.assertRaises(ValueError): self.register(data)
        self.assertEqual(snapshot(dict(RUN,id=2,agent=False,password='private')),RUN)

    def test_agent_routes_per_node_and_heartbeat_expiry(self):
        self.register(RUN)
        self.agent.handle('enroll',self.issue('second')['token'],dict(secret='8'*64,data=RUN))
        for node in (1,2):self.app.command(dict(action='publish',node=node,id=CID))
        routes = read_routes(self.routes)
        self.assertEqual(set(routes), {44607,44608})
        self.assertNotEqual(routes[44607],routes[44608])
        self.assertEqual(routes[44607],digest(digest('ssh:'+self.secret))+':'+CID)
        self.app.refresh()
        self.app.db.execute('UPDATE nodes SET updated=updated-? WHERE id=1',(TTL+1,))
        self.app.sync_routes()
        self.assertEqual(set(read_routes(self.routes)), {44608})
        self.assertEqual(self.app.next_port(),44609)

    def test_task_result_and_live_delete(self):
        self.register()
        with ThreadPoolExecutor(1) as pool:
            def step(action,before,after):
                j = self.agent.handle('poll',self.secret,dict(data=before))
                self.assertEqual(j['task']['action'],action)
                with self.assertRaises(ValueError): self.agent.handle('result',self.secret,dict(id='wrong',data=after))
                self.agent.handle('result',self.secret,dict(id=j['id'],data=after))
            future=pool.submit(self.app.command,dict(action='create',node=1,gpu=GPU['id'],name='training',public=True))
            step('create',EMPTY,dict(RUN,password='a'*24))
            self.assertEqual(future.result(2),'a'*24)
            future=pool.submit(self.app.command,dict(action='reset',node=1,id=CID))
            step('reset',RUN,dict(RUN,password='b'*24))
            self.assertEqual(future.result(2),'b'*24)
            future=pool.submit(self.app.command,dict(action='restart',node=1,id=CID))
            step('restart',RUN,RUN)
            self.assertIsNone(future.result(2))
            for password in ['a'*24, 'b'*24]:
                self.assertNotIn(password,json.dumps(self.app.view()))
                self.assertNotIn(password,'\n'.join(self.app.db.iterdump()))
            req=dict(node=1,id=CID,action='rm')
            with self.assertRaises(ValueError):self.app.command(req)
            with self.assertRaises(ValueError):self.app.command(dict(req,confirm='other'))
            future=pool.submit(self.app.command,dict(req,confirm='training'))
            step('stop',RUN,STOP)
            step('rm',STOP,EMPTY)
            future.result(2)
            self.assertFalse(self.app.nodes()[0]['containers'])
            self.assertFalse(read_routes(self.routes))
            self.assertEqual(self.app.next_port(),44607)

    def test_defer_access_and_publish(self):
        self.register()
        create = dict(action='create',node=1,gpu=GPU['id'],name='training',public=False)
        with self.assertRaises(ValueError): self.app.command(dict(create,port=22001))
        with patch.object(self.agent,'request',return_value=RUN.copy()) as call:
            self.app.command(create)
            call.assert_called_once_with(1, dict(action='create',gpu=GPU['id'],name='training'))
        self.assertFalse(read_routes(self.routes))
        self.assertIsNone(self.app.view()['nodes'][0]['containers'][0]['publicPort'])
        port = self.app.next_port()
        self.app.command(dict(action='publish',node=1,id=CID))
        self.assertEqual(self.app.view()['nodes'][0]['containers'][0]['publicPort'],port)
        self.assertTrue(read_routes(self.routes))

    def test_only_agent_enrollment(self):
        for req in [dict(action='add', name='direct'), dict(action='invite',name='direct',host='example.test')]:
            with self.assertRaises(ValueError):
                self.app.command(req)
        self.register(RUN)
        state = self.app.view()
        self.assertEqual(state['gateway'], 'example.test')
        self.assertFalse({'host','user','port','credential','channel','invitation'} & state['nodes'][0].keys())
        self.assertFalse({'host','port','internal'} & state['nodes'][0]['containers'][0].keys())
        self.assertFalse(read_routes(self.routes))

    @patch.dict('os.environ', AUTOGPU_SSH_MODE='shared')
    def test_shared_port_reservation(self):
        self.register(RUN)
        self.app.command(dict(action='publish',node=1,id=CID))
        self.assertEqual(set(read_routes(self.routes)),{443})
        with self.assertRaisesRegex(ValueError,'已用完'):
            self.app.next_port()
        with self.assertRaisesRegex(ValueError,'已开启'):
            self.app.command(dict(action='publish',node=1,id=CID))
        self.app.command(dict(action='unpublish',node=1,id=CID))
        self.assertFalse(read_routes(self.routes))
        self.assertEqual(self.app.next_port(),443)

    def test_stop_restart_and_port_cleanup(self):
        self.register(RUN)
        req = dict(node=1,id=CID)
        self.app.command(dict(req,action='publish'))
        live = read_routes(self.routes)
        with patch.object(self.agent, 'request', side_effect=[STOP.copy(), RUN.copy()]):
            self.app.command(dict(req,action='stop'))
            self.assertFalse(read_routes(self.routes))
            self.assertEqual(self.app.next_port(),44608)
            self.app.command(dict(req,action='start'))
            self.assertEqual(read_routes(self.routes),live)
        reopened = Control(self.routes.parent/'live.db', gateway_host='example.test', routes=self.routes)
        self.addCleanup(reopened.db.close)
        reopened.sync_routes()
        self.assertEqual(read_routes(self.routes),live)
        reopened.agents.save(1, EMPTY)
        reopened.refresh()
        self.assertFalse(read_routes(self.routes))
        self.assertEqual(reopened.next_port(),44607)

    def test_disks_roundtrip_and_delete_guard(self):
        disk = dict(id='autogpu-'+'a'*32, name='weights')
        idle = dict(EMPTY, disks=[disk], availableGiB=100, releaseOnStop=True)
        active = dict(idle, containers=[dict(CONTAINER, disk=disk['id'])])
        self.register(dict(EMPTY, disks=[], availableGiB=200))
        self.assertEqual(snapshot(active),active)
        with self.assertRaises(ValueError):
            snapshot(dict(active, disks=[]))
        with self.assertRaises(ValueError):
            snapshot(dict(EMPTY, disks=[dict(disk,id='/etc')]))
        req = dict(action='deleteDisk',node=1,disk=disk['id'],confirm='weights')
        create = dict(action='create',node=1,gpu=GPU['id'],name='training',disk=disk['id'])
        with patch.object(self.agent,'request',side_effect=[idle,active,dict(EMPTY, disks=[])]) as call:
            self.app.command(dict(action='createDisk',node=1,name='weights',capacityGiB=100))
            with self.assertRaises(ValueError): self.app.command(dict(req,confirm='another'))
            with self.assertRaises(ValueError): self.app.command(dict(create,newDisk='another'))
            with self.assertRaises(ValueError): self.app.command(dict(create,disk='autogpu-'+'b'*32))
            self.app.command(create)
            self.assertEqual(call.call_args.args[1]['disk'],disk['id'])
            with self.assertRaisesRegex(ValueError,'绑定'): self.app.command(req)
            self.agent.save(1,idle)
            self.app.command(req)
            call.assert_called_with(1,dict(action='deleteDisk',disk=disk['id']))
            self.assertEqual(self.app.view()['nodes'][0]['disks'],[])

    def test_bound_quota_usage_and_resize(self):
        disk = dict(id='autogpu-'+'c'*32, name='weights', capacityGiB=50,
                    totalBytes=49*2**30, usedBytes=5*2**30)
        state = dict(RUN, disks=[disk], availableGiB=120, containers=[dict(CONTAINER,disk=disk['id'])])
        self.register(state)
        self.assertEqual(snapshot(state),state)
        for invalid in [dict(usedBytes=-1),dict(totalBytes=0),dict(capacityGiB=True)]:
            with self.assertRaises(ValueError):
                snapshot(dict(state,disks=[dict(disk, **invalid)]))
        resize = dict(action='resizeDisk',node=1,disk=disk['id'])
        create = dict(action='createDisk',node=1,name='other')
        with patch.object(self.agent,'request',return_value=dict(state,disks=[dict(disk,capacityGiB=100)])) as call:
            for req in [dict(resize,capacityGiB=50),dict(resize,capacityGiB=1),
                        dict(resize,capacityGiB=2.5),dict(resize,capacityGiB=True),
                        dict(resize,capacityGiB=20000),create,dict(create,capacityGiB=200)]:
                with self.subTest(req=req),self.assertRaises(ValueError):
                    self.app.command(req)
            call.assert_not_called()
            self.app.command(dict(resize,capacityGiB=100))
            call.assert_called_once_with(1,dict(action='resizeDisk',disk=disk['id'],capacityGiB=100))
            self.assertEqual(self.app.view()['nodes'][0]['disks'][0]['capacityGiB'],100)

    def test_failed_stop_never_deletes(self):
        self.register(RUN)
        with patch.object(self.agent,'request',return_value=RUN.copy()) as call:
            with self.assertRaisesRegex(ValueError,'未确认停止'):
                self.app.command(dict(node=1,id=CID,action='rm',confirm='training'))
            call.assert_called_once_with(1,dict(action='stop',id=CID))


class PairTest(unittest.IsolatedAsyncioTestCase):
    async def test_upgrade_for_assigned_node_only(self):
        app = Gateway()
        await app.sync({0:CID},'127.0.0.1')
        self.assertEqual(app.servers, {})
        token='1'*64
        await app.sync({0:digest(token)+':'+CID},'127.0.0.1')
        self.addAsyncCleanup(app.sync,{})
        server=await asyncio.start_server(app.agent,'127.0.0.1',0)
        self.addCleanup(server.close)
        async def join(key):
            r,w=await asyncio.open_connection('127.0.0.1',server.sockets[0].getsockname()[1])
            self.addCleanup(w.close)
            w.write(f'GET /agent/ssh HTTP/1.1\r\nUpgrade: autogpu-ssh\r\nAuthorization: Bearer {key}\r\n\r\n'.encode())
            return r,w
        bad,_=await join('2'*64)
        self.assertIn(b'204',await asyncio.wait_for(bad.readline(),2))
        agent,channel=await join(token)
        client,writer=await asyncio.open_connection('127.0.0.1',app.servers[0][1].sockets[0].getsockname()[1])
        self.addCleanup(writer.close)
        headers=await asyncio.wait_for(agent.readuntil(b'\r\n\r\n'),2)
        self.assertIn(CID.encode(),headers)
        channel.write(b'SSH-2.0-Test\r\n')
        self.assertEqual(await asyncio.wait_for(client.readline(),2),b'SSH-2.0-Test\r\n')
        writer.write(bytes(range(256)))
        self.assertEqual(await asyncio.wait_for(agent.readexactly(256),2),bytes(range(256)))
        await app.sync({})
        self.assertEqual(await asyncio.wait_for(agent.read(),2),b'')
