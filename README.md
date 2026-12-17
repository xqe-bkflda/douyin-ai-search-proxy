# 抖音 AI 搜索反代

把抖音搜索页的 AI 搜索（`pd=ai_search`）包成标准 OpenAI 接口，扔给 NextChat、OneAPI、LobeChat、Codex CLI 都能用。

上游**不需要登录、不需要签名、不需要 Cookie**。这个项目只是把它的 SSE 拆包重装。

```
Claude Code / NextChat / LobeChat
        │  POST /v1/chat/completions
        ▼
  douyin-ai-search-proxy  (FastAPI)
        │  GET /aweme/v2/search/ai/stream/   ← 抖音自己的接口
        ▼
   so.douyin.com
```

---

## 能干嘛

- `POST /v1/chat/completions` —— 标准 OpenAI 格式，`stream: true` / `false` 都行；支持深度解答
- `GET /v1/models` —— 假模型列表，客户端要这个才肯连
- `GET /search` —— 不套 OpenAI 壳，直接透传上游 SSE（`?keyword=xxx`，中文记得 URL 编码）
- `GET /start` —— 抖音首页那些推荐问句
- `GET /health` —— 探活

非流式响应里会多带一个 `douyin` 字段，里面是这次会话的 `conversation_id` / `search_id`、引用视频列表，以及深度模式的思考链。

---

## 跑起来

```bash
git clone https://github.com/xqe-bkflda/douyin-ai-search-proxy.git
cd douyin-ai-search-proxy
pip install -r requirements.txt
python3 app.py
```

默认 `http://127.0.0.1:8088`。

换端口：

```bash
python3 app.py 0.0.0.0 9000
```

或者用环境变量：

```bash
export HOST=0.0.0.0
export PORT=8088
export DY_DEVICE_ID=7712821478274369087   # 见下面「多轮对话」
python3 app.py
```

---

## 客户端怎么填

| 项 | 值 |
|---|---|
| Base URL | `http://127.0.0.1:8088/v1` |
| API Key | 随便填，非空就行（上游不校验） |
| 模型 | `douyin-ai-search` |

### curl

```bash
curl http://127.0.0.1:8088/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "douyin-ai-search",
    "messages": [{"role": "user", "content": "红烧肉怎么做"}],
    "stream": true
  }'
```

### Python

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8088/v1", api_key="whatever")

s = client.chat.completions.create(
    model="douyin-ai-search",
    messages=[{"role": "user", "content": "红烧肉怎么做"}],
    stream=True,
)
for c in s:
    print(c.choices[0].delta.content or "", end="", flush=True)
```

### NextChat / LobeChat / OneAPI

Base URL 填 `http://127.0.0.1:8088/v1`，Key 填 `sk-no-key-needed`，模型选 `douyin-ai-search`。OneAPI 这类中转自己会带 `Authorization: Bearer xxx`，代理直接忽略。

---

## 多轮对话

上游把会话绑在 `(device_id, conversation_id)` 上。所以：

1. **device_id 要固定** —— 代理里默认写死一个了。改了它，上一轮的上下文就接不上。
2. **要续上一轮，得把 id 带回来** —— 非流式响应的 `douyin.conversation_id` 和 `douyin.search_id` 就是这两个值。

```bash
# 第一轮
curl -s http://127.0.0.1:8088/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"messages":[{"role":"user","content":"红烧肉怎么做"}]}'

# 第二轮，把上一轮返回的 id 塞进去
curl -s http://127.0.0.1:8088/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -H 'X-Conversation-Id: 8bb92e81-c5d9-a4cb-e12d-590ed560c86b' \
  -H 'X-Search-Id: 202612142352516C394E079826E4E77FB8' \
  -d '{"messages":[{"role":"user","content":"再少放点糖"}]}'
```

也可以直接放在 JSON body 里：`{"messages":[...], "conversation_id":"...", "search_id":"..."}`。

不带 id 也行，那就是开新话题。

---

## 深度解答

页面答案卡底部那个「深度解答」按钮，不是把已有内容展开，而是**带新参数重新生成一版**，带思考链。所以慢——实测十几秒，普通模式秒回。

