"""Restricted SSH endpoint, installed together with remote.py on the GPU host."""
import ipaddress
import json
import re
import sys

if __package__:
    from . import remote
else:  # Installed as standalone helpers on the node.
    import remote


def validate(req, address):
    action = req.get('action')
    if action == 'inspect':
        return {'action': action}
    if action == 'create':
        if (not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,47}', req['name'])
                or not re.fullmatch(r'GPU-[a-fA-F0-9-]{36}', req['gpu'])
                or req['host'] != str(ipaddress.IPv4Address(address))
                or type(req['port']) is not int or not 22000 <= req['port'] <= 22999):
            raise ValueError('Invalid container parameters')
        result = {key:req[key] for key in ('action','name','gpu','host','port')}
        if req.get('internal') is True:
            result['internal'] = True
        return result
    if action in ('start','stop','reset','restart','rm') and re.fullmatch('[0-9a-f]{64}',req['id']):
        return {'action':action, 'id':req['id']}
    raise ValueError('Invalid action')


if __name__ == '__main__':
    try:
        request = validate(json.loads(sys.stdin.buffer.read(4097)), sys.argv[1])
    except (ValueError, TypeError, KeyError, AttributeError):
        sys.exit('请求参数不正确')
    remote.main(request)
