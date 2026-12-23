import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from node.runtime import remote, storage


class StorageTest(unittest.TestCase):
    def test_invalid_or_unavailable_capacity(self):
        with patch.object(storage,'inventory',return_value=dict(availableGiB=4,disks=[])), \
                patch.object(storage,'run') as run:
            for size in [True, 0, -1, 5, 1.5, '1', 16385]:
                with self.subTest(size=size), self.assertRaises(ValueError):
                    storage.create('test',size)
            with self.assertRaises(ValueError):
                storage.handle(dict(action='delete',disk='../data'))
            run.assert_not_called()

    def test_partial_growth_retry_does_not_truncate(self):
        # Use KiB-sized fixtures instead of mounting a filesystem in unit tests.
        with tempfile.TemporaryDirectory() as root, patch.object(storage,'ROOT',Path(root)), \
                patch.object(storage,'GIB',1024), patch.object(storage,'mount'), \
                patch.object(storage,'run') as run:
            disk = 'autogpu-' + '0'*32
            directory = Path(root) / disk
            directory.mkdir()
            (directory / 'mnt').mkdir()
            image = directory / 'disk.img'
            image.write_bytes(b'x'*1024)
            storage.save(directory,dict(id=disk,name='training',capacityGiB=1))
            run.side_effect = ['/dev/loop4','/dev/loop4: image','',RuntimeError('resize failed')]
            with self.assertRaises(RuntimeError):
                storage.grow(directory,3)
            entry, = storage.inventory()['disks']
            self.assertEqual((entry['capacityGiB'],entry['pendingGiB']),(1,3))
            with self.assertRaises(ValueError):
                storage.grow(directory,2)
            self.assertEqual(image.stat().st_size,3072)
            run.side_effect = ['/dev/loop4','/dev/loop4: image','','']
            storage.grow(directory,3)
            self.assertEqual(storage.inventory()['disks'],[dict(id=disk,name='training',capacityGiB=3)])
            self.assertEqual(image.read_bytes()[:1024],b'x'*1024)

    def test_binding_uses_managed_source_and_requires_mount(self):
        disk = 'autogpu-'+'a'*32
        gpu = 'GPU-'+'e'*36
        state = dict(gpus=[dict(id=gpu)], disks=[dict(id=disk,capacityGiB=50)],containers=[])
        with patch.object(remote,'snapshot',return_value=state), patch.object(storage,'request') as request, \
                patch.object(remote,'run',return_value='container') as run:
            task = dict(action='create',name='instance',gpu=gpu,disk=disk)
            request.side_effect = ValueError('挂载失败')
            with self.assertRaises(ValueError):
                remote.apply(task)
            run.assert_not_called()
            request.side_effect = None
            remote.apply(task)
            request.assert_called_with('ensure',disk=disk)
            self.assertIn('type=bind,source='+storage.workspace(disk)+',target=/workspace',run.call_args_list[0].args)

    def test_attached_quota_is_detected_and_cannot_be_deleted(self):
        disk = 'autogpu-'+'e'*32
        container = dict(Id='a'*64,Name='/train',Config=dict(Labels={'io.autogpu.gpu':'GPU-1'},Image=remote.IMAGE),
                         State=dict(Status='exited'),Mounts=[dict(Type='bind',Source=storage.workspace(disk),
                         Destination='/workspace')])
        info = dict(disks=[dict(id=disk,name='data',capacityGiB=50)],availableGiB=100)
        with patch.object(remote.os.path,'exists',return_value=True), patch.object(storage,'request',return_value=info) as request, \
                patch.object(remote,'run',side_effect=['GPU-1, NVIDIA Test, 0, 2, 8192, 35, 31','','a'*64,json.dumps([container])]):
            with self.assertRaisesRegex(ValueError,'已绑定'):
                remote.apply(dict(action='deleteDisk',disk=disk))
            request.assert_called_once_with('list')
