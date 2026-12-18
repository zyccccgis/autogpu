import json
import http.client
import threading
import unittest
from unittest.mock import Mock, patch
from http.server import ThreadingHTTPServer

from cloud.control import ssh
from node.runtime.node import validate
from cloud.server import Handler


class DeploymentTest(unittest.TestCase):
    def test_node_restricts_actions(self):
        ip = '10.1.1.1'
        good = dict(action='create', host=ip, gpu='GPU-'+'a'*36, name='torch-1', port=22000)
        self.assertEqual(validate(dict(good, image='another'), ip), good)
        for update in [dict(host='0.0.0.0'), dict(name='--privileged'), dict(port=22),
                       dict(action='exec'), dict(action='rm', id='not-an-id')]:
            with self.subTest(update=update), self.assertRaises(ValueError):
                validate(dict(good, **update), ip)

    @patch.dict('os.environ', AUTOGPU_RELAY_HOST='10.1.1.1', AUTOGPU_KNOWN_HOSTS='/config/known_hosts')
    @patch('cloud.control.subprocess.run')
    def test_relay_uses_only_json(self, run):
        run.return_value = Mock(returncode=0, stdout='{"gpus":[],"containers":[]}')
        target = dict(host='10.1.1.1', user='autogpu-node', port=22)
        ssh(target, {'action':'inspect'}, '/config/id_ed25519')
        self.assertEqual(json.loads(run.call_args.kwargs['input']), {'action':'inspect'})
        self.assertIn('StrictHostKeyChecking=yes',run.call_args.args[0])
        self.assertIn('ProxyCommand=/bin/nc -U /relay/ssh.sock',run.call_args.args[0])
        with self.assertRaises(ValueError):
            ssh(dict(target,user='root'), {'action':'inspect'}, '/config/id_ed25519')

    def test_web_auth_and_origin(self):
        server = ThreadingHTTPServer(('127.0.0.1',0), Handler)
        server.origin = 'https://example.test'
        server.auth = b'Basic dGVzdA=='
        server.control = Mock()
        server.control.view.return_value = {'demo':False}
        server.control.command.return_value = None
        worker = threading.Thread(target=server.serve_forever,daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        def post(**headers):
            conn = http.client.HTTPConnection(*server.server_address,timeout=2)
            self.addCleanup(conn.close)
            conn.request('POST','/api/action','{"action":"refresh"}',
                         {'Content-Type':'application/json','Host':'example.test',**headers})
            return conn.getresponse().status
        auth = {'Authorization':server.auth.decode()}
        self.assertEqual(post(),401)
        self.assertEqual(post(Host='localhost', **auth),403)
        self.assertEqual(post(Origin='http://example.test',**auth),403)
        server.control.command.assert_not_called()
        self.assertEqual(post(Origin=server.origin, **auth),200)
