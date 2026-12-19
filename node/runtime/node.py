"""Validate tasks received by the local Agent before running Docker commands."""
import json
import re
import sys

if __package__:
    from . import remote
else:  # Installed as standalone helpers on the node.
    import remote


def validate(req):
    action = req.get('action')
    if action == 'inspect' and set(req) == {'action'}:
        return req
    if action == 'create' and set(req) == {'action', 'name', 'gpu'}:
        if (re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,47}', req['name'])
                and re.fullmatch(r'GPU-[a-fA-F0-9-]{36}', req['gpu'])):
            return req
    if action in ('start','stop','reset','restart','rm') and set(req) == {'action', 'id'}:
        if re.fullmatch('[0-9a-f]{64}',req['id']):
            return req
    raise ValueError('Invalid action or parameters')


if __name__ == '__main__':
    try:
        request = validate(json.loads(sys.stdin.buffer.read(4097)))
    except (ValueError, TypeError, KeyError, AttributeError):
        sys.exit('请求参数不正确')
    remote.main(request)
