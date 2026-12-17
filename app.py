"""
抖音 AI 搜索 · OpenAI 兼容反向代理

把 so.douyin.com 的 AI 搜索（SSE）包装成标准 /v1/chat/completions。
上游不需要签名、不需要登录、不需要 Cookie。

    python3 app.py            # 默认 127.0.0.1:8088
    python3 app.py 0.0.0.0 9000
"""

import asyncio
import json
import os
import random
import re
import time
import urllib.parse

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

BASE_URL = os.getenv("DY_BASE_URL", "https://so.douyin.com")
STREAM_PATH = "/aweme/v2/search/ai/stream/"
START_PATH = "/aweme/v1/search/gpt/aisearch/start/"

HOST = os.getenv("HOST", "127.0.0.1")
PORT = int(os.getenv("PORT", "8088"))

# 上游认这几个，缺了会返回 200 但没有正文
REQUIRED = {
    "aid": "581610",
    "version_code": "32.1.0",
    "ai_page_type": "ai_chat",
    "search_channel": "aweme_ai_chat",
    "search_source": "ai_default_search_keyword",
    "count": "5",
    "cursor": "0",
    "offset": "0",
    "token": "search",
}

# 页面点「深度解答」按钮时前端多带的参数；deep 模式自动补齐
DEEP_PARAMS = {
    "enable_ai_search_deep_think": "1",
    "ai_search_deep_think_network_mode": "0",
    "enter_method": "click_repeat_answer",
    "search_source": "click_repeat_answer",
}

# device_id 决定会话归属：同一个 device_id + conversation_id 才能续上上一轮。
# 想给不同客户端分独立会话，就给它们不同的 device_id。
DEFAULT_DEVICE_ID = os.getenv("DY_DEVICE_ID", "7712821478274369087")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

MODELS = ["douyin-ai-search", "douyin-ai-search-deep", "抖音AI搜索", "gpt-4o-mini"]

app = FastAPI(title="抖音 AI 搜索 · OpenAI 兼容反向代理", version="1.0.0")


def apply_mode(extra: dict) -> dict:
    """deep 模式补齐「深度解答」参数；普通模式原样返回。"""
    extra = dict(extra or {})
    if str(extra.get("mode", "")).lower() == "deep":
        for k, v in DEEP_PARAMS.items():
            extra.setdefault(k, v)
    return extra


def build_params(keyword: str, extra: dict) -> dict:
    params = dict(REQUIRED)
    params["keyword"] = keyword
    params["device_id"] = extra.get("device_id") or DEFAULT_DEVICE_ID
    for k in ("conversation_id", "search_id"):
        if extra.get(k):
            params[k] = extra[k]
    if str(extra.get("mode", "")).lower() == "deep":
        for k, v in DEEP_PARAMS.items():
            if extra.get(k) is not None:
                params[k] = extra[k]
            else:
                params[k] = v
    # 前端还会带一堆标记位，传过去更接近真实流量
    for k in ("need_integration_card", "enable_ai_tab_new_framework",
              "pc_ai_search_enable_rich_media", "enable_multiple_chat_msite"):
        params.setdefault(k, "1")
    return params


