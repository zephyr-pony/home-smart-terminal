"""文档知识库工具（D105）：收文档、查文档、列文档。

三个工具就是一个闭环：
- `doc_add` 把「官网 PDF / 执行通道里下好的文件」收进库，型号对不上就拒收；
- `doc_search` 按关键词把最相关的几段连出处一起给模型；
- `doc_list` 回答「我都有哪些说明书」。

为什么不新开「找说明书」工具：找和下载用现有 `web_search` / `web_fetch` /
`run_python` 就够（D62），换台电器只是换个关键词，不需要新代码。
"""

from agent import untrusted
from .common import _build


def get_doc_tools(docs):
    """docs 是 `agent.docs.DocService`；没装知识库时调用方不注册。"""
    return [
        _build(
            name="doc_add",
            description=(
                "把一份说明书/保修单收进家里的文档知识库。source 可以是 http(s) 链接"
                "（官网 PDF、HTML 手册都行），也可以是 /data/work 下已下载好的文件。"
                "一定要带上 product_model（用户说的型号，如 XQG100-B1496、MFB05C1）；"
                "文档里找不到这个型号会拒收——不要为了收进去而改型号。"
                "同一个文件重复收会直接返回已有的那份。"
                "收了之后用户问这个产品怎么用，用 doc_search 查。"
            ),
            properties={
                "source": {"type": "string",
                           "description": "http(s) 链接，或 /data/work 下的文件路径"},
                "product_model": {"type": "string",
                                  "description": "用户说的产品型号，用来核对是不是这份"},
                "title": {"type": "string",
                          "description": "文档标题；不填就用文件名/网页标题"},
            },
            required=["source"],
            execute=lambda source, product_model="", title="": _add(
                docs, source, product_model, title
            ),
        ),
        _build(
            name="doc_search",
            description=(
                "在说明书/保修单里找答案。用户问「这个图标什么意思」「E4 怎么处理」"
                "「保修几年」「怎么清洗」这类关于某台电器的问题时调用。"
                "返回最相关的几段原文，带文件名和页码；回答时要说清出自哪份、第几页。"
                "查不到就如实说没有这份资料，不要凭印象编产品参数。"
            ),
            properties={
                "query": {"type": "string",
                          "description": "要找的内容，用产品词+问题词，如「电饭煲 E4 故障」"},
            },
            required=["query"],
            execute=lambda query: _search(docs, query),
        ),
        _build(
            name="doc_list",
            description="列出文档知识库里已有哪些说明书/保修单（名字、页数、型号、收录时间）。",
            properties={},
            required=[],
            execute=lambda: _list(docs),
        ),
    ]


def _add(docs, source, product_model="", title=""):
    from agent.docs import DocError

    try:
        result = docs.add(source, model=product_model, title=title)
    except DocError as exc:
        return "没收：%s" % exc
    doc = result.get("doc") or {}
    pages = doc.get("pages") or 0
    if result.get("status") == "duplicate":
        return "知识库里已经有这份了：%s（%d 页），没有重复收。" % (
            doc.get("title") or "文档", pages,
        )
    lines = ["已收进知识库：%s（%d 页，%d 段文字）" % (
        doc.get("title") or "文档", pages, result.get("chunks") or 0,
    )]
    if product_model and result.get("model_page"):
        lines.append("型号「%s」在第 %s 页核对上了。" % (
            product_model, result["model_page"],
        ))
    replaced = result.get("replaced") or []
    if replaced:
        lines.append("同型号的旧版已经退场（%d 份），以后只查新的。" % len(replaced))
    return "\n".join(lines)


def _search(docs, query):
    query = str(query or "").strip()
    if not query:
        return "要查什么？说一下产品名和问题。"
    try:
        hits = docs.search(query, limit=4)
    except Exception as exc:
        return "文档库暂时查不了：%s" % exc
    if not hits:
        return "文档库里没有查到相关内容。可能有几种情况：没收录这份说明书、或者换个说法再试。"
    blocks = []
    for hit in hits:
        where = hit.get("title") or "文档"
        if hit.get("page"):
            where += " · 第 %s 页" % hit["page"]
        blocks.append("【%s】\n%s" % (where, hit.get("text") or ""))
    return untrusted.wrap("\n\n".join(blocks))


def _list(docs):
    rows = docs.list_docs()
    if not rows:
        return "文档库里还没有东西。可以给我官网链接，或者传一份说明书上来。"
    lines = []
    for index, doc in enumerate(rows[:30], 1):
        detail = "%d 页" % (doc.get("pages") or 0)
        if doc.get("model"):
            detail += " · %s" % doc["model"]
        when = str(doc.get("added_at") or "")[:10]
        if when:
            detail += " · %s 收录" % when
        lines.append("%d. %s（%s）" % (index, doc.get("title") or "文档", detail))
    return "\n".join(lines)
