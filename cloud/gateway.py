"""TCP relay. Only the console writes routes. SSH authentication stays in sshd."""
import asyncio
from collections import deque
import ipaddress
import hashlib
import json
import os
from pathlib import Path
import re
import time

PORTS = range(44607, 44617)
TTL = 75


def read_routes(path):
    try:
        data = json.loads(path.read_bytes())
        if not 0 <= time.time() - data['updated'] < TTL:
            return {}
        return {int(port): cid for port, cid in data['routes'].items()
                if (int(port) == 443 or int(port) in PORTS) and isinstance(cid,str) and re.fullmatch('(?:[0-9a-f]{64}:)?[0-9a-f]{64}', cid)}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def command(host, cid):
    return ['ssh', '-T', '-F', '/dev/null', '-i', '/gateway/id_ed25519',
            '-o', 'ProxyCommand=/bin/nc -U /relay/ssh.sock', '-o', 'IdentitiesOnly=yes',
            '-o', 'UserKnownHostsFile=/gateway/known_hosts', '-o', 'StrictHostKeyChecking=yes',
            '-o', 'BatchMode=yes', '-o', 'ClearAllForwardings=yes', '-o', 'ConnectTimeout=6',
            '-o', 'ServerAliveInterval=20', '-o', 'ServerAliveCountMax=3',
            'autogpu-node@'+host, 'connect', cid]


async def pump(reader, writer):
    while block := await reader.read(65536):
        writer.write(block)
        await writer.drain()


class Gateway:
    def __init__(self, host=None):
        self.host = str(ipaddress.IPv4Address(host)) if host else None
        self.servers = {}
        self.clients = {}
        self.waiters = {}
        self.available = asyncio.Event()
        self.attempts = deque(maxlen=120)

    def admit(self, ip):
        now = time.monotonic()
        while self.attempts and self.attempts[0][0] < now-60:
            self.attempts.popleft()
        if (len(self.clients) >= 32 or len(self.attempts) >= 120
                or sum(source == ip for _, source in self.attempts) >= 20
                or sum(t > now-1 for t, _ in self.attempts) >= 6):
            return False
        self.attempts.append((now, ip))
        return True

    async def shared_client(self, reader):
        # Only Nginx can reach this Compose-internal port. It prepends PROXY v1.
        fields = (await reader.readuntil(b'\r\n')).split()
        if len(fields) != 6 or fields[:2] not in ([b'PROXY',b'TCP4'], [b'PROXY',b'TCP6']):
            raise ValueError('invalid proxy header')
        ip = str(ipaddress.ip_address(fields[2].decode('ascii')))
        prefix = await reader.readexactly(8)
        if prefix != b'SSH-2.0-':
            raise ValueError('not SSH')
        return ip, prefix

    async def agent(self, reader, writer):
        # Only the nginx /agent/ssh location forwards upgrades here. One HTTP
        # request is paired with one authorized instance, never a host/port.
        owned = False
        pending = None
        try:
            headers = await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), 5)
            auth = re.findall(rb'(?im)^authorization: Bearer ([0-9a-f]{64})\r$', headers)
            if (not headers.startswith(b'GET /agent/ssh HTTP/1.1\r\n') or len(auth) != 1
                    or not re.search(rb'(?im)^upgrade: autogpu-ssh\r$', headers)):
                return
            channel = hashlib.sha256(auth[0]).hexdigest()
            if not any(r.startswith(channel+':') for r, _ in self.servers.values()):
                writer.write(b'HTTP/1.1 204 No Content\r\nConnection: close\r\n\r\n')
                await writer.drain()
                return
            if channel in self.waiters:
                return
            pending = asyncio.get_running_loop().create_future()
            self.waiters[channel] = (pending, reader, writer)
            self.available.set()
            try:
                await asyncio.wait_for(asyncio.shield(pending), 20)
            except asyncio.TimeoutError:
                if not pending.done():
                    writer.write(b'HTTP/1.1 204 No Content\r\nConnection: close\r\n\r\n')
                    await writer.drain()
            owned = pending.done()
        except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass
        finally:
            if pending and self.waiters.get(channel, (None,))[0] is pending:
                del self.waiters[channel]
            if not owned:
                writer.close()

    async def pair(self, route):
        channel, cid = route.split(':')
        while True:
            waiter = self.waiters.pop(channel, None)
            if waiter:
                pending, reader, writer = waiter
                if not reader.at_eof() and not writer.is_closing():
                    writer.write(b'HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\n'
                                 b'Upgrade: autogpu-ssh\r\nX-Container: '+cid.encode()+b'\r\n\r\n')
                    pending.set_result(True)
                    return reader, writer
                writer.close()
            self.available.clear()
            await self.available.wait()

    async def connect(self, port, cid, reader, writer):
        task = asyncio.current_task()
        proc = upstream = None
        pumps = []
        try:
            if port == 443:
                ip, prefix = await asyncio.wait_for(self.shared_client(reader), 5)
            else:
                ip, prefix = writer.get_extra_info('peername')[0], b''
            if self.servers.get(port, (None,))[0] != cid or not self.admit(ip):
                return
            self.clients[task] = port
            # Do not pass untrusted bytes to a node until the instance SSH banner arrives.
            if ':' in cid:
                source, upstream = await asyncio.wait_for(self.pair(cid), 12)
                sink = upstream
            else:
                proc = await asyncio.create_subprocess_exec(*command(self.host, cid),
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL)
                source, sink = proc.stdout, proc.stdin
            banner = await asyncio.wait_for(source.readline(), 15)
            if not banner.startswith(b'SSH-2.0-') or len(banner) > 255:
                print('Instance SSH unavailable on port', port)
                return
            writer.write(banner)
            sink.write(prefix)
            pumps = [asyncio.create_task(pump(reader, sink)),
                     asyncio.create_task(pump(source, writer))]
            await asyncio.wait(pumps, return_when=asyncio.FIRST_COMPLETED)
        except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ValueError):
            pass
        finally:
            self.clients.pop(task, None)
            writer.close()
            for job in pumps:
                job.cancel()
            await asyncio.gather(*pumps, return_exceptions=True)
            if upstream:
                upstream.close()
            if proc and proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.communicate()

    async def sync(self, routes, bind='0.0.0.0'):
        # A bare container ID belongs to the optional SSH relay, never to an agent.
        if not self.host:
            routes = {port: cid for port, cid in routes.items() if ':' in cid}
        for port, (cid, server) in list(self.servers.items()):
            if routes.get(port) != cid:
                del self.servers[port]
                server.close()
                for task, active in list(self.clients.items()):
                    if active == port:
                        task.cancel()
                await server.wait_closed()
        for port, cid in routes.items():
            if port not in self.servers:
                async def handler(reader, writer, p=port, c=cid):
                    await self.connect(p, c, reader, writer)
                server = await asyncio.start_server(handler, bind, 4443 if port == 443 else port, backlog=32)
                self.servers[port] = (cid, server)


async def main():
    gateway = Gateway(os.environ.get('AUTOGPU_RELAY_HOST'))
    listener = await asyncio.start_server(gateway.agent, '0.0.0.0', 8789, limit=8192)
    while listener.is_serving():
        await gateway.sync(read_routes(Path('/routes/active.json')))
        await asyncio.sleep(0.3)


if __name__ == '__main__':
    asyncio.run(main())
