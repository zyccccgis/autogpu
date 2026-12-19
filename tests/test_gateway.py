import asyncio
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from node.runtime.bridge import target
from cloud.gateway import Gateway, read_routes, TTL
from node.runtime import remote

CID = 'b'*64
ROUTE = 'a'*64 + ':' + CID


class RoutesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/'active.json'

    def test_stale_or_invalid_routes_fail_closed(self):
        for updated, routes in [(time.time()-TTL-1, {44607:ROUTE}),
                                (time.time(), {22:ROUTE, 44607:CID, 44616:'-p22'})]:
            self.path.write_text(json.dumps(dict(updated=updated,routes=routes)))
            self.assertFalse(read_routes(self.path))

    @patch('node.runtime.bridge.subprocess.check_output')
    def test_node_accepts_only_managed_container_ids(self, inspect):
        info = dict(Id=CID,Config=dict(Image=remote.IMAGE, Labels={'io.autogpu.managed':'1'}),
                    State=dict(Status='running'),HostConfig=dict(NetworkMode='bridge'))
        inspect.return_value = json.dumps([info])
        self.assertEqual(target(CID),CID)
        for cmd in ['autogpu', 'connect 127.0.0.1:22',CID+';true','b']:
            with self.assertRaises(ValueError): target(cmd)
        for update in [dict(Id='a'*64),dict(State=dict(Status='exited')),
                       dict(HostConfig=dict(NetworkMode='host')),dict(Config=dict(Labels={}))]:
            inspect.return_value = json.dumps([dict(info,**update)])
            with self.assertRaises(ValueError): target(CID)


class GatewayTest(unittest.IsolatedAsyncioTestCase):
    async def test_shared_listener_requires_proxy_and_ssh(self):
        app = Gateway()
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
        app = Gateway()
        for _ in range(6): self.assertTrue(app.admit('example'))
        self.assertFalse(app.admit('example'))
