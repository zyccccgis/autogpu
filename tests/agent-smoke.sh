#!/bin/bash
set -euo pipefail
# Isolated smoke test. No host Docker socket, real GPUs, or public ports inside the lab.
cd "$(dirname "$0")/.."
mode=${1:-pool}
mkdir -p .runtime
scripts/package.sh
python3 tests/check_packages.py
t=$(mktemp -d "$PWD/.runtime/it.XXXXXX"); net=autogpu-test-$$
cleanup() {
  if [ "$?" != 0 ]; then for i in web gateway console agent; do docker logs --tail 12 "$net-$i" || true; done; fi
  docker rm -f "$net-web" "$net-gateway" "$net-console" "$net-agent" >/dev/null 2>&1 || true
  docker network rm "$net" >/dev/null || true
  rm -rf -- "$t"
}
trap cleanup EXIT
mkdir -p "$t"/{routes,console,agent,certs/live/autogpu}
tar -xzf dist/cloud.tar.gz -C "$t/console/"
tar -xzf "$t/console/dist/agent-linux-amd64.tar.gz" -C "$t/agent/"
if [[ $(docker version --format '{{.Server.Arch}}') == arm64 ]]; then
    (cd node/agent; CGO_ENABLED=0 GOOS=linux GOARCH=arm64 go build -o "$t/agent/autogpu-agent" .)
fi
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj '/CN=web' -addext 'subjectAltName=DNS:web' -keyout "$t/certs/live/autogpu/privkey.pem" -out "$t/certs/live/autogpu/fullchain.pem" 2>/dev/null
cp "$t"/certs/live/autogpu/fullchain.pem "$t/agent/ca.pem"
cat > "$t/agent/nvidia-smi" <<'EOF'
#!/bin/sh
echo 'GPU-eeeeeeee-1111-2222-3333-444444444444, NVIDIA Test, 0, 2, 8192, 35, 31'
EOF
cat > "$t/agent/docker" <<'EOF'
#!/usr/bin/python3
import json,sys,pathlib,os
cid='b'*64
state=pathlib.Path('/tmp/state')
op=sys.argv[1]
if op=='ps': print(cid if state.exists() else '')
elif op=='volume' and sys.argv[2]=='ls': pass
elif op=='inspect': print(json.dumps([json.loads(state.read_text())]))
elif op=='run':
    labels=dict(x.split('=',1) for x in sys.argv if x.startswith('io.autogpu.'))
    assert '--publish' not in sys.argv and set(labels) == {'io.autogpu.managed', 'io.autogpu.gpu'}
    state.write_text(json.dumps(dict(Id=cid,Name='/training',Config=dict(Image='autogpu-ssh:1',Labels=labels),HostConfig=dict(NetworkMode='bridge'),State=dict(Status='running'))));print(cid)
elif op=='exec':
    if 'gpu' in sys.argv:
        os.write(1,b'SSH-2.0-Test\r\n')
        while data:=os.read(0,65536): os.write(1,data)
elif op in ('stop','start'):
    data=json.loads(state.read_text());data['State']['Status']='exited' if op=='stop' else 'running';state.write_text(json.dumps(data))
elif op=='rm':
    assert json.loads(state.read_text())['State']['Status']=='exited';state.unlink()
else: raise ValueError(op)
EOF
chmod +x "$t/agent"/{docker,nvidia-smi}
cat > "$t/agent/test.py" <<'EOF'
import base64, json, os, socket, ssl, subprocess,time,urllib.request,urllib.error
ctx=ssl.create_default_context(cafile='ca.pem')
def action(**kw):
    req=urllib.request.Request('https://web/api/action',data=json.dumps(kw).encode(),headers={'Origin':'https://web','Content-Type':'application/json','Authorization':'Basic '+base64.b64encode(b'admin:local-test-admin').decode()})
    try:
        with urllib.request.urlopen(req,context=ctx,timeout=70) as r:return json.load(r)
    except urllib.error.HTTPError as exc:print(exc.read()[:300]);raise
for attempt in range(25):
    try:
        invite=action(action='invite',name='lab-new')['invitation'];break
    except (OSError, KeyError):time.sleep(.5)
else:raise RuntimeError('server not available')
subprocess.run(['./autogpu-agent','register','https://web'],input=invite['token'].encode(),check=True)
proc=subprocess.Popen(['./autogpu-agent'])
n=action(action='refresh')['nodes'][0];print('enrolled',n['name'],n['gpus'][0]['name'])
key=dict(node=n['id'])
reply=action(**key,action='create',gpu=n['gpus'][0]['id'],name='training',public=True)
host,port=('gateway',44607) if os.environ['MODE']=='pool' else ('web',443)
c=reply['nodes'][0]['containers'][0];assert c['publicPort']==port and len(reply['password'])==24;print('create + auto port OK')
stopped=action(**key,action='stop',id=c['id'])
assert stopped['nodes'][0]['containers'][0]['state']=='exited'
assert stopped['nodes'][0]['releaseOnStop'] and stopped['sshPorts']==reply['sshPorts']
assert action(**key,action='start',id=c['id'])['nodes'][0]['containers'][0]==c
time.sleep(1)
with socket.create_connection((host,port),timeout=18) as s:
    s.sendall(b'SSH-2.0-LocalTest\r\n')
    f=s.makefile('rb');assert f.readline()==b'SSH-2.0-Test\r\n';assert f.readline()==b'SSH-2.0-LocalTest\r\n'
    s.sendall(bytes(range(256))*128);assert f.read(32768)==bytes(range(256))*128;print('TLS upgrade + port',port,'+ binary output OK')
    assert not action(**key,action='rm',id=c['id'],confirm='training')['nodes'][0]['containers']
    assert not f.read(1);print('stop + delete + port cleanup OK')
assert action(**key,action='revoke')['nodes'][0]['revoked']
assert proc.wait(timeout=20)==77;print('revoke OK')
EOF
docker network create --internal "$net" >/dev/null
launch(){ name=$1; shift; docker run --detach --network "$net" --network-alias "$name" --name "$net-$name" "$@" >/dev/null; }
# Keep files in the bind mounts removable by the Linux CI runner.
launch console --user "$(id -u):$(id -g)" -v "$t/console:/app" -v "$t/routes:/routes" -w /app -e AUTOGPU_ORIGIN=https://web -e AUTOGPU_SSH_HOST=web -e AUTOGPU_SSH_MODE="$mode" -e AUTOGPU_PASSWORD=local-test-admin python:3.11-slim python3 -Bu -m cloud.server
launch gateway -v "$t/console:/app:ro" -v "$t/routes:/routes:ro" -w /app python:3.11-slim python3 -Bu -m cloud.gateway
launch web -e PUBLIC_IP=web -v "$t/certs:/etc/letsencrypt:ro" -v "$t/console/cloud/nginx/edge.conf.stream-template:/etc/nginx/templates/edge.conf.stream-template:ro" -v "$t/console/cloud/nginx/nginx.conf.template:/etc/nginx/templates/default.conf.template:ro" nginx:stable-alpine
launch agent -e MODE="$mode" -v "$t/agent:/node:ro" -w /node -e SSL_CERT_FILE=/node/ca.pem python:3.11-slim sh -ec 'ln -s /usr/local/bin/python3 /usr/bin/python3; ln -s /node/docker /usr/bin/docker; ln -s /node/nvidia-smi /usr/bin/nvidia-smi; mkdir /var/lib/autogpu-agent; python3 -u test.py'
docker logs -f "$net-agent"
test "$(docker wait "$net-agent")" = 0
