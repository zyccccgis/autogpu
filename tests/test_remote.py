import unittest
from unittest.mock import patch

from node.runtime import remote


class RuntimeTest(unittest.TestCase):
    def setUp(self):
        self.make = dict(action='create', name='test-instance', gpu='GPU-'+'f'*36)
        self.empty = dict(gpus=[dict(id=self.make['gpu']), dict(id='GPU-'+'a'*36)], containers=[], disks=[])

    def test_stopped_container_releases_card_but_keeps_name(self):
        stopped = dict(id='d'*64, name=self.make['name'], gpu=self.make['gpu'], state='exited')
        data = dict(self.empty, containers=[stopped])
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
        run.side_effect = ['GPU-1234, NVIDIA RTX 3090, 82, 4000, 24576, 50, 179.5','','']
        result = remote.snapshot()
        self.assertEqual(result['gpus'][0]['power'], 180)
        self.assertEqual(result['gpus'][0]['util'], 82)
        self.assertEqual(result['containers'], [])

    def test_start_create_restart_share_exclusivity_check(self):
        a = dict(id='a'*64, name='first', gpu=self.make['gpu'], state='exited')
        b = dict(a, id='b'*64, name='second')
        data = dict(self.empty, containers=[a,b])
        start = dict(action='start', id=a['id'])
        self.assertEqual(remote.check_action(data, start), a)
        for state in ('running','paused','restarting','removing','dead'):
            b['state'] = state
            with self.subTest(state=state), self.assertRaisesRegex(ValueError, 'second'):
                remote.check_action(data, start)
            with self.assertRaisesRegex(ValueError, 'second'):
                remote.check_create(data, self.make)
        b.update(state='running', gpu=data['gpus'][1]['id'])
        self.assertEqual(remote.check_action(data, start), a)
        a.update(state='running')
        self.assertEqual(remote.check_action(data, dict(start,action='restart')), a)
        a.update(gpu='GPU-missing', state='exited')
        with self.assertRaisesRegex(ValueError, '找不到指定显卡'):
            remote.check_action(data, start)

    def test_disk_stays_exclusive_until_container_removal(self):
        disk = dict(id='autogpu-'+'a'*32, name='models')
        stopped = dict(id='a'*64, name='first', gpu=self.make['gpu'], state='exited', disk=disk['id'])
        data = dict(self.empty, disks=[disk], containers=[stopped])
        remote.check_create(data, self.make)
        with self.assertRaisesRegex(ValueError, '已绑定'):
            remote.check_create(data, dict(self.make, disk=disk['id']))
        with self.assertRaisesRegex(ValueError, '同名'):
            remote.create_disk(data, 'models', 50)
        with patch.object(remote, 'snapshot', return_value=data), patch.object(remote,'run') as run:
            with self.assertRaisesRegex(ValueError, '已绑定'):
                remote.apply(dict(action='deleteDisk', disk=disk['id']))
            run.assert_not_called()
        data['containers'].clear()
        remote.check_create(data, dict(self.make, disk=disk['id']))
        with self.assertRaisesRegex(ValueError, '没有此数据盘'):
            remote.check_create(self.empty, dict(self.make, disk=disk['id']))

    @patch('node.runtime.remote.run')
    def test_volume_filter(self, run):
        import json
        disk = 'autogpu-'+'1'*32
        info = dict(Name=disk, Driver='local', Labels={'io.autogpu.disk':'training'})
        for extra in [dict(Options={'device':'/'}), dict(Driver='other'), dict(Labels={})]:
            run.side_effect = [disk,json.dumps([dict(info,**extra)])]
            self.assertEqual(remote.list_disks(), [])
