"""Exercise the real Docker lifecycle without requiring an NVIDIA host."""
from pathlib import Path
import secrets
import tempfile
from unittest.mock import patch

from cloud.control import Control
from cloud.gateway import read_routes
from node.runtime import remote
from node.runtime.node import validate


run = remote.run
prefix = 'autogpu-it-' + secrets.token_hex(8)
gpu = 'GPU-' + 'a'*36
image = 'python:3.11-slim'


def lab_run(*args, stdin=None, timeout=25):
    if args[0] == 'nvidia-smi':
        return gpu + ', Test, 0, 0, 8192, 35, 31'
    if args[:2] == ('docker', 'run'):
        # The CPU fixture has no GPU or SSH server. Keep real labels and mounts.
        options = list(args[:-1])
        i = options.index('--gpus')
        del options[i:i+2]
        options = [opt for opt in options if not opt.startswith(('--cpus=', '--memory='))]
        cid = run(*options, '--network=none', image, 'sleep', 'infinity')
        run('docker', 'exec', cid, 'useradd', '-m', 'gpu')
        return cid
    if args[-1] == remote.WAIT_SSH:
        return ''
    if args[:2] == ('docker', 'stop'):
        return run('docker','stop','-t','1',args[-1])
    return run(*args, stdin=stdin, timeout=timeout)


def workflow(app):
    token = app.command(dict(action='invite',name='lab'))['token']
    app.agents.enroll(token, dict(secret=secrets.token_hex(32),data=remote.snapshot()))
    app.agents.request = lambda node, payload: remote.apply(validate(payload))

    def command(action, **kw):
        app.command(dict(action=action,node=1,**kw))
        return app.view()['nodes'][0]

    # Verify existing unbounded volumes survive and can still be reattached.
    volume = 'autogpu-'+secrets.token_hex(16)
    run('docker','volume','create','--label',remote.LABEL+'disk=training',volume)
    app.agents.save(1,remote.snapshot())
    first = command('create',name=prefix+'-a',gpu=gpu,disk=volume)
    disk, = first['disks']
    a, = first['containers']
    assert a['publicPort'] == 44607 and a['disk'] == disk['id']
    run('docker','exec','--user','gpu',a['id'],'sh','-c',
        'echo weights > /workspace/model && echo env > /home/gpu/env')
    assert run('docker','exec','--user','gpu','-e','SSH_TTY=/dev/pts/0',a['id'],
               'bash','-lc','pwd') == '/workspace'
    assert run('docker','exec','--user','gpu','-w','/home/gpu',a['id'],'bash','-lc','pwd') == '/home/gpu'
    stopped = command('stop',id=a['id'])
    assert stopped['containers'][0]['systemUsedBytes'] > 0
    assert not read_routes(app.routes)
    second = command('create',name=prefix+'-b',gpu=gpu)
    b, = [c for c in second['containers'] if c['id'] != a['id']]
    assert b['publicPort'] == 44608 and 'disk' not in b
    assert set(read_routes(app.routes)) == {44608}
    try:
        command('start',id=a['id'])
    except ValueError as err:
        assert b['name'] in str(err)
    else:
        raise AssertionError('GPU allocated twice')
    command('stop',id=b['id'])
    resumed = command('start',id=a['id'])
    current, = [c for c in resumed['containers'] if c['id'] == a['id']]
    assert current['state'] == 'running' and current['publicPort'] == a['publicPort']
    assert current['disk'] == disk['id'] and set(read_routes(app.routes)) == {44607}
    assert run('docker','exec',a['id'],'cat','/home/gpu/env') == 'env'
    assert command('rm',id=a['id'],confirm=a['name'])['disks'] == [disk]
    third = command('create',name=prefix+'-c',gpu=gpu,disk=disk['id'])
    c, = [c for c in third['containers'] if c['id'] != b['id']]
    assert run('docker','exec','--user','gpu',c['id'],'cat','/workspace/model') == 'weights'
    command('rm',id=c['id'],confirm=c['name'])
    command('rm',id=b['id'])
    assert not command('deleteDisk',disk=disk['id'],confirm=disk['name'])['disks']
    print('GPU exclusion, retained SSH ports, container files and remounted Docker volume OK')


with tempfile.TemporaryDirectory() as folder, patch.object(remote,'LABEL',prefix+'.'), \
        patch.object(remote,'IMAGE',image), patch.object(remote,'run',lab_run), \
        patch.dict('os.environ', AUTOGPU_SSH_MODE='pool'):
    app = Control(':memory:',gateway_host='gateway',routes=Path(folder)/'routes.json')
    try:
        workflow(app)
    finally:
        app.db.close()
        for cid in run('docker','ps','-aq','--filter','label='+prefix+'.managed=1').split():
            run('docker','rm','-f',cid)
        for volume in remote.list_disks():
            run('docker','volume','rm',volume['id'])
