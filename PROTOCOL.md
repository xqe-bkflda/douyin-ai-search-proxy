# 上游协议拆解

`so.douyin.com` AI 搜索的接口细节。维护 `app.py` 的时候看这里。

抓包方法：浏览器打开 `https://so.douyin.com/s?keyword=xxx&pd=ai_search`，
DevTools → Network → 筛 Fetch/XHR → 找 `search/ai/stream`。

---

## 接口一览

| 用途 | 方法 | 路径 | 状态 |
|---|---|---|---|
| AI 答案（SSE） | GET | `/aweme/v2/search/ai/stream/` | ✅ 免签名 |
| 推荐问句 | GET | `/aweme/v1/search/gpt/aisearch/start/` | ✅ 免签名 |
| 历史会话 | GET | `/aweme/v1/search/gpt/aisearch/history/` | ⚠️ 500（未登录无历史） |
| 删除历史 | POST | `/aweme/v1/search/gpt/aisearch/delete_history/` | ❌ 403 Argus 风控 |

---

## `/aweme/v2/search/ai/stream/`

### 参数

必需：

```
keyword=<问题>
aid=581610
version_code=32.1.0
ai_page_type=ai_chat
```

推荐一起给（不给也能跑，但给更像真实流量）：

```
search_channel=aweme_ai_chat
search_source=ai_default_search_keyword
count=5
cursor=0
offset=0
token=search
need_integration_card=1
enable_ai_tab_new_framework=1
pc_ai_search_enable_rich_media=1
enable_multiple_chat_msite=1
device_id=<固定值>
```

多轮要加：

```
conversation_id=<上一轮返回的>
search_id=<上一轮返回的>
```

浏览器实际发的完整串（抄不抄都行）：

```
count=5&cursor=0&token=search&ai_page_type=ai_chat&ai_search_enter_from_group_id=
&search_channel=aweme_ai_chat&enable_ai_tab_new_framework=1&need_integration_card=1
&ai_chat_message_use_lynx=1&version_code=32.1.0&enter_method=switch_tab
&enter_from=search_result&search_type=ai_chat_search&aid=581610
&device_id=7712821478274369087&keyword=xxx&search_source=ai_default_search_keyword
&query_correct_type=1&traffic_source=CS1111&original_source=6&in_tfs=XM&in_ogs=6
&search_entrance=xiaomi&app_theme=light&pd=ai_search&pc_ai_search_enable_rich_media=1
&enable_multiple_chat_msite=1&offset=0
```

### 响应头

```
HTTP/2 200
content-type: text/event-stream
cache-control: no-cache
access-control-allow-origin: *
x-tt-logid: 202612142320255940D98072D0F7C86195
```

`access-control-allow-origin: *` —— 浏览器里直接跨域调也能通，反代不是必须。

### SSE 帧结构

```
event:message
data:{"status_code":200,...}

event:message
data:{...}

event:done
data:{"status_code":200,"status_message":"Completed","data":{},...}
```

一条查询的量级：短问题 190 帧左右 / 490 KB，长中文问题能到 790 帧 / 2 MB。

### 帧的顶层字段

| 字段 | 说明 |
|---|---|
| `status_code` | 恒 200 |
| `data[]` | 卡片增量数组 |
| `conversation_id` | 会话 ID，`45580443-fe4b-c11a-9259-8c9f8bdbb529` 这种 |
| `conversation_rank` | 第几轮，首轮是 2 |
| `search_id` | 检索 ID，`202612142320255940D98072D0F7C86195` 这种 |
| `search_keyword` | 本轮问题原文 |
| `key` / `next_key` | 游标，`ssek_<search_id>_<n>` / `segk_<search_id>_<n>` |
| `is_v2` | 恒 true |

### cmd 和卡片类型

`data[].cmd` 只有四种：

| cmd | 含义 |
|---|---|
| `NewCard` | 新建卡片 |
| `Replace` | 替换卡片 |
| `Append` | 追加增量 |
| — | `done` 帧 |

卡片类型在 `data[].container_info.business_data[].data.card_type_name`：

| 类型 | 内容 |
|---|---|
| `ai_chat_integration` | 入口卡 |
| `ai_chat_message` | 答案主卡 |
| `ai_chat_operation_area` | 操作区（复制/点赞/反馈） |
| `ai_chat_video_structure` | 单条引用视频 |
| `ai_chat_multi_aweme_video` | 引用视频列表，**主要引用来源** |

### 答案正文在哪

**不在 `raw_data` 里。** 在 `Append` 帧的：

