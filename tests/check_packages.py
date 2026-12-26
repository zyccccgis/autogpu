"""Check the two release artifacts without extracting files or running binaries."""
from io import BytesIO
from pathlib import Path
import tarfile


def files(archive):
    result = {}
    for item in archive:
        assert not (item.uname or item.gname or item.pax_headers or item.uid or item.gid), item.name
        if item.isdir():
            continue
        name = item.name.removeprefix('./')
        assert item.isfile() and name not in result, name
        assert not name.startswith('/') and '..' not in Path(name).parts, name
        assert not {'.env', '.runtime', '.data', '.git', '__pycache__'} & set(Path(name).parts), name
        result[name] = archive.extractfile(item).read()
    return result


with tarfile.open('dist/cloud.tar.gz') as archive:
    cloud = files(archive)
for path, content in cloud.items():
    assert content == Path(path).read_bytes(), path
bundle = cloud['dist/agent-linux-amd64.tar.gz']
with tarfile.open(fileobj=BytesIO(bundle)) as archive:
    node = files(archive)
assert set(node) == {'autogpu-agent', 'autogpu-agent.service', 'install.sh', 'LICENSE', 'storage.py', 'autogpu-storage.service',
                     'node.py', 'remote.py', 'bridge.py', 'images/Dockerfile', 'images/entrypoint.sh'}
assert node['autogpu-agent'][:6] == b'\x7fELF\x02\x01' and node['autogpu-agent'][18:20] == b'\x3e\x00'
assert b'ListenAddress=127.0.0.1' in node['images/entrypoint.sh']
assert not any(path.startswith('node/') for path in cloud)
for helper in ('remote.py', 'node.py', 'bridge.py', 'storage.py'):
    assert node[helper] == (Path('node/runtime') / helper).read_bytes()
assert cloud['cloud/static/index.html'] and cloud['cloud/static/login.html'] and cloud['cloud/static/LUCIDE-LICENSE']
print('Cloud and Linux amd64 node packages OK')
