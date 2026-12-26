import http.client
import threading
import unittest
from unittest.mock import Mock
from urllib.parse import urlencode
from http.server import ThreadingHTTPServer

from node.runtime.node import validate
from cloud.server import Handler, Sessions, credentials


class DeploymentTest(unittest.TestCase):
    def test_node_restricts_actions(self):
        good = dict(action='create', gpu='GPU-'+'a'*36, name='torch-1')
        self.assertEqual(validate(good), good)
        for update in [dict(host='0.0.0.0'), dict(name='--privileged'), dict(port=22), dict(internal=True),
                       dict(image='another'), dict(action='exec'), dict(action='rm', id='not-an-id')]:
            with self.subTest(update=update), self.assertRaises(ValueError):
                validate(dict(good, **update))

    def test_web_auth_and_origin(self):
        server = ThreadingHTTPServer(('127.0.0.1',0), Handler)
        server.origin = 'https://example.test'
        server.auth = credentials('admin', 'test-password+&')
        server.sessions = Sessions()
        server.control = Mock()
        server.control.view.return_value = {'nodes':[]}
        server.control.command.return_value = None
        worker = threading.Thread(target=server.serve_forever,daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        def request(path, body=None, **headers):
            conn = http.client.HTTPConnection(*server.server_address,timeout=2)
            self.addCleanup(conn.close)
            conn.request('GET' if body is None else 'POST', path, body, {'Host':'example.test', **headers})
            return conn.getresponse()
        def post(**headers):
            return request('/api/action','{"action":"refresh"}',
                           **{'Content-Type':'application/json', **headers}).status
        auth = {'Authorization':server.auth.decode()}
        self.assertEqual(post(),401)
        self.assertEqual(post(Host='localhost', **auth),403)
        self.assertEqual(post(Origin='http://example.test',**auth),403)
        server.control.command.assert_not_called()
        self.assertEqual(post(Origin=server.origin, **auth),200)
        self.assertIn(b'name="password"', request('/').read())
        self.assertEqual(request('/api/state').status, 401)
        form = {'Content-Type':'application/x-www-form-urlencoded', 'Origin':server.origin}
        bad = request('/login', 'username=admin&password=wrong', **form)
        self.assertEqual(bad.status, 401)
        self.assertIsNone(bad.getheader('WWW-Authenticate'))
        self.assertIsNone(bad.getheader('Set-Cookie'))
        body = urlencode(dict(username='admin', password='test-password+&'))
        self.assertEqual(request('/login', body, **dict(form,Origin='https://other.test')).status,403)
        login = request('/login', body, **form)
        self.assertEqual(login.status, 303)
        cookie = login.getheader('Set-Cookie')
        for flag in ('Secure','HttpOnly','SameSite=Strict','Path=/'):
            self.assertIn(flag, cookie)
        session = {'Cookie': cookie.split(';')[0]}
        self.assertEqual(request('/api/state', **session).status, 200)
        self.assertEqual(post(Origin=server.origin, **session), 200)
        self.assertEqual(post(Origin='https://other.test', **session), 403)
        server.sessions = Sessions()
        self.assertEqual(request('/api/state', **session).status, 401)

    def test_disk_requests_are_scoped(self):
        create = dict(action='create', gpu='GPU-'+'a'*36, name='torch-1')
        disk = 'autogpu-'+'5'*32
        for req in [dict(create, disk=disk), dict(create,newDisk='training',capacityGiB=50),
                    dict(action='createDisk', name='training',capacityGiB=100),
                    dict(action='resizeDisk',disk=disk,capacityGiB=200),dict(action='deleteDisk',disk=disk)]:
            self.assertEqual(validate(req), req)
        for req in [dict(create,disk='/home'),dict(create,capacityGiB=1),dict(create,newDisk='training'),
                    dict(create,newDisk='a',capacityGiB=True),dict(create,newDisk='a',capacityGiB=-1),
                    dict(action='resizeDisk',disk=disk,capacityGiB=0),dict(create,newDisk='a,b'),dict(create,newDisk='a',disk=disk),
                    dict(action='deleteDisk',disk='some-volume'),dict(action='createDisk',name='../')]:
            with self.subTest(req=req), self.assertRaises(ValueError):
                validate(req)