```
data[].display.display.generation_spans[].text.content
```

一个 `Append` 帧长这样：

```json
{
  "cmd": "Append",
  "data": [{
    "display": {
      "display": {
        "generation_spans": [{"text": {"content": "游戏"}, "type": 2}],
        "is_end": false,
        "key": "segk_202612142320255940D98072D0F7C86195_81",
        "next_key": "segk_..._82",
        "search_id": "202612142320255940D98072D0F7C86195",
        "trace_info": {
          "ai_search_source_type": "ai_bot_search",
          "engine_model_config_name": "default",
          "generation_type": 2
        }
      },
      "doc_id": "601775579",
      "search_id": "..."
    },
    "is_end": false,
    "key": "segk_..._81",
    "next_key": "segk_..._82"
  }],
  "conversation_id": "45580443-fe4b-c11a-9259-8c9f8bdbb529",
  "search_id": "202612142320255940D98072D0F7C86195"
}
```

把 189 个 `Append` 帧的 `generation_spans[].text.content` 按顺序拼起来就是完整答案。

### 引用来源在哪

`ai_chat_multi_aweme_video` 卡片的 `business_data[].data.raw_data` —— **是个 JSON 字符串，要二次 parse**：

```jsonc
{
  "doc_id": "1697174474",
  "display": {
    "conversation_id": "...",
    "dis_video_info": [{
      "id": "7473392813992840507",
      "title": "汉语拼音 单韵母“a”的正确规范书写。#创作灵感",
      "digg_count": 1039,
      "url_struct": {
        "uri": "tos-cn-i-0813c000-ce/oU39kt...",
        "url_list": ["https://p5-ex-gddgtc-sign.douyinpic.com/..."],
        "width": 1440, "height": 1920
      },
      "dis_author_info": {
        "nick_name": "嘉乐妈妈 ✔️",
        "avatar_url": "https://p3.douyinpic.com/..."
      }
    }]
  }
}
```

即 `raw_data` → `display.dis_video_info[]` → 每项有 `id` / `title` / `digg_count` / 封面 `url_list` / 作者 `nick_name`。

### 多轮

第二轮起带上第一轮的 `conversation_id` + `search_id`。

**关键是 `device_id` 必须固定**，上游按 `(device_id, conversation_id)` 关联会话。实测：

| 场景 | 追问后返回的 conversation_id | 上下文 |
|---|---|---|
| 固定 device_id + conversation_id + search_id | 与上一轮相同 | ✅ 继承，rank 2→3 |
| 同上但不带 device_id | 变成新 id | ❌ 断链，等于重开一轮 |

实测追问「再少放点糖」能正确接着「红烧肉怎么做」答。

前端另外用 `ai_search_req_patch`（`JSON.parse(...||"{}")`）携带上下文，线上可能还带更细的参数。
带 `device_id` + `conversation_id` + `search_id` 已经够维持会话；要完全等价就得把 `ai_search_req_patch` 原样透传。

### 前端 JS 里的接口映射

来自 `chunks/4152.*.js`：

```js
SendQuery:    "/aweme/v2/search/ai/stream/"
Resume:       "/aweme/v2/search/ai/stream/"
GetHistory:   "/aweme/v1/search/gpt/aisearch/history/"
GetHistoryV2: "/aweme/v1/search/gpt/aisearch/history/"
DelHistory:   "/aweme/v1/search/gpt/aisearch/delete_history/"
GetStartQuery:"/aweme/v1/search/gpt/aisearch/start/"
```

---

## 推荐问句

```
GET https://so.douyin.com/aweme/v1/search/gpt/aisearch/start/?aid=581610&version_code=32.1.0
```

```json
{
  "search_request_id": "",
  "rec_items": [
    {"title": "发朋友圈适合用什么文案"},
    {"title": "今年国考题型变化省考会出现么"}
  ],
  "error_code": 0
}
```

未登录状态下给的是通用推荐，不是基于你的历史。

---

## 排查

| 现象 | 原因 |
|---|---|
| 200 但没有正文 | 少了 `ai_page_type=ai_chat` 或 `search_channel=aweme_ai_chat` |
| `status_code` 非 200 | 上游风控，等会儿或降频 |
| 帧里没有 `generation_spans` | 上游改了卡片结构，解析要跟着改 |
| 引用列表是空的 | 这次查询本来就没引用视频 |
| 连接建立后立刻断 | 上游 SSE 挂得久，客户端超时太短 |
| 追问像是没上下文 | `device_id` 变了，或者没带 `conversation_id` |