def extract_text(content) -> str:
    """OpenAI 的 content 可以是字符串，也可以是 [{type:text,text:...}] 这种数组。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                if isinstance(item.get("text"), str):
                    parts.append(item["text"])
                elif isinstance(item.get("content"), str):
                    parts.append(item["content"])
        return "\n".join(parts)
    return str(content or "")


def last_user_message(messages: list) -> str:
    for m in reversed(messages or []):
        if m.get("role") == "user":
            return extract_text(m.get("content")).strip()
    # 没有 user 消息就拿最后一条
    if messages:
        return extract_text(messages[-1].get("content")).strip()
    return ""


def upstream_headers(keyword: str) -> dict:
    return {
        "User-Agent": UA,
        "Referer": f"{BASE_URL}/s?keyword={urllib.parse.quote(keyword)}&pd=ai_search",
        "Accept": "text/event-stream,*/*",
    }


def parse_frame(frame: bytes):
    """从一帧 SSE 里抽出 (增量文本, meta, 引用, 思考链, 检索词)。"""
    m = re.search(rb"^data:(.*)$", frame, re.M)
    if not m:
        return [], None, [], [], []
    try:
        obj = json.loads(m.group(1))
    except Exception:
        return [], None, [], [], []

    deltas, refs, thinking, queries = [], [], [], []
    for item in (obj.get("data") or []):
        disp = (item.get("display") or {}).get("display") or {}
        for span in (disp.get("generation_spans") or []):
            cot = span.get("cot") or {}
            if cot.get("text"):
                thinking.append(cot["text"])           # type=11 思考链
            for sq in (cot.get("search_queries") or []):
                if sq not in queries:
                    queries.append(sq)
            if span.get("type") == 11:
                continue                               # 别把思考链拼进答案
            text = (span.get("text") or {}).get("content")
            if text:
                deltas.append(text)
        container = item.get("container_info") or {}
        for bd in (container.get("business_data") or []):
            data = bd.get("data") or {}
            if data.get("card_type_name") != "ai_chat_multi_aweme_video":
                continue
            try:
                raw = json.loads(data.get("raw_data") or "{}")
            except Exception:
                continue
            for v in ((raw.get("display") or {}).get("dis_video_info") or []):
                refs.append({
                    "id": v.get("id"),
                    "title": v.get("title"),
                    "digg_count": v.get("digg_count"),
                    "author": (v.get("dis_author_info") or {}).get("nick_name"),
                    "cover": ((v.get("url_struct") or {}).get("url_list") or [None])[0],
                })

    meta = {
        "conversation_id": obj.get("conversation_id"),
        "search_id": obj.get("search_id"),
        "conversation_rank": obj.get("conversation_rank"),
    }
    return deltas, meta, refs, thinking, queries


async def upstream_stream(client: httpx.AsyncClient, keyword: str, extra: dict):
    """边收边吐。产出 delta / meta / refs / thinking / queries。"""
    url = BASE_URL + STREAM_PATH
    params = build_params(keyword, extra)
    async with client.stream("GET", url, params=params,
                             headers=upstream_headers(keyword)) as resp:
        if resp.status_code != 200:
            body = (await resp.aread()).decode("utf-8", "replace")[:300]
            raise HTTPException(status_code=502,
                                detail=f"上游返回 {resp.status_code}: {body}")

        buf = b""
        async for chunk in resp.aiter_bytes():
            buf += chunk
            while b"\n\n" in buf:
                frame, buf = buf.split(b"\n\n", 1)
                deltas, meta, refs, thinking, queries = parse_frame(frame)
                if deltas:
                    yield ("delta", "".join(deltas))
                if thinking:
                    yield ("thinking", "".join(thinking))
                if queries:
                    yield ("queries", queries)
                if refs:
                    yield ("refs", refs)
                if meta and meta.get("conversation_id"):
                    yield ("meta", meta)


@app.get("/")
@app.get("/health")
async def health():
    return {"status": "ok", "service": "douyin-ai-search-proxy"}


@app.get("/v1/models")
@app.get("/models")
async def list_models():
    return {
        "object": "list",
        "data": [{"id": m, "object": "model", "created": 1789000000,
                  "owned_by": "douyin"} for m in MODELS],
    }


@app.post("/v1/chat/completions")
@app.post("/chat/completions")
async def chat_completions(request: Request):
    body = await request.json()
    messages = body.get("messages") or []
    keyword = last_user_message(messages)
    if not keyword:
        raise HTTPException(status_code=400, detail="messages 里没有用户输入")

    stream = bool(body.get("stream"))
    model = body.get("model") or MODELS[0]
    cid = f"chatcmpl-{random.random():.16f}".replace(".", "")[:24]
    created = int(time.time())

    mode = body.get("mode") or request.headers.get("X-Mode")
    if not mode and str(model).endswith("-deep"):
        mode = "deep"
    extra = apply_mode({
        "conversation_id": request.headers.get("X-Conversation-Id") or body.get("conversation_id"),
        "search_id": request.headers.get("X-Search-Id") or body.get("search_id"),
        "device_id": request.headers.get("X-Device-Id"),
        "mode": mode,
    })

    headers = {"User-Agent": UA}

    if not stream:
        answer, refs, meta, thinking, queries = [], [], {}, [], []
        async with httpx.AsyncClient(timeout=180, headers=headers) as client:
            async for kind, payload in upstream_stream(client, keyword, extra):
                if kind == "delta":
                    answer.append(payload)
                elif kind == "refs":
                    refs = payload
                elif kind == "meta":
                    meta = payload
                elif kind == "thinking":
                    thinking.append(payload)
                elif kind == "queries":
                    queries = payload
        text = "".join(answer)
        thought = "".join(thinking)
        return JSONResponse({
            "id": cid,
            "object": "chat.completion",
            "created": created,
            "model": model,
            "choices": [{
                "index": 0,
                "message": {"role": "assistant", "content": text},
                "finish_reason": "stop",
            }],
            "douyin": {**meta, "refs": refs,
                       "deep": bool(thought), "thinking": thought,
                       "search_queries": queries},
        })

    async def gen():
        async with httpx.AsyncClient(timeout=180, headers=headers) as client:
            first = {
                "id": cid, "object": "chat.completion.chunk", "created": created,
                "model": model,
                "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""},
                             "finish_reason": None}],
            }
            yield f"data: {json.dumps(first, ensure_ascii=False)}\n\n"

            try:
                async for kind, payload in upstream_stream(client, keyword, extra):
                    # 深度模式：思考链也当增量文本吐出来，再吐答案
                    if kind not in ("delta", "thinking"):
                        continue
                    chunk = {
                        "id": cid, "object": "chat.completion.chunk", "created": created,
                        "model": model,
                        "choices": [{"index": 0,
                                     "delta": {"content": payload},
                                     "finish_reason": None}],
                    }
                    yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"
            except Exception as e:
                err = {"error": {"message": repr(e), "type": "upstream_error"}}
                yield f"data: {json.dumps(err, ensure_ascii=False)}\n\n"

            last = {
                "id": cid, "object": "chat.completion.chunk", "created": created,
                "model": model,
                "choices": [{"index": 0, "delta": {},
                             "finish_reason": "stop"}],
            }
            yield f"data: {json.dumps(last, ensure_ascii=False)}\n\n"
            yield "data: [DONE]\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


@app.get("/search")
async def raw_search(request: Request):
    """不走 OpenAI 格式的原始入口，直接透传上游 SSE。"""
    keyword = request.query_params.get("keyword", "")
    if not keyword:
        raise HTTPException(status_code=400, detail="keyword required")
    extra = {k: request.query_params.get(k) for k in
             ("conversation_id", "search_id", "device_id")}
    mode = request.query_params.get("mode", "")
    if mode:
        extra["mode"] = mode

    async def gen():
        async with httpx.AsyncClient(timeout=180) as client:
            async for kind, payload in upstream_stream(client, keyword, extra):
                if kind == "delta":
                    yield f"data: {json.dumps({'delta': payload}, ensure_ascii=False)}\n\n"
        yield "event: done\ndata: {}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache"})


@app.get("/start")
async def start():
    """推荐问句。"""
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.get(BASE_URL + START_PATH,
                             params={"aid": REQUIRED["aid"],
                                     "version_code": REQUIRED["version_code"]},
                             headers={"User-Agent": UA})
        return JSONResponse(r.json())


if __name__ == "__main__":
    print(f"抖音 AI 搜索反代 → http://{HOST}:{PORT}/v1")
    uvicorn.run(app, host=HOST, port=PORT, log_level="warning")
