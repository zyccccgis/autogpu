import unittest
from unittest.mock import patch

from node.runtime import remote


class RuntimeTest(unittest.TestCase):
    def setUp(self):
        self.make = dict(action='create', name='test-instance', gpu='GPU-'+'f'*36)
        self.empty = dict(gpus=[dict(id=self.make['gpu']), dict(id='GPU-'+'a'*36)], containers=[])

    def test_stopped_container_reserves_card_and_name(self):
        stopped = dict(id='d'*64, name=self.make['name'], gpu=self.make['gpu'], state='exited')
        data = dict(self.empty, containers=[stopped])
        with self.assertRaisesRegex(ValueError, '已分配'):
            remote.check_create(data, dict(self.make, name='other'))
        with self.assertRaisesRegex(ValueError, '名称已占用'):
            remote.check_create(data, dict(self.make, gpu=data['gpus'][1]['id']))
        with self.assertRaisesRegex(ValueError, '找不到指定显卡'):
            remote.check_create(data, dict(self.make, gpu='GPU-unknown'))
        with self.assertRaises(ValueError):
            remote.check_action(data, dict(action='reset', id=stopped['id']))
        self.assertEqual(remote.check_action(data, dict(action='rm', id=stopped['id'])), stopped)
        remote.check_create(self.empty, self.make)

    @patch('node.runtime.remote.run')
    @patch('node.runtime.remote.snapshot')
    def test_remote_sets_password_via_stdin(self, snapshot, run):
        snapshot.return_value = self.empty
        run.return_value = 'new-container-id'
        response = remote.apply(self.make)
        password = response['password']
        self.assertNotIn('--publish', run.call_args_list[0].args)
        self.assertIn('device='+self.make['gpu'], run.call_args_list[0].args)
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
