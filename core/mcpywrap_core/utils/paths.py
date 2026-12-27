"""Filesystem link checks and ACL-inheriting staging directories."""
from contextlib import contextmanager
from pathlib import Path
import os
import shutil
import stat
import uuid


def is_link(path):
    """Recognize symlinks and Windows junctions on every supported Python.

    Path.is_junction only exists since 3.12; st_reparse_tag exists since 3.8.
    Other reparse tags (for example cloud placeholders) are not directory links.
    """
    try:
        info = Path(path).lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or (
        os.name == 'nt' and getattr(info, 'st_reparse_tag', None) == stat.IO_REPARSE_TAG_MOUNT_POINT)


def staging_dir(parent, prefix='.mcpy-stage-'):
    """在指定目录下创建唯一的暂存目录，继承 NTFS 权限。

    Windows 上部分 Python 3.12 补丁版本及 3.13+ 对 0o700 设置
    SE_DACL_PROTECTED。移动 mkdtemp 下的产物会让它丢失工作区继承权限，
    导致其他会话无法访问。使用普通 mkdir 保留父目录的访问控制项。
    """
    base = Path(parent)
    base.mkdir(parents=True, exist_ok=True)
    for _ in range(32):
        candidate = base / (prefix + uuid.uuid4().hex[:12])
        try:
            candidate.mkdir(mode=0o777 if os.name == 'nt' else 0o700)
            return candidate
        except FileExistsError:
            continue
    raise OSError(f'无法在 {base} 下创建唯一临时目录')


@contextmanager
def temporary_staging_dir(parent, prefix='.mcpy-stage-'):
    """退出时清理暂存区，已移出的产物保留父目录权限。"""
    directory = staging_dir(parent, prefix=prefix)
    try:
        yield str(directory)
    finally:
        shutil.rmtree(directory, ignore_errors=True)
