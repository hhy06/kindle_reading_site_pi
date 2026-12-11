# -*- coding: utf-8 -*-
"""书库目录浏览与路径安全校验。"""

import hashlib
import os
import posixpath


class LibraryError(Exception):
    pass


def _normcase(path):
    return os.path.normcase(os.path.abspath(path))


def _is_under(path, root):
    """path 是否在 root 目录之内（按真实路径判断）。"""
    try:
        return os.path.commonpath([_normcase(path), _normcase(root)]) == _normcase(root)
    except ValueError:
        # Windows 下不同盘符会抛 ValueError
        return False


def book_id(path):
    """同一路径始终得到同一个 id，阅读进度不随阅读终端变化。"""
    key = _normcase(path)
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]


def human_size(size):
    try:
        size = float(size)
    except (TypeError, ValueError):
        return ""
    if size < 1024:
        return "%d B" % int(size)
    for unit in ("KB", "MB", "GB"):
        size /= 1024.0
        if size < 1024 or unit == "GB":
            if size >= 100:
                return "%.0f %s" % (size, unit)
            return "%.1f %s" % (size, unit)
    return "%d B" % int(size)


class Library(object):
    def __init__(self, roots, extensions, skip_hidden=True, skip_names=None):
        self.extensions = set(str(ext).lower() for ext in extensions)
        self.skip_hidden = bool(skip_hidden)
        self.skip_names = set(skip_names or [])
        self.roots = []
        for item in roots:
            path = os.path.realpath(item["path"])
            self.roots.append({
                "index": item["index"],
                "name": item["name"],
                "path": path,
                "exists": os.path.isdir(path),
            })

    @property
    def available_roots(self):
        return [root for root in self.roots if root["exists"]]

    def get_root(self, index):
        for root in self.roots:
            if root["index"] == index:
                return root
        return None

    def is_book_name(self, name):
        return os.path.splitext(name)[1].lower() in self.extensions

    def _safe_parts(self, rel):
        rel = (rel or "").replace("\\", "/").strip()
        if rel.startswith("/"):
            rel = rel.lstrip("/")
        parts = [part for part in rel.split("/") if part and part != "."]
        if any(part == ".." for part in parts):
            raise LibraryError("路径不合法")
        return parts

    def resolve_dir(self, root_index, rel):
        root = self.get_root(root_index)
        if not root or not root["exists"]:
            raise LibraryError("书库根目录不存在")
        parts = self._safe_parts(rel)
        target = os.path.realpath(os.path.join(root["path"], *parts))
        if not _is_under(target, root["path"]):
            raise LibraryError("路径不合法")
        if not os.path.isdir(target):
            raise LibraryError("目录不存在")
        return target, "/".join(parts), root

    def resolve_book(self, root_index, rel):
        root = self.get_root(root_index)
        if not root or not root["exists"]:
            raise LibraryError("书库根目录不存在")
        parts = self._safe_parts(rel)
        if not parts:
            raise LibraryError("请选择一本书")
        target = os.path.realpath(os.path.join(root["path"], *parts))
        if not _is_under(target, root["path"]):
            raise LibraryError("路径不合法")
        if not os.path.isfile(target):
            raise LibraryError("文件不存在")
        if not self.is_book_name(target):
            raise LibraryError("不支持的文件格式")
        rel_path = "/".join(parts)
        return target, rel_path, root

    def contains_book(self, path):
        if not path:
            return False
        real = os.path.realpath(path)
        if not os.path.isfile(real) or not self.is_book_name(real):
            return False
        for root in self.roots:
            if root["exists"] and _is_under(real, root["path"]):
                return True
        return False

    def browse(self, root_index, rel):
        target, rel_path, root = self.resolve_dir(root_index, rel)
        dirs = []
        files = []
        try:
            iterator = os.scandir(target)
        except OSError as exc:
            raise LibraryError("无法读取目录：%s" % exc)

        with iterator:
            for entry in iterator:
                name = entry.name
                if self.skip_hidden and name.startswith("."):
                    continue
                if name in self.skip_names:
                    continue
                try:
                    real = os.path.realpath(entry.path)
                except OSError:
                    continue
                # 防止符号链接跑到书库外面
                if not _is_under(real, root["path"]):
                    continue
                child_rel = posixpath.join(rel_path, name) if rel_path else name
                try:
                    if entry.is_dir(follow_symlinks=True):
                        dirs.append({
                            "name": name,
                            "rel": child_rel,
                            "type": "dir",
                        })
                        continue
                    if not entry.is_file(follow_symlinks=True):
                        continue
                    if not self.is_book_name(name):
                        continue
                    stat = entry.stat(follow_symlinks=True)
                except OSError:
                    continue
                files.append({
                    "name": name,
                    "rel": child_rel,
                    "size": stat.st_size,
                    "size_text": human_size(stat.st_size),
                    "mtime": stat.st_mtime,
                    "type": "file",
                })

        dirs.sort(key=lambda item: item["name"].lower())
        files.sort(key=lambda item: item["name"].lower())
        parent = posixpath.dirname(rel_path) if rel_path else None
        return {
            "root": root,
            "rel": rel_path,
            "parent": parent,
            "dirs": dirs,
            "files": files,
            "empty": not dirs and not files,
        }


def title_from_path(path):
    stem = os.path.splitext(os.path.basename(path))[0]
    return stem.strip() or os.path.basename(path)
