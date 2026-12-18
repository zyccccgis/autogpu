import asyncio
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from cloud.control import Control
from node.runtime.bridge import target
from cloud.gateway import Gateway, read_routes, TTL
from node.runtime import remote

CID = 'b'*64
HOST = '10.1.1.10'


class RoutesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/'active.json'
        self.db = Path(tmp.name)/'test.db'
        self.app = self.open()
        self.item = dict(name='torch', id=CID, state='running', port=22000, internal=True)
        self.app.insert('node', HOST, 'autogpu-node', 22, dict(gpus=[], containers=[]))
        self.req = dict(node=1,id=CID)

    def open(self):
        app = Control(self.db,'id', 'connect.example.org', HOST, self.path)
        self.addCleanup(app.db.close)
        return app

    def snapshot(self, **updates):
        return dict(containers=[dict(self.item, **updates)],gpus=[])

    @patch('cloud.control.ssh')
    def test_lease_lifecycle(self, ssh):
        ssh.return_value = dict(self.snapshot(),password='once')
        self.assertEqual(self.app.command(dict(node=1,action='create',name='torch',gpu='GPU-demo')), 'once')
        self.assertTrue(ssh.call_args.args[1]['internal'])
        self.assertEqual(read_routes(self.path), {44607:CID})
        self.assertNotIn('once', self.path.read_text())
        self.assertEqual(self.open().view()['nodes'][0]['containers'][0]['publicPort'],44607)
        ssh.return_value = self.snapshot(state='exited')
        self.app.command(dict(self.req,action='stop'))
        self.assertEqual(read_routes(self.path), {})
        self.assertEqual(self.app.next_port(),44608)
        ssh.return_value = self.snapshot()
        self.app.command(dict(self.req,action='start'))
        self.assertEqual(read_routes(self.path),{44607:CID})
        ssh.side_effect = ValueError('offline')
        self.app.refresh()
        self.assertEqual(read_routes(self.path),{})
        self.assertEqual(self.app.next_port(),44608)
        ssh.side_effect = None
        ssh.return_value = self.snapshot(id='d'*64)
        self.app.refresh()
        self.assertEqual(read_routes(self.path),{})
        self.assertEqual(self.app.next_port(),44607)

    @patch('cloud.control.ssh')
    def test_existing_instance_requires_opt_in(self, ssh):
        ssh.return_value = self.snapshot(internal=False)
        self.app.refresh()
        self.assertFalse(read_routes(self.path))
        self.app.command(dict(self.req,action='publish'))
        self.assertEqual(read_routes(self.path), {44607:CID})
        with self.assertRaises(ValueError):
            self.app.command(dict(self.req,action='publish'))
        self.app.command(dict(self.req,action='unpublish'))
        self.assertEqual(read_routes(self.path), {})
        self.assertEqual(ssh.call_count,1)

    @patch.dict('os.environ', AUTOGPU_SSH_MODE='shared')
    @patch('cloud.control.ssh')
    def test_shared_port_is_exclusive_and_reusable(self, ssh):
        ssh.return_value = self.snapshot(internal=False)
        self.app.refresh()
        self.app.command(dict(self.req,action='publish'))
        self.assertEqual(read_routes(self.path),{443:CID})
        with self.assertRaisesRegex(ValueError,'已用完'):
            self.app.next_port()
        self.app.command(dict(self.req,action='unpublish'))
        self.assertEqual(self.app.next_port(),443)

    def test_stale_or_invalid_routes_fail_closed(self):
        for updated, routes in [(time.time()-TTL-1, {44607:CID}),
                                (time.time(), {22:CID, 44607:'no', 44616:'-p22'})]:
            self.path.write_text(json.dumps(dict(updated=updated,routes=routes)))
            self.assertFalse(read_routes(self.path))

    @patch('node.runtime.bridge.subprocess.check_output')
    def test_node_scopes_data_key(self, inspect):
        info = dict(Id=CID,Config=dict(Image=remote.IMAGE, Labels={'io.autogpu.managed':'1'}),
                    State=dict(Status='running'),HostConfig=dict(NetworkMode='bridge'))
        inspect.return_value = json.dumps([info])
        self.assertEqual(target('connect '+CID),CID)
        for cmd in ['autogpu', 'connect 127.0.0.1:22','connect '+CID+';true','connect b']:
            with self.assertRaises(ValueError): target(cmd)
        for update in [dict(Id='a'*64),dict(State=dict(Status='exited')),
                       dict(HostConfig=dict(NetworkMode='host')),dict(Config=dict(Labels={}))]:
            inspect.return_value = json.dumps([dict(info,**update)])
            with self.assertRaises(ValueError): target('connect '+CID)

    @patch('node.runtime.remote.snapshot',return_value=dict(gpus=[dict(id='GPU-x')], containers=[]))
    @patch('node.runtime.remote.run',return_value=CID)
    def test_only_container_network(self,run,snapshot):
        remote.apply(dict(action='create',host=HOST,name='test',gpu='GPU-x',port=22000,internal=True))
        self.assertNotIn('--publish',run.call_args_list[0].args)
        self.assertIn('io.autogpu.internal=1',run.call_args_list[0].args)


class RelayTest(unittest.IsolatedAsyncioTestCase):
    async def test_relay_binary_and_disconnect(self):
        app = Gateway(HOST)
        await app.sync({0:CID},'127.0.0.1')
        self.addAsyncCleanup(app.sync,{})
        port = app.servers[0][1].sockets[0].getsockname()[1]
        script = 'import os\nos.write(1,b"SSH-2.0-Test\\r\\n")\nwhile b:=os.read(0,4096):os.write(1,b)'
        with patch('cloud.gateway.command', return_value=[sys.executable,'-c',script]):
            r,w = await asyncio.open_connection('127.0.0.1',port)
            self.addCleanup(w.close)
            self.assertEqual(await asyncio.wait_for(r.readline(),3),b'SSH-2.0-Test\r\n')
            data = bytes(range(256))*1000
            w.write(data)
            self.assertEqual(await asyncio.wait_for(r.readexactly(len(data)),3),data)
            tasks = list(app.clients)
            await app.sync({})
            self.assertEqual(await asyncio.wait_for(r.read(),3),b'')
            await asyncio.gather(*tasks,return_exceptions=True)
            self.assertFalse(app.clients)

    async def test_shared_listener_requires_proxy_and_ssh(self):
        app = Gateway(HOST)
        header = b'PROXY TCP4 192.0.2.5 192.0.2.4 2222 443\r\n'
        reader = asyncio.StreamReader()
        reader.feed_data(header+b'SSH-2.0-OpenSSH\r\n')
        self.assertEqual(await app.shared_client(reader),('192.0.2.5',b'SSH-2.0-'))
        self.assertEqual(await reader.readline(),b'OpenSSH\r\n')
        for data in [b'SSH-2.0-Test\r\n',header+b'GET / HTTP/1.1\r\n']:
            reader = asyncio.StreamReader()
            reader.feed_data(data)
            with self.assertRaises(ValueError):
                await app.shared_client(reader)

    async def test_connection_budget(self):
        app = Gateway(HOST)
        for _ in range(6): self.assertTrue(app.admit('example'))
        self.assertFalse(app.admit('example'))
