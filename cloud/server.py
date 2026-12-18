import argparse
import base64
import hmac
import hashlib
import json
import os
import threading
import time
import traceback
from urllib.parse import urlsplit
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .control import Control

ROOT = Path(__file__).resolve().parent
ASSETS = {'/':('index.html','text/html'),'/app.js':('app.js','text/javascript'),
          '/style.css':('style.css','text/css'),'/icons.svg':('icons.svg','image/svg+xml')}


DATA = ROOT.parent / '.data'
BUNDLE = ROOT.parent / 'dist' / 'agent-linux-amd64.tar.gz'


class Handler(BaseHTTPRequestHandler):
    def send(self, code, value, mime='application/json'):
        body = value if isinstance(value, bytes) else json.dumps(value).encode()
        self.send_response(code)
        if code==401:
            self.send_header('WWW-Authenticate','Basic realm="AutoGPU"')
        self.send_header('Content-Type', mime+'; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Cache-Control','no-store')
        self.send_header('Content-Security-Policy',"default-src 'self'; frame-ancestors 'none'; style-src 'self' 'unsafe-inline'; base-uri 'none'; form-action 'self'")
        self.end_headers()
        self.wfile.write(body)

    def handle_request(self):
        host = self.headers.get('Host','')
        origin = self.server.origin
        allowed = [urlsplit(origin).netloc] if origin else [
            f'{h}:{self.server.server_port}' for h in ('localhost','127.0.0.1')]
        if host not in allowed:
            return self.send(403, {'error':'请求地址无效'})
        if origin and self.path == '/agent/linux-amd64.tar.gz' and self.command=='GET' and BUNDLE.is_file():
            return self.send(200,BUNDLE.read_bytes(),'application/gzip')
        if origin and self.command=='POST' and self.path in ('/agent/enroll','/agent/poll','/agent/result'):
            auth = self.headers.get('Authorization','')
            if not auth.startswith('Bearer '):
                return self.send(403,{'error':'需要节点凭证'})
            length = int(self.headers.get('Content-Length',0))
            if not 0 < length <= 262144:
                raise ValueError('请求大小无效')
            body = json.loads(self.rfile.read(length))
            if not isinstance(body,dict):
                raise ValueError('请求格式无效')
            try:
                reply = self.server.control.agents.handle(self.path[7:],auth[7:],body)
            except PermissionError:
                return self.send(403,{'error':'凭证无效或已过期'})
            return self.send(200,reply)
        auth = self.server.auth
        if auth and not hmac.compare_digest(self.headers.get('Authorization','').encode(),auth):
            return self.send(401, {'error':'需要管理员登录'})
        control = self.server.control
        if self.command=='GET':
            if self.path in ASSETS:
                name,mime = ASSETS[self.path]
                return self.send(200,(ROOT/'static'/name).read_bytes(),mime)
            if self.path=='/api/state':
                return self.send(200,dict(control.view(),agentEnabled=bool(origin and BUNDLE.is_file())))
        elif self.path=='/api/action':
            if self.headers.get('Origin') != (origin or 'http://'+host) or self.headers.get_content_type()!='application/json':
                return self.send(403, {'error':'请求来源无效'})
            length = int(self.headers.get('Content-Length',0))
            if not 0<length<=8192:
                raise ValueError('请求大小无效')
            req = json.loads(self.rfile.read(length))
            if not isinstance(req,dict) or not isinstance(req.get('action'),str):
                raise ValueError('请求格式无效')
            enabled = bool(origin and BUNDLE.is_file())
            if req['action']=='invite' and not enabled:
                raise ValueError('服务端缺少 Agent 安装包或 HTTPS 配置')
            result = control.command(req)
            response = dict(control.view(), agentEnabled=enabled)
            if req['action']=='invite':
                response['invitation'] = dict(result,sha256=hashlib.sha256(BUNDLE.read_bytes()).hexdigest())
            else:
                response['password'] = result
            return self.send(200,response)
        self.send(404,{'error':'未找到'})

    def do_GET(self):
        try:
            self.handle_request()
        except (ValueError, OSError) as error:
            self.send(400,{'error':str(error)})
        except Exception:
            traceback.print_exc()
            self.send(500,{'error':'服务异常，请检查管理端日志'})

    do_POST = do_GET


def poll(control):
    while True:
        try:
            control.refresh()
        except Exception:
            traceback.print_exc()
        time.sleep(15)


if __name__=='__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--demo',action='store_true')
    parser.add_argument('--port',type=int,default=8787)
    args = parser.parse_args()
    origin = os.environ.get('AUTOGPU_ORIGIN','')
    if origin:
        url = urlsplit(origin)
        if args.demo or url.scheme != 'https' or not url.hostname or origin != 'https://'+url.netloc:
            parser.error('公网模式只允许配置 HTTPS 来源，且不可启用演示数据')
    identity, auth = None, None
    if not args.demo:
        password_file = os.environ.get('AUTOGPU_PASSWORD_FILE')
        password = Path(password_file).read_text().strip() if password_file else os.environ.get('AUTOGPU_PASSWORD','')
        identity = Path(os.environ.get('AUTOGPU_IDENTITY','~/.ssh/autogpu')).expanduser()
        if len(password)<12 or not identity.is_file():
            parser.error('请设置至少 12 位的 AUTOGPU_PASSWORD 和有效的 AUTOGPU_IDENTITY 管理密钥路径，或使用 --demo')
        auth = b'Basic '+base64.b64encode(('admin:'+password).encode())
    os.umask(0o077)
    DATA.mkdir(exist_ok=True)
    bind = '0.0.0.0' if origin else '127.0.0.1'
    server = ThreadingHTTPServer((bind,args.port),Handler)
    server.origin = origin
    server.auth = auth
    gateway_host = os.environ.get('AUTOGPU_SSH_HOST') if origin else None
    server.control = Control(DATA/('demo.db' if args.demo else 'live.db'),identity,
        gateway_host, os.environ.get('AUTOGPU_RELAY_HOST'), Path('/routes/active.json') if gateway_host else None)
    if origin and os.environ.get('AUTOGPU_RELAY_HOST'):
        node_host = os.environ['AUTOGPU_RELAY_HOST']
        if not server.control.nodes() and not server.control.view()['events']:
            server.control.insert(os.environ.get('AUTOGPU_RELAY_NAME', 'relay-node'),node_host,'autogpu-node',22,{'containers':[], 'gpus':[]})
            server.control.refresh()
    threading.Thread(target=poll,args=(server.control,),daemon=True).start()
    print('演示模式' if args.demo else '管理模式',origin or f'http://127.0.0.1:{server.server_port}',flush=True)
    server.serve_forever()
