"""Descriptor-anchored cleanup of paths acquired by one helper invocation."""

import os
from pathlib import Path
import shutil
import stat


def identity(value):
    return value.st_dev, value.st_ino, stat.S_IFMT(value.st_mode)


class PinnedDirectory:
    def __init__(self, path):
        # Callers resolve intentional input symlinks before acquiring ownership.
        self.path = Path(path).absolute()
        self.chain = [(p, identity(p.lstat())) for p in (*reversed(self.path.parents), self.path)]
        if any(not stat.S_ISDIR(p.lstat().st_mode) for p, _ in self.chain):
            raise OSError("cleanup parent is not a real directory: " + str(self.path))
        self.fd = os.open(self.path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            self.check()
            if identity(os.fstat(self.fd)) != self.chain[-1][1]:
                raise OSError("cleanup directory changed while opening")
        except BaseException:
            self.close()
            raise

    def check(self):
        for path, expected in self.chain:
            if identity(path.lstat()) != expected:
                raise OSError("cleanup parent changed; retained for diagnosis: " + str(path))

    def child_identity(self, name):
        self.check()
        if Path(name).name != name or name in ("", ".", ".."):
            raise OSError("unsafe cleanup child name")
        return identity(os.stat(name, dir_fd=self.fd, follow_symlinks=False))

    def remove(self, name, expected=None, tree=False):
        self.check()
        try:
            actual = self.child_identity(name)
        except FileNotFoundError:
            return
        if expected is not None and actual != expected:
            raise OSError("cleanup child changed; retained for diagnosis: " + name)
        if tree:
            if actual[2] != stat.S_IFDIR or not shutil.rmtree.avoids_symlink_attacks:
                raise OSError("refusing unsafe recursive cleanup: " + name)
            shutil.rmtree(name, dir_fd=self.fd)
        else:
            if actual[2] not in (stat.S_IFREG, stat.S_IFLNK):
                raise OSError("refusing non-file cleanup: " + name)
            os.unlink(name, dir_fd=self.fd)

    def open_regular(self, name, expected=None):
        self.check()
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=self.fd)
        value = os.fstat(fd)
        if not stat.S_ISREG(value.st_mode) or (expected is not None and identity(value) != expected):
            os.close(fd)
            raise OSError("diagnostic file identity changed")
        return os.fdopen(fd, errors="replace")

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
