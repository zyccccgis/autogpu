import argparse
import base64
import hmac
import hashlib
import json
import os
import secrets
import threading
import time
import traceback
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, urlsplit
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .control import Control

ROOT = Path(__file__).resolve().parent
ASSETS = {'/':('index.html','text/html'),'/app.js':('app.js','text/javascript'),
          '/style.css':('style.css','text/css'),'/icons.svg':('icons.svg','image/svg+xml')}


DATA = ROOT.parent / '.data'
BUNDLE = ROOT.parent / 'dist' / 'agent-linux-amd64.tar.gz'
SESSION_AGE = 12 * 60 * 60
SESSION_COOKIE = '__Host-autogpu'


def credentials(username, password):
    return b'Basic ' + base64.b64encode(f'{username}:{password}'.encode())


class Sessions:
    def __init__(self):
        self.lock = threading.Lock()
        self.expiry = {}

    def create(self):
        token = secrets.token_urlsafe(32)
        now = time.monotonic()
        with self.lock:
            self.expiry = {key: end for key, end in self.expiry.items() if end > now}
            if len(self.expiry) >= 128:
                del self.expiry[next(iter(self.expiry))]
            self.expiry[token] = now + SESSION_AGE
        return token

    def valid(self, header):
        cookie = SimpleCookie(header).get(SESSION_COOKIE)
        with self.lock:
            return bool(cookie and self.expiry.get(cookie.value, 0) > time.monotonic())


class Handler(BaseHTTPRequestHandler):
    def send(self, code, value, mime='application/json', headers=None):
        body = value if isinstance(value, bytes) else json.dumps(value).encode()
        self.send_response(code)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header('Content-Type', mime+'; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Cache-Control','no-store')
        self.send_header('Content-Security-Policy',"default-src 'self'; frame-ancestors 'none'; style-src 'self' 'unsafe-inline'; base-uri 'none'; form-action 'self'")
        self.end_headers()
        self.wfile.write(body)

    def login_page(self, failed=False):
        page = (ROOT / 'static' / 'login.html').read_bytes()
        if failed:
            page = page.replace(b'role="alert" hidden', b'role="alert"')
        self.send(401 if failed else 200, page, 'text/html')

    def login(self):
        if (self.headers.get('Origin') != self.server.origin or
                self.headers.get_content_type() != 'application/x-www-form-urlencoded'):
            return self.send(403, {'error':'请求来源无效'})
        length = int(self.headers.get('Content-Length', 0))
        if not 0 < length <= 8192:
            raise ValueError('请求大小无效')
        fields = parse_qs(self.rfile.read(length).decode(), max_num_fields=2)
        username = fields.get('username', [''])[0]
        password = fields.get('password', [''])[0]
        if username != 'admin' or not hmac.compare_digest(credentials(username, password), self.server.auth):
            return self.login_page(failed=True)
        token = self.server.sessions.create()
        cookie = f'{SESSION_COOKIE}={token}; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age={SESSION_AGE}'
        self.send(303, b'', headers={'Location': '/', 'Set-Cookie': cookie})

    def handle_request(self):
        host = self.headers.get('Host','')
        origin = self.server.origin
        if host != urlsplit(origin).netloc:
            return self.send(403, {'error':'请求地址无效'})
        if self.path == '/agent/linux-amd64.tar.gz' and self.command=='GET' and BUNDLE.is_file():
            return self.send(200,BUNDLE.read_bytes(),'application/gzip')
        if self.command=='POST' and self.path in ('/agent/enroll','/agent/poll','/agent/result'):
            auth = self.headers.get('Authorization','')
            if not auth.startswith('Bearer '):
                return self.send(403,{'error':'需要节点凭证'})
            length = int(self.headers.get('Content-Length',0))
            if not 0 < length <= 524288:
                raise ValueError('请求大小无效')
            body = json.loads(self.rfile.read(length))
            if not isinstance(body,dict):
                raise ValueError('请求格式无效')
            try:
                reply = self.server.control.agents.handle(self.path[7:],auth[7:],body)
            except PermissionError:
                return self.send(403,{'error':'凭证无效或已过期'})
            return self.send(200,reply)
        if self.command == 'POST' and self.path == '/login':
            return self.login()
        if self.command == 'GET' and self.path in ('/style.css', '/icons.svg'):
            name, mime = ASSETS[self.path]
            return self.send(200, (ROOT/'static'/name).read_bytes(), mime)
        auth = self.headers.get('Authorization', '').encode()
        if not hmac.compare_digest(auth, self.server.auth) and not self.server.sessions.valid(
                self.headers.get('Cookie', '')):
            if self.command == 'GET' and self.path == '/':
                return self.login_page()
            return self.send(401, {'error':'需要管理员登录'})
        control = self.server.control
        if self.command=='GET':
            if self.path in ASSETS:
                name,mime = ASSETS[self.path]
                return self.send(200,(ROOT/'static'/name).read_bytes(),mime)
            if self.path=='/api/state':
                return self.send(200,control.view())
        elif self.path=='/api/action':
            if self.headers.get('Origin') != origin or self.headers.get_content_type()!='application/json':
                return self.send(403, {'error':'请求来源无效'})
            length = int(self.headers.get('Content-Length',0))
            if not 0<length<=8192:
                raise ValueError('请求大小无效')
            req = json.loads(self.rfile.read(length))
            if not isinstance(req,dict) or not isinstance(req.get('action'),str):
                raise ValueError('请求格式无效')
            result = control.command(req)
            response = control.view()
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
    parser.add_argument('--port',type=int,default=8787)
    args = parser.parse_args()
    origin = os.environ.get('AUTOGPU_ORIGIN','')
    gateway_host = os.environ.get('AUTOGPU_SSH_HOST')
    url = urlsplit(origin)
    if url.scheme != 'https' or not url.hostname or origin != 'https://'+url.netloc:
        parser.error('请配置 HTTPS 来源 AUTOGPU_ORIGIN')
    if not gateway_host or not BUNDLE.is_file():
        parser.error('请设置 AUTOGPU_SSH_HOST 并构建 Agent 安装包')
    password_file = os.environ.get('AUTOGPU_PASSWORD_FILE')
    password = Path(password_file).read_text().strip() if password_file else os.environ.get('AUTOGPU_PASSWORD','')
    if len(password)<12:
        parser.error('请设置至少 12 位的管理员密码')
    auth = credentials('admin', password)
    os.umask(0o077)
    DATA.mkdir(exist_ok=True)
    server = ThreadingHTTPServer(('0.0.0.0',args.port),Handler)
    server.origin = origin
    server.auth = auth
    server.sessions = Sessions()
    server.control = Control(DATA/'live.db', gateway_host=gateway_host, routes=Path('/routes/active.json'))
    threading.Thread(target=poll,args=(server.control,),daemon=True).start()
    print('AutoGPU',origin,flush=True)
    server.serve_forever()
