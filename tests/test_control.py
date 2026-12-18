import json
import unittest
from unittest.mock import patch

from node.runtime import remote
from cloud.control import Control


class ConsoleTest(unittest.TestCase):
    def setUp(self):
        self.app = Control(':memory:')
        self.addCleanup(self.app.db.close)
        self.make = dict(action='create', node=1, name='test-instance', gpu='GPU-DEMO-1-3', port=22009)

    def test_login_password_is_returned_only_on_creation_and_rotation(self):
        secret = self.app.command(self.make)
        self.assertEqual(len(secret), 24)
        container = self.app.nodes()[0]['containers'][-1]
        req = dict(node=1, id=container['id'])
        new = self.app.command(dict(req, action='reset'))
        self.assertNotEqual(secret, new)
        self.assertIsNone(self.app.command(dict(req, action='restart')))
        for pw in [secret, new]:
            self.assertNotIn(pw, json.dumps(self.app.view()))
            self.assertNotIn(pw, '\n'.join(self.app.db.iterdump()))

    def test_stopped_container_reserves_card(self):
        self.app.command(self.make)
        req = dict(node=1, id=self.app.nodes()[0]['containers'][-1]['id'])
        self.app.command(dict(req, action='stop'))
        with self.assertRaisesRegex(ValueError, '已分配'):
            self.app.command(dict(self.make, name='other', port=22010))
        with self.assertRaises(ValueError):
            self.app.command(dict(req, action='reset'))
        self.app.command(dict(req, action='rm'))
        self.assertTrue(self.app.command(self.make))

    def test_reject_conflicts_and_bad_targets(self):
        for req in [dict(self.make, port=22001), dict(self.make, port=22),
                    dict(self.make, gpu='GPU-unknown'), dict(self.make, name='bad name'),
                    dict(action='stop', node=1, id='unmanaged'), dict(action='remove', node=1),
                    dict(action='add',name='bad',host='8.8.8.8',user='ops',port=22)]:
            with self.subTest(req=req), self.assertRaises(ValueError):
                self.app.command(req)

    @patch('cloud.control.ssh')
    def test_live_response_separated_from_snapshot(self, ssh):
        self.app.identity = '/example'
        snapshot = self.app.nodes()[0]
        ssh.return_value = dict(gpus=snapshot['gpus'], containers=[], password='temporary-example')
        self.assertEqual(self.app.command(self.make), 'temporary-example')
        self.assertNotIn('temporary-example', '\n'.join(self.app.db.iterdump()))
        ssh.side_effect = ValueError('offline')
        self.app.refresh()
        self.assertEqual(self.app.nodes()[0]['error'], 'offline')
        with self.assertRaisesRegex(ValueError, '离线'):
            self.app.command(self.make)

    @patch('node.runtime.remote.run')
    @patch('node.runtime.remote.snapshot')
    def test_remote_sets_password_via_stdin(self, snapshot, run):
        snapshot.return_value = self.app.nodes()[0]
        run.return_value = 'new-container-id'
        response = remote.apply(dict(self.make, host='10.2.3.4'))
        password = response['password']
        self.assertIn('10.2.3.4:22009:22', run.call_args_list[0].args)
        self.assertIn('device=GPU-DEMO-1-3', run.call_args_list[0].args)
        self.assertIn('/usr/sbin/chpasswd', run.call_args_list[1].args)
        self.assertEqual(run.call_args_list[1].kwargs, {'stdin': 'gpu:'+password+'\n'})
        for call in run.call_args_list:
            self.assertNotIn(password, str(call.args))

    @patch('node.runtime.remote.run')
    def test_gpu_parsing(self, run):
        run.side_effect = ['GPU-1234, NVIDIA RTX 3090, 82, 4000, 24576, 50, 179.5','']
        result = remote.snapshot()
        self.assertEqual(result['gpus'][0]['power'], 180)
        self.assertEqual(result['gpus'][0]['util'], 82)
        self.assertEqual(result['containers'], [])