在请求体里加 `mode: "deep"` 就走这个模式：

```bash
curl -s http://127.0.0.1:8088/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{
    "model": "douyin-ai-search",
    "messages": [{"role": "user", "content": "2026年人工智能发展趋势"}],
    "mode": "deep"
  }'
```

也可以放 header：`X-Mode: deep`。`/search` 入口用 `?mode=deep`。

客户端如果只认标准 OpenAI 字段，用模型名 `douyin-ai-search-deep` 也行——代理收到带 `-deep` 后缀的模型名会自动切深度模式。

非流式响应里思考链放在 `douyin` 字段：

```json
{
  "choices": [{"message": {"role": "assistant", "content": "最终答案……"}}],
  "douyin": {
    "deep": true,
    "thinking": "开始搜索下列内容\n进行了8次搜索……",
    "search_queries": ["2026年生成式AI发展趋势", "..."],
    "conversation_id": "...",
    "search_id": "...",
    "refs": []
  }
}
```

思考链和答案在**不同的 span**：`generation_spans[].type=11` 的 `cot.text` 是思考链（逐字增量），`type=2` 的 `text.content` 才是答案。代理已经分开拼好了，普通模式没有 type=11 span，`thinking` 自然为空、`deep=false`，行为和以前一样。

流式模式下思考链会当增量文本先吐出来，再吐答案。

---

## 上游是怎么调通的

这段是逆向笔记，想自己维护的话看这里。详细的协议拆解在 [PROTOCOL.md](PROTOCOL.md)。

打开 `https://so.douyin.com/s?keyword=xxx&pd=ai_search`，在 DevTools Network 里能捞到一条：

```
GET https://so.douyin.com/aweme/v2/search/ai/stream/?count=5&cursor=0&token=search&ai_page_type=ai_chat&...
```

响应是 `text/event-stream`。

一开始以为要带 `a_bogus`、`msToken` 和一堆 Cookie——实际不需要。**直接 `curl` 不带任何 header，200，回来完整答案。**

真正必需的就四个参数：

| 参数 | 值 | 不给会怎样 |
|---|---|---|
| `keyword` | 用户的问题 | 没内容 |
| `aid` | `581610` | 没内容 |
| `version_code` | `32.1.0` | 没内容 |
| `ai_page_type` | `ai_chat` | 走普通搜索不是 AI 搜索 |

其余的 `search_channel`、`search_source`、`count` 这些补上更稳，但不给也能出结果。

浏览器控制台还会看到几条 `passport/ticket_guard/get_client_cert`、`passport/user_info/get_sec_ts`——那是抖音安全 SDK 的例行请求，跟 AI 答案生成没关系，别去管它。

---

## 有些坑

**`delete_history` 别碰。** 返回 403 `Blocked by ArgusSecurityPlugin`，Argus 风控拦的，硬打要 a_bogus，收益为负。

**`history` 返回 500。** `{"success":false,"message":"Failed to get history"}`——这是"你没登录所以没历史"，不是接口坏了。

**上游随时可能改协议。** 这是私有接口，没有兼容承诺。`app.py` 里解析答案正文那段（`parse_frame` 找 `display.generation_spans[].text.content`）是最容易失效的地方。改之前先按 PROTOCOL.md 里的方法重新抓一遍。

**别刷太快。** 高频请求会触发风控。生产环境自己加限流。

**引用的封面 URL 有时效。** 带 `x-expires` 和 `x-signature`，过期就 403 了。

---

## 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `HOST` | `127.0.0.1` | 监听地址 |
| `PORT` | `8088` | 端口 |
| `DY_BASE_URL` | `https://so.douyin.com` | 上游地址，换域名用 |
| `DY_DEVICE_ID` | `7712821478274369087` | 会话标识，别乱改 |

---

## 说明

- 纯 Python，`fastapi` + `httpx` + `uvicorn`，三个依赖
- 仅供技术交流和个人学习，接口是抖音的私有接口，别拿去干商业的事
- 和抖音官方没有任何关系
- 用就是自担风险

MIT。
