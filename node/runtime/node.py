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
    size = remote.storage.valid_size(req.get('capacityGiB'))
    if (action == 'createDisk' and set(req) == {'action', 'name', 'capacityGiB'}
            and size and re.fullmatch(remote.NAME, req['name'])):
        return req
    if (action == 'resizeDisk' and set(req) == {'action', 'disk', 'capacityGiB'}
            and size and re.fullmatch(remote.DISK_ID, req['disk'])):
        return req
    if action == 'deleteDisk' and set(req) == {'action', 'disk'} and re.fullmatch(remote.DISK_ID, req['disk']):
        return req
    if action == 'create' and set(req) - {'disk', 'newDisk', 'capacityGiB'} == {'action', 'name', 'gpu'}:
        if (re.fullmatch(remote.NAME, req['name'])
                and re.fullmatch(r'GPU-[a-fA-F0-9-]{36}', req['gpu'])
                and not ('disk' in req and 'newDisk' in req)
                and ('disk' not in req or re.fullmatch(remote.DISK_ID, req['disk']))
                and (('newDisk' in req and size and re.fullmatch(remote.NAME, req['newDisk']))
                     or ('newDisk' not in req and 'capacityGiB' not in req))):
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
