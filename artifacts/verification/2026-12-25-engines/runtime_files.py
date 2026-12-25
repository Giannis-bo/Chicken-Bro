"""Hash the private LuaJIT installation, including in-tree library links."""
from pathlib import Path
from hashlib import sha256


def runtime_files(root: Path):
    if root.resolve(strict=True) != root or not root.is_dir():
        raise ValueError('Invalid LuaJIT root')
    files = {}
    for path in sorted(root.rglob('*')):
        target = path.resolve(strict=True)
        if not target.is_relative_to(root) or (path.is_symlink() and not target.is_file()):
            raise ValueError('Unexpected LuaJIT link')
        if target.is_file():
            files[path.relative_to(root).as_posix()] = sha256(target.read_bytes()).hexdigest()
    if 'usr/bin/luajit-new' not in files:
        raise ValueError('Missing LuaJIT')
    return files
