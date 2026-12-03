"""文档知识库（D105）：切块、检索、型号核对、上传接口。

重点不是「模型答得好不好」，而是几条会真出事的规矩：
- 型号对不上就不收（宁可没有，也不要一份「长得很像」的说明书）；
- 有文字层不 OCR（快十倍），没有才 OCR，缺 OCR 引擎要如实报错；
- 同一份文件重复收不会变成两条；
- 检索结果一定带页码和文件名。
"""
import io
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import server
from adapters import doctext
from agent import docs as docs_mod
from agent.docs import DocError, DocService
from domain.docs import DocStore
from tools.docs import get_doc_tools

TEXT_DOC = """米家电饭煲 C1 说明书
型号：MFB05C1

一、面板说明
开始键：按一下开始煮饭。
保温键：煮好后自动进入保温。
如果显示屏出现 E4，表示内胆没有放好。

二、清洗
内胆和蒸汽阀可以拆下来清洗，晾干后再装回去。
"""


def make_service(tmp_path):
    store = DocStore(":memory:")
    return DocService(
        store, docs_dir=str(tmp_path / "docs"),
        allowed_dirs=[str(tmp_path / "work")],
    ), store


def test_store_splits_chunks_and_keeps_pages():
    store = DocStore(":memory:")
    page = "面板说明。" * 200          # 800 字，一定会被切开
    result = store.add("说明书", [{"page": 3, "text": page}], "hash-1",
                       kind="txt", source="测试")
    assert result["chunks"] > 1
    hits = store.search("面板说明", limit=5)
    assert hits and hits[0]["page"] == 3
    assert hits[0]["title"] == "说明书"


def test_store_search_uses_chinese_characters():
    """逐字空格化之后「饭煲」也能命中「电饭煲」。"""
    store = DocStore(":memory:")
    store.add("说明书", [{"page": 1, "text": "电饭煲开始键在面板右侧。"}], "hash-2")
    assert store.search("饭煲")
    assert store.search("开始键")
    assert not store.search("洗衣机")


def test_same_model_new_version_replaces_old(tmp_path):
    store = DocStore(":memory:")
    first = store.add("旧版", [{"page": 1, "text": "旧参数"}], "h-old", model="MFB05C1")
    second = store.add("新版", [{"page": 1, "text": "新参数"}], "h-new", model="MFB05C1")
    assert second["replaced"] == [first["doc"]["id"]]
    active = [doc["title"] for doc in store.list_docs()]
    assert active == ["新版"]
    # 检索不会再捞出旧参数
    assert not store.search("旧参数")


def test_delete_removes_chunks(tmp_path):
    store = DocStore(":memory:")
    added = store.add("说明书", [{"page": 1, "text": "内胆要晾干"}], "h-del")
    doc_id = added["doc"]["id"]
    assert store.delete(doc_id)["title"] == "说明书"
    assert store.search("内胆") == []
    assert store.list_docs() == []


def test_service_rejects_wrong_model(tmp_path):
    service, _ = make_service(tmp_path)
    with pytest.raises(DocError) as exc:
        service.add("", data=TEXT_DOC.encode("utf-8"), name="c1.txt",
                    model="XQG100-B1496")
    assert "没看到型号" in str(exc.value)


def test_service_accepts_matching_model_and_dedupes(tmp_path):
    service, store = make_service(tmp_path)
    result = service.add("", data=TEXT_DOC.encode("utf-8"), name="c1.txt",
                         model="MFB05C1")
    assert result["status"] == "added"
    assert result["model_page"] == 1
    assert result["doc"]["title"] == "米家电饭煲 C1 说明书"   # 没标题就用正文第一行
    assert store.count() == 1

    again = service.add("", data=TEXT_DOC.encode("utf-8"), name="c1.txt",
                        model="MFB05C1")
    assert again["status"] == "duplicate"
    assert store.count() == 1


def test_service_rejects_local_path_outside_work_dir(tmp_path):
    service, _ = make_service(tmp_path)
    secret = tmp_path / "secret.txt"
    secret.write_text("不该读", encoding="utf-8")
    with pytest.raises(DocError):
        service.add(str(secret), model="MFB05C1")


def test_service_keeps_original_file(tmp_path):
    service, _ = make_service(tmp_path)
    result = service.add("", data=TEXT_DOC.encode("utf-8"), name="c1.txt")
    path = result["doc"]["path"]
    assert path and path.startswith(str(tmp_path / "docs"))
    with open(path, encoding="utf-8") as fh:
        assert "MFB05C1" in fh.read()


def test_html_text_is_parsed_without_ocr():
    html = ("<html><head><title>说明书</title></head><body>"
            "<h1>面板</h1><p>开始键在右侧。</p></body></html>")
    parsed = doctext.parse_bytes(html.encode("utf-8"), name="m.html")
    assert parsed["title"] == "说明书"
    assert "开始键" in parsed["pages"][0]["text"]


