"""Create portable release archives without local user names, xattrs or timestamps."""
import gzip
from pathlib import Path
import sys
import tarfile


def pack(output, root, names):
    with open(output, 'wb') as raw, gzip.GzipFile(filename='', mode='wb', fileobj=raw, mtime=0) as gz:
        with tarfile.open(fileobj=gz, mode='w', format=tarfile.USTAR_FORMAT) as archive:
            for name in sorted(names):
                path = root / name
                if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(root):
                    raise ValueError(f'Expected a regular file under the staging directory: {name}')
                info = tarfile.TarInfo(name)
                info.size = path.stat().st_size
                info.mode = 0o755 if path.stat().st_mode & 0o111 else 0o644
                with path.open('rb') as source:
                    archive.addfile(info, source)


if __name__ == '__main__':
    pack(sys.argv[1], Path(sys.argv[2]).resolve(), sys.argv[3:])
