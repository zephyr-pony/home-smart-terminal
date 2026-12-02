"""文档知识库的编排（D105）：来源校验、型号核对、落盘、入库。

分工：
- `adapters/doctext.py` 把文件拆成按页文字（PDF/HTML/图片/OCR）；
- `domain/docs.py` 存库、切块、检索；
- 这里管流程和规矩：**型号对不上就不收**、重复文件直接返回已有那份、
  原件按 sha256 存进 `DOCS_DIR`。

为什么型号要在代码里核：模型找来的 PDF 可能是「长得很像的另一款」。
收错了比不收更糟——回答会带着出处，显得理直气壮。
"""

import hashlib
import os
import re

from adapters import doctext
from config import DOCS_DIR, DOCS_ENABLED, DOC_MAX_MB

# 型号短于这么多个字符就不做核对（"C1" 这种在正文里到处都能碰到，
# 核了只会误伤；交给用户自己判断）
MODEL_MIN_CHARS = 4


class DocError(RuntimeError):
    """入库/检索失败；消息直接给用户看。"""


class DocService:
    def __init__(self, store, docs_dir=DOCS_DIR, allowed_dirs=None):
        self.store = store
        self.docs_dir = docs_dir or DOCS_DIR
        self.allowed_dirs = [
            os.path.realpath(path) for path in (allowed_dirs or []) if path
        ]

    def enabled(self):
        return bool(DOCS_ENABLED and self.store is not None)

    # ---------- 入库 ----------

    def add(self, source="", model="", title="", source_label="",
            data=None, name="", base_url=""):
        """收一份文档。

        `source` 是 http(s) 链接，或执行通道工作目录里的文件；
        `data` 是网页上传已经读进来的字节（这时 `name` 必填）。
        返回 {"status": "added"|"duplicate", ...}；型号对不上、格式读不了都抛
        `DocError`，一个字节都不写。
        """
        if not self.enabled():
            raise DocError("文档知识库没启用")
        source = str(source or "").strip()

        if data is None:
            if not source:
                raise DocError("没给文档地址")
            if source.startswith(("http://", "https://")):
                data, name, base_url = doctext.download(source)
                origin = source_label or source
            else:
                path = os.path.realpath(source)
                if not self._allowed(path):
                    raise DocError("只能读执行通道工作目录里的文件（/data/work）")
                if not os.path.exists(path):
                    raise DocError("文件不存在：%s" % os.path.basename(path))
                size = os.path.getsize(path)
                if size > DOC_MAX_MB * 1024 * 1024:
                    raise DocError("文件太大（超过 %d MB）" % DOC_MAX_MB)
                with open(path, "rb") as fh:
                    data = fh.read()
                name = name or os.path.basename(path)
                origin = source_label or "上传"
        else:
            if not name:
                raise DocError("上传的文件没有名字")
            if len(data) > DOC_MAX_MB * 1024 * 1024:
                raise DocError("文件太大（超过 %d MB）" % DOC_MAX_MB)
            origin = source_label or "上传"

        sha256 = hashlib.sha256(data).hexdigest()
        existing = self.store.find_by_hash(sha256)
        if existing:
            return {"status": "duplicate", "doc": existing, "chunks": 0,
                    "model_page": None}

        parsed = doctext.parse_bytes(
            data, name=name, title=title, base_url=base_url,
        )
        model = str(model or "").strip()
        model_page = None
        if model and len(_norm(model)) >= MODEL_MIN_CHARS:
            model_page = _model_page(parsed["pages"], model)
            if model_page is None:
                raise DocError(
                    "这份文档里没看到型号「%s」，可能是别的型号的说明书，没收录。"
                    "要收的话把正确的型号告诉我。" % model
                )

        ext = os.path.splitext(name)[1].lower() or ".bin"
        os.makedirs(self.docs_dir, exist_ok=True)
        stored = os.path.join(self.docs_dir, sha256[:20] + ext)
        if not os.path.exists(stored):
            with open(stored, "wb") as fh:
                fh.write(data)

        doc_title = (parsed["title"] or "").strip() or _first_line(parsed["pages"]) \
            or os.path.splitext(name)[0]
        result = self.store.add(
            doc_title, parsed["pages"], sha256,
            kind=parsed["kind"], source=origin, path=stored, model=model,
        )
        result["status"] = "added"
        result["model_page"] = model_page
        result["file_name"] = name
        return result

    def _allowed(self, path):
        return any(
            path == folder or path.startswith(folder + os.sep)
            for folder in self.allowed_dirs
        )

    # ---------- 读 ----------

    def list_docs(self, active_only=True):
        return self.store.list_docs(active_only=active_only)

    def remove(self, doc_id):
        return self.store.delete(doc_id)

    def search(self, query, limit=4):
        return self.store.search(query, limit=limit)


def _norm(text):
    """型号比对用的归一：去掉空格、连字符、下划线，统一大写。"""
    return re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", str(text or "")).upper()


def _first_line(pages):
    """标题兜底：正文第一行（手册第一行通常就是产品名 + 说明书）。"""
    for page in pages or []:
        for line in str(page.get("text") or "").splitlines():
            line = line.strip()
            if line:
                return line[:40]
    return ""


def _model_page(pages, model):
    """型号出现在第几页；前几页没有就全扫一遍（封面也可能 OCR 糊了）。"""
    want = _norm(model)
    for page in pages or []:
        if want and want in _norm(page.get("text")):
            return page.get("page")
    return None