def test_html_images_work_without_base_url():
    """网页上传的 HTML 没有来源地址，但图是绝对 URL 时仍要能取（小米手册）。"""
    absolute = '<img src="https://cdn.example.com/manual/p1.png">'
    assert doctext._html_images(absolute, "") == [
        "https://cdn.example.com/manual/p1.png"
    ]
    relative = '<img src="images/p1.png">'
    assert doctext._html_images(relative, "") == []
    assert doctext._html_images(relative, "https://cdn.example.com/manual/") == [
        "https://cdn.example.com/manual/images/p1.png"
    ]


def test_scanned_pdf_without_ocr_reports_clearly(monkeypatch):
    """没有文字层又没装 OCR：要报「没装 OCR」，不能当空文档收进去。"""
    monkeypatch.setattr(doctext, "ocr_available", lambda: False)
    monkeypatch.setattr(doctext, "_pdftotext", lambda data: "")
    with pytest.raises(doctext.DocTextError) as exc:
        doctext.parse_bytes(b"%PDF-1.4 fake", name="scan.pdf")
    assert "OCR" in str(exc.value)


def test_ocr_prefers_rapidocr(monkeypatch):
    """装了 rapidocr 就不该再花时间跑 tesseract（质量差一档）。"""
    from PIL import Image

    calls = []
    monkeypatch.setattr(doctext, "_rapid_ocr", lambda: object())
    monkeypatch.setattr(
        doctext, "_ocr_rapid",
        lambda engine, image: calls.append("rapid") or "开始键在右侧",
    )
    monkeypatch.setattr(
        doctext, "_ocr_tesseract",
        lambda image: calls.append("tesseract") or "错的",
    )
    assert doctext._ocr_image(Image.new("RGB", (8, 8))) == "开始键在右侧"
    assert calls == ["rapid"]


def test_ocr_falls_back_to_tesseract(monkeypatch):
    """rapidocr 没装（或这一页空）时退回 tesseract，不让整份文档失败。"""
    from PIL import Image

    monkeypatch.setattr(doctext, "_rapid_ocr", lambda: None)
    monkeypatch.setattr(doctext, "_ocr_tesseract", lambda image: "开始键")
    assert doctext._ocr_image(Image.new("RGB", (8, 8))) == "开始键"


def test_ocr_falls_back_when_rapidocr_breaks(monkeypatch):
    """引擎初始化成功但推理报错时，也要落到 tesseract，而不是整份文档失败。"""
    from PIL import Image

    def boom(engine, image):
        raise RuntimeError("模型坏了")

    monkeypatch.setattr(doctext, "_rapid_ocr", lambda: object())
    monkeypatch.setattr(doctext, "_ocr_rapid", boom)
    monkeypatch.setattr(doctext.shutil, "which", lambda name: "/usr/bin/tesseract")
    monkeypatch.setattr(doctext, "_ocr_tesseract", lambda image: "开始键")
    assert doctext._ocr_image(Image.new("RGB", (8, 8))) == "开始键"


def test_tools_add_search_list(tmp_path):
    service, _ = make_service(tmp_path)
    tools = {tool["schema"]["function"]["name"]: tool["execute"]
             for tool in get_doc_tools(service)}

    assert tools["doc_list"]().startswith("文档库里还没有")

    service.add("", data=TEXT_DOC.encode("utf-8"), name="c1.txt", model="MFB05C1")
    listing = tools["doc_list"]()
    assert "说明书" in listing or "c1" in listing

    hits = tools["doc_search"]("E4 什么意思")
    assert "第 1 页" in hits
    assert "外部资料" in hits          # 文档正文按外部内容包了一层


def test_api_docs_upload_list_delete(tmp_path, monkeypatch):
    service, _ = make_service(tmp_path)

    class FakeAssistant:
        docs = service

    monkeypatch.setattr(server, "API_TOKEN", "")
    monkeypatch.setattr(server, "assistant", FakeAssistant())
    client = TestClient(server.app)

    response = client.post(
        "/api/docs",
        files={"file": ("c1.txt", TEXT_DOC.encode("utf-8"), "text/plain")},
        data={"model": "MFB05C1"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "added"
    doc_id = body["doc"]["id"]

    listed = client.get("/api/docs").json()
    assert listed["enabled"] is True and listed["total"] == 1

    denied = client.delete("/api/docs/%d" % doc_id)
    assert denied.status_code == 400
    removed = client.delete("/api/docs/%d?confirm=true" % doc_id)
    assert removed.status_code == 200
    assert client.get("/api/docs").json()["total"] == 0


def test_api_docs_rejects_wrong_model(tmp_path, monkeypatch):
    service, _ = make_service(tmp_path)

    class FakeAssistant:
        docs = service

    monkeypatch.setattr(server, "API_TOKEN", "")
    monkeypatch.setattr(server, "assistant", FakeAssistant())
    client = TestClient(server.app)

    response = client.post(
        "/api/docs",
        files={"file": ("c1.txt", TEXT_DOC.encode("utf-8"), "text/plain")},
        data={"model": "XQG100-B1496"},
    )
    assert response.status_code == 400
    assert "没看到型号" in response.json()["detail"]
