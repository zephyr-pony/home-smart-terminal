"""把文档拆成「按页的文字」：PDF / Word / 文本 / HTML / 图片（D105）。

为什么按页：检索结果要说得出「说明书第 3 页」，没有页码的引用等于没说。

三条路径，按可靠程度从高到低：
1. PDF 有文字层 → `pdftotext`，快，准；
2. 扫描件（PDF 没有文字 / 整页是图）→ `pdfium` 渲染 + OCR；
3. HTML 正文是几张整页图（小米这类官网手册常见）→ 逐张下载再 OCR。

OCR 优先用 RapidOCR，没装才退回 tesseract；两个都没有就如实报错。
OCR 是**兜底**，不是主路径：先花几十毫秒判断有没有文字层，没有才花几十秒 OCR。

这里只管「文件 → 文字」，不碰数据库；落盘和索引在 `domain/docs.py` 与
`agent/docs.py`。
"""
import io
import os
import re
import shutil
import subprocess
import threading
import zipfile
from urllib.parse import urljoin

import requests

from adapters import web
from config import DOC_MAX_MB, DOC_MAX_PAGES
TIMEOUT_SECONDS = 30
# OCR 前把整页图缩到这个宽度：小米那种 5261px 的原图 OCR 又慢又没必要
OCR_MAX_WIDTH = 2200
# 一页至少要有这么多字才算「有文字层」，否则当扫描件去 OCR
TEXT_LAYER_MIN_CHARS = 20

_IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif")
_TEXT_EXT = (".txt", ".md")


class DocTextError(RuntimeError):
    """解析失败；消息直接给用户/模型看。"""


def ocr_available():
    return _rapid_ocr() is not None or bool(shutil.which("tesseract"))


def parse_file(path, name="", title=""):
    """读本地文件 → {title, kind, pages:[{page,text}]}。"""
    path = str(path or "")
    if not path or not os.path.exists(path):
        raise DocTextError("文件不存在")
    size = os.path.getsize(path)
    if size > DOC_MAX_MB * 1024 * 1024:
        raise DocTextError("文件太大（超过 %d MB）" % DOC_MAX_MB)
    name = name or os.path.basename(path)
    with open(path, "rb") as fh:
        data = fh.read()
    return parse_bytes(data, name=name, title=title)


def parse_url(url, title=""):
    """下载一个 http(s) 链接再解析（官网 PDF / HTML 手册都走这里）。"""
    data, name, final_url = download(url)
    return parse_bytes(data, name=name, title=title, base_url=final_url)


def download(url):
    """公网链接 → (bytes, 文件名, 最终 URL)。文件名从 URL 或 Content-Type 猜。"""
    url = str(url or "").strip()
    if not web.is_public_url(url):
        raise DocTextError("这个地址不是公网 http/https，不能抓")
    data, content_type, final_url = _download(url)
    name = os.path.basename(final_url.split("?")[0]) or "document"
    if not os.path.splitext(name)[1]:
        name += _ext_for_type(content_type)
    return data, name, final_url


def parse_bytes(data, name="", title="", base_url=""):
    """按扩展名/内容分派。返回的 pages 一定非空，否则抛错。"""
    ext = os.path.splitext(str(name or ""))[1].lower()
    if ext == ".pdf" or data[:5] == b"%PDF-":
        result = _parse_pdf(data, title=title)
    elif ext == ".docx":
        result = _parse_docx(data, title=title)
    elif ext in (".html", ".htm"):
        result = _parse_html(data, title=title, base_url=base_url)
    elif ext in _TEXT_EXT:
        result = _parse_text(data, title=title)
    elif ext in _IMAGE_EXT:
        result = _parse_image(data, title=title)
    elif base_url and "html" in _content_type_guess(data):
        # 服务端没给文件名时，靠内容判断：多半是官网的 HTML 手册
        result = _parse_html(data, title=title, base_url=base_url)
    else:
        raise DocTextError("这种格式还不支持：%s" % (ext or "未知"))
    if not result["pages"]:
        raise DocTextError("这份文档里没有可检索的文字（可能是扫描件，或需要 OCR）")
    return result


# ---------- 各格式 ----------

def _parse_pdf(data, title=""):
    text = _pdftotext(data)
    pages = [{"page": i + 1, "text": part.strip()}
             for i, part in enumerate(text.split("\f"))]
    pages = [page for page in pages if page["text"]]
    if pages and sum(len(page["text"]) for page in pages) >= TEXT_LAYER_MIN_CHARS * len(pages):
        return {"title": title, "kind": "pdf", "pages": pages}
    # 文字层几乎没有：当扫描件，逐页 OCR
    ocr_pages = _ocr_pdf(data)
    if ocr_pages:
        return {"title": title, "kind": "pdf", "pages": ocr_pages}
    if pages:
        return {"title": title, "kind": "pdf", "pages": pages}
    raise DocTextError(
        "这个 PDF 没有文字层，服务器又没装 OCR（rapidocr / tesseract），读不出来"
    )


def _pdftotext(data):
    tool = shutil.which("pdftotext")
    if not tool:
        return ""
    try:
        result = subprocess.run(
            [tool, "-layout", "-enc", "UTF-8", "-", "-"],
            input=data, capture_output=True, timeout=120,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DocTextError("PDF 正文读取失败：%s" % exc)
    return (result.stdout or b"").decode("utf-8", errors="replace")


def _ocr_pdf(data):
    if not ocr_available():
        return []
    try:
        import pypdfium2 as pdfium
    except ImportError:
        return []
    try:
        pdf = pdfium.PdfDocument(data)
    except Exception as exc:
        raise DocTextError("这个 PDF 打不开：%s" % str(exc)[:80])
    pages = []
    try:
        total = min(len(pdf), DOC_MAX_PAGES)
        for index in range(total):
            bitmap = pdf[index].render(scale=2)
            image = bitmap.to_pil()
            text = _ocr_image(image)
            if text.strip():
                pages.append({"page": index + 1, "text": text.strip()})
    finally:
        pdf.close()
    return pages


def _parse_docx(data, title=""):
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            xml = zf.read("word/document.xml").decode("utf-8", errors="replace")
    except Exception as exc:
        raise DocTextError("这个 Word 文件打不开：%s" % str(exc)[:80])
    xml = re.sub(r"</w:p>", "\n", xml)
    text = re.sub(r"<[^>]+>", "", xml)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return {"title": title, "kind": "docx",
            "pages": [{"page": 1, "text": text}] if text else []}


def _parse_text(data, title=""):
    text = data.decode("utf-8", errors="replace").strip()
    return {"title": title, "kind": "text",
            "pages": [{"page": 1, "text": text}] if text else []}


def _parse_image(data, title=""):
    from PIL import Image
    image = Image.open(io.BytesIO(data))
    text = _ocr_image(image)
    if not text.strip():
        raise DocTextError("这张图里没认出文字")
    return {"title": title, "kind": "image", "pages": [{"page": 1, "text": text}]}


def _parse_html(data, title="", base_url=""):
    raw = data.decode("utf-8", errors="replace")
    page_title = title or _html_title(raw)
    text = web._strip_html(raw)
    pages = [{"page": 1, "text": text}] if text.strip() else []
    images = _html_images(raw, base_url)
    if images:
        # 正文只有一句免责声明、剩下全是整页图：这种「HTML 手册」就是扫描件
        ocr_pages = _ocr_images(images, start_page=len(pages) + 1)
        pages.extend(ocr_pages)
    return {"title": page_title, "kind": "html", "pages": pages}


def _html_title(raw):
    match = re.search(r"(?is)<title[^>]*>(.*?)</title>", raw)
    if match:
        return re.sub(r"\s+", " ", match.group(1)).strip()
    return ""


def _html_images(raw, base_url):
    # 网页上传的 HTML 没有来源地址，但官网手册里的图常是绝对 URL（小米就是），
    # 只要 src 本身是公网地址就照样能取；只有相对路径才依赖 base_url。
    sources = re.findall(r"<img[^>]+src=[\"']([^\"']+)[\"']", raw, flags=re.I)
    urls = []
    for src in sources:
        src = src.strip()
        if not src or src.startswith("data:"):
            continue
        absolute = urljoin(base_url or "", src)
        if web.is_public_url(absolute):
            urls.append(absolute)
    return urls[:DOC_MAX_PAGES]


def _ocr_images(urls, start_page=1):
    pages = []
    for offset, url in enumerate(urls):
        try:
            data, _, _ = _download(url)
        except DocTextError:
            continue
        try:
            from PIL import Image
            image = Image.open(io.BytesIO(data))
        except Exception:
            continue
        text = _ocr_image(image)
        if text.strip():
            pages.append({"page": start_page + offset, "text": text.strip()})
    return pages


# ---------- 下载与 OCR ----------

def _download(url):
    """只抓公网、限制大小、带超时；返回 (bytes, content_type, final_url)。"""
    limit = DOC_MAX_MB * 1024 * 1024
    try:
        response = requests.get(
            url, timeout=TIMEOUT_SECONDS, stream=True,
            headers={"User-Agent": "Mozilla/5.0 (Xiaoma)"},
            **({"proxies": web.proxies()} if web.proxies() else {}),
        )
    except requests.RequestException as exc:
        raise DocTextError("下载失败：%s" % str(exc)[:80])
    try:
        response.raise_for_status()
        chunks = []
        total = 0
        for chunk in response.iter_content(65536):
            total += len(chunk)
            if total > limit:
                raise DocTextError("文件太大（超过 %d MB）" % DOC_MAX_MB)
            chunks.append(chunk)
        return (b"".join(chunks),
                response.headers.get("Content-Type", ""),
                response.url)
    except requests.RequestException as exc:
        raise DocTextError("下载失败：%s" % str(exc)[:80])
    finally:
        response.close()


_RAPID = {"engine": None, "failed": False}
_RAPID_INIT_LOCK = threading.Lock()
_RAPID_RUN_LOCK = threading.Lock()


def _rapid_ocr():
    """RapidOCR 单例；没装或初始化失败返回 None。

    为什么优先用它（2026-12-03 用小米整页图手册实测）：tesseract 的中文模型
    把「烹饪」认成「豪饪/毫饪」、把「煮饭」认成「者饭」，用户照原词根本查不到；
    同一页 RapidOCR 全对，每页多两三秒。tesseract 仍留在镜像里做兜底。
    """
    if _RAPID["engine"] is not None:
        return _RAPID["engine"]
    if _RAPID["failed"]:
        return None
    with _RAPID_INIT_LOCK:
        if _RAPID["engine"] is None and not _RAPID["failed"]:
            try:
                from rapidocr_onnxruntime import RapidOCR
                _RAPID["engine"] = RapidOCR()
            except Exception:
                # 没装或模型坏了都退回 tesseract，不让整份说明书失败
                _RAPID["failed"] = True
    return _RAPID["engine"]


def _ocr_rapid(engine, image):
    import numpy as np
    with _RAPID_RUN_LOCK:      # onnxruntime 会话不保证并发安全
        result, _ = engine(np.array(image))
    if not result:
        return ""
    return _clean_ocr("\n".join(str(item[1]) for item in result))


def _ocr_image(image):
    from PIL import Image
    if image.mode not in ("L", "RGB"):
        image = image.convert("RGB")
    if image.width > OCR_MAX_WIDTH:
        ratio = OCR_MAX_WIDTH / float(image.width)
        image = image.resize(
            (OCR_MAX_WIDTH, max(1, int(image.height * ratio))), Image.LANCZOS
        )
    engine = _rapid_ocr()
    failed = False
    if engine is not None:
        try:
            text = _ocr_rapid(engine, image)
            if text.strip():
                return text
        except Exception:
            failed = True
        if not shutil.which("tesseract"):
            if failed:
                raise DocTextError("OCR 失败，服务器也没装 tesseract 兜底")
            return ""
    return _ocr_tesseract(image)


def _ocr_tesseract(image):
    tool = shutil.which("tesseract")
    if not tool:
        raise DocTextError("服务器没装 OCR（rapidocr / tesseract），扫描件读不了")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    try:
        result = subprocess.run(
            # psm 3 是自动分栏：整页手册按左右两栏排，psm 6 会把两栏的字串在一起
            [tool, "-", "-", "-l", "chi_sim+eng", "--psm", "3"],
            input=buffer.getvalue(), capture_output=True, timeout=180,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DocTextError("OCR 失败：%s" % exc)
    text = (result.stdout or b"").decode("utf-8", errors="replace")
    if not text.strip() and (result.stderr or b"").strip():
        reason = (result.stderr or b"").decode("utf-8", errors="replace")
        if "chi_sim" in reason:
            raise DocTextError("OCR 缺中文语言包（tesseract-ocr-chi-sim）")
    return _clean_ocr(text)


def _clean_ocr(text):
    text = str(text or "")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _ext_for_type(content_type):
    content_type = str(content_type or "").lower()
    if "pdf" in content_type:
        return ".pdf"
    if "html" in content_type:
        return ".html"
    if "png" in content_type:
        return ".png"
    if "jpeg" in content_type or "jpg" in content_type:
        return ".jpg"
    return ".bin"


def _content_type_guess(data):
    head = data[:512].lower()
    if b"<html" in head or b"<!doctype html" in head:
        return "html"
    return "binary"
