# Hermes Experience Log

整合 hermes-agent 在第三方 gateway（Xiaomi mify 场景为主）使用过程中积累的排障经验、架构理解、配置方案。
与 `apply.py` / `check.sh` 的 patch 主线并列，作为知识库。

## Timeline

- **2026-04-26**: `api_mode: anthropic_messages` 方向 — 发现 mify-claude 的 headers 被 Hermes 静默丢弃 + context_length 启动时刻绑定 → 演化为 R1/R2 六条 patches
- **2026-05-06**: `api_mode: codex_responses` 方向 — 发现 Azure gpt-5.5 / o3 / o4-mini **只支持 Responses API**（/v1/responses + `input` 字段，非 messages）→ **纯 config 解决，不需打 patch**

---

## 1. api_mode 四态全景

Hermes 的 `custom_provider` 支持四种 transport（定义见 `hermes_cli/runtime_provider.py:167 _VALID_API_MODES`）：

| api_mode | 端点 | Body 字段 | 典型场景 |
|---|---|---|---|
| `chat_completions`（默认） | `/v1/chat/completions` | `messages` | gpt-4 / gpt-5.0-5.4 / GLM / Qwen 等常规 OpenAI 兼容模型 |
| `anthropic_messages` | `/anthropic/v1/messages` | `messages`（Anthropic 格式） | mify-claude / MiniMax / Kimi Coding 等第三方 Anthropic-compatible gateway |
| `codex_responses` | `/v1/responses` | **`input`**（非 messages） | Azure Responses-only 模型：**gpt-5.5 / o3 / o4-mini**；OpenCode-Zen 上的 GPT-5 / Codex 系列 |
| `bedrock_converse` | AWS Bedrock Converse | — | AWS Bedrock 路径 |

关键适配器文件索引：

- `agent/transports/codex.py` — codex_responses transport 注册（`register_transport("codex_responses", ResponsesApiTransport)`）
- `agent/codex_responses_adapter.py` + `agent/auxiliary_client.py:1179-1200` — Responses ↔ chat.completions 双向 shim（`_convert_content_for_responses` 把 messages 转 input）
- `agent/anthropic_adapter.py` — anthropic_messages transport
- `hermes_cli/providers.py:38` — transport 三态常量

---

## 2. 2026-04-26 · R1+R2 patches（anthropic_messages 方向）

### 症状链
1. 用户切到 `pa/claude-sonnet-4-6` 看到 benign warning `could not verify ... model listing`（误以为是错）
2. 真错误在 `~/.hermes/logs/errors.log`：`400 - Not supported model pa/claude-sonnet-4-6`
3. 附带告警 `compression model context 128K vs threshold 500K`

### 根因 A — HTTP 头被丢弃
- config.yaml 的 `custom_providers.<name>.headers: {X-Model-Provider-Id: ppio}` 被 Hermes 静默丢弃
- `hermes_cli/config.py:2056` 的 `_KNOWN_KEYS` 白名单不含 `"headers"`，触发 warning 后 drop
- `agent/anthropic_adapter.py:build_anthropic_client` 只硬编码 `anthropic-beta` 等 header，不读 provider config
- mify 网关缺 `X-Model-Provider-Id` 无法路由到 ppio 后端 → 400

### 根因 B — context_length 启动时刻绑定
- 启动时 Hermes 按激活 provider 的 base_url 查 `models.<model>.context_length`，存 `self._config_context_length`
- 切 provider/model 后 `run_agent.py:2146` 仍用启动时的值（失效）
- `hermes_cli/model_switch.py:resolve_display_context_length` 完全不传 `config_context_length`
- `get_model_context_length` 本身支持该参数，但**调用者不传**

### 六条 patch 速查（详见 README.md）

| ID | 文件 | 做什么 |
|---|---|---|
| R1a | `hermes_cli/config.py` | `_KNOWN_KEYS` 加 `"headers"` |
| R1b | `hermes_cli/config.py` | `_normalize_custom_provider_entry` 保存 headers dict |
| R1c | `agent/anthropic_adapter.py` | `build_anthropic_client` 按 base_url 匹配 provider 并 merge `kwargs["default_headers"]` |
| R2a | `hermes_cli/config.py` | append `get_custom_model_context_length(base_url, model)` |
| R2b | `run_agent.py` | switch_to_model 时重查 per-model ctx |
| R2c | `hermes_cli/model_switch.py` | `resolve_display_context_length` 接受并使用 `config_context_length` |

### 验证关键点
- `client.default_headers` 含 `X-Model-Provider-Id: ppio` ✓（Anthropic SDK 每次请求合成用）
- `client._client.headers`（httpx 底层）**不含** default_headers，看这个会踩坑
- `resolve_display_context_length("pa/claude-sonnet-4-6", "mify-claude", base_url=...) == 1000000` ✓

### 打 patch + verify 流程
```bash
# 1. Official upgrade
hermes update
# 2. Re-apply patches（幂等）
cd ~/.hermes/patches && git pull && python3 apply.py
# 3. Verify
bash check.sh
# 4. Restart hermes
```

### config.yaml 必须配合
```yaml
custom_providers:
- name: mify-claude
  base_url: http://<mify-gateway>/anthropic
  api_key: sk-xxxxxxxx
  api_mode: anthropic_messages
  headers:
    X-Model-Provider-Id: ppio
  models:
    pa/claude-sonnet-4-6: {context_length: 1000000}
    pa/claude-opus-4-7:   {context_length: 1024000}
```

---

## 3. 2026-05-06 · gpt-5.5 Responses API（codex_responses 方向）

### 症状
Hermes 调 `azure_openai/gpt-5.5` 报 400：
```
OperationNotSupported: The completion operation does not work with the specified model, gpt-5.5
```
同 provider 下 `gpt-5.4` 正常工作。

### 根因
Azure 把 gpt-5.5 / o3 / o4-mini 等新推理模型**只暴露在 Responses API**：

| 端点 | Body | 模型 | 结果 |
|---|---|---|---|
| `/v1/chat/completions` | `messages` | gpt-5.5 | **400 OperationNotSupported** |
| `/v1/responses` | `input` | gpt-5.5 | **200 OK** |
| `/v1/responses` | `messages`（错用） | gpt-5.5 | 400 "Unsupported parameter: 'messages'" |
| `/v1/chat/completions` | `messages` | gpt-5.4 | 200 OK（5.4 仍向下兼容） |

### 对照 OpenCode 的启示（避坑）
OpenCode 用 `@ai-sdk/openai`，对 gpt-5.x / o 系列**自动切到 /v1/responses**。
**但**它的 fetch 拦截插件 `opencode-anthropic-tool-name-transformer.mjs:163` 只拦 `url.includes("/v1/chat/completions")`，因此 `/v1/responses` 请求**不会写入** plugin-debug.log 的 `[body]` 日志 → grep 看不到痕迹，容易误判"OpenCode 从没实际调过"。

**教训**：查拦截器匹配条件能解释 missing evidence。

### Hermes 侧修复 —— 纯 config，不打 patch
`codex_responses` transport 在 Hermes 里已完整：
- `agent/transports/codex.py:217` 注册 transport
- `agent/auxiliary_client.py:1179-1200` 的 `custom_mode == "codex_responses"` 分支实例化 `CodexAuxiliaryClient`
- shim 自动把 chat.completions 的 `messages` 转成 Responses 的 `input`

给 custom_provider 设 `api_mode: codex_responses` 即可。

### Picker 去重陷阱（关键！）
`hermes_cli/model_switch.py:1339`：
```python
group_key = (api_url, api_key)
```
**两 entry 若 base_url + api_key 都相同 → 合并成一组，第二个 entry 的 `api_mode` / `headers` 字段被静默覆盖。**

现象：新增 `mify-responses` provider 复用 `mify-all` 的 base_url + api_key，重启 Hermes 后 `/model` picker 里看不到 `mify-responses`。

#### 三种绕法

| Trick | 做法 | 推荐 |
|---|---|---|
| A | base_url 加显式 `:80` 端口（HTTP 默认，字符串不同，网络等价） | ✅ 已验证 mify 接受 |
| B | 改用 `key_env` 不设 `api_key`（`_KNOWN_KEYS` 支持），dedup key 的 api_key 分量 = "" | 可行，但两 entry 共用同 key 时不方便 |
| C | 改 name | ❌ 无效，group_key 不看 name |

### 完整 config.yaml 示例
```yaml
custom_providers:
- name: mify-all
  base_url: http://<mify-gateway>/v1
  api_key: sk-xxxxxxxx
  model: xiaomi/mimo-v2.5-pro
  models:
    azure_openai/gpt-5.4:   {context_length: 409600}
    # ...所有仍支持 chat/completions 的模型

- name: mify-responses       # 新 entry，独立 provider
  base_url: http://<mify-gateway>:80/v1   # :80 必须，否则被 picker 吞
  api_key: sk-xxxxxxxx        # 同 mify-all
  api_mode: codex_responses
  model: azure_openai/gpt-5.5
  models:
    azure_openai/gpt-5.5: {context_length: 409600}
    azure_openai/o3:      {context_length: 204800}
    azure_openai/o4-mini: {context_length: 204800}
```

重启 Hermes → `/model` 切 `mify-responses/azure_openai/gpt-5.5` → 发 `hi` 验证。

---

## 4. 通用排障脚手架

任何 Hermes + gateway 或"A 客户端能用 B 客户端不能用"类对比问题都可复用：

1. **读 request dump**
   - Hermes: `~/.hermes/sessions/request_dump_*.json`
   - 提取 `request.method` / `request.url` / `request.body.keys` / `error.param`
2. **对照客户端做同样 dump**
   - OpenCode: `~/.config/opencode/plugin-debug.log`
   - grep `Intercepting` / `[body]` / `ERROR` 按 endpoint 关键字分组统计
3. **curl 裸调两端点**（最强二分法）
   ```bash
   # chat/completions 方向
   curl -X POST http://<gateway>/v1/chat/completions \
     -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
     -d '{"model":"<M>","messages":[{"role":"user","content":"hi"}]}'
   # responses 方向
   curl -X POST http://<gateway>/v1/responses \
     -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
     -d '{"model":"<M>","input":"hi"}'
   ```
4. **grep log 统计 endpoint 频率** — 能发现"从没实际调过"或"插件拦截器没覆盖"这类 missing evidence
5. **查 client 源码分流关键词** — `api_mode` / `mode` / `transport` / `_should_use_*_responses_api`

## 5. 方法论教训

- **"X 能用"也是未验证假设** — 2026-05-06 会话因默认信任"OpenCode 能用 gpt-5.5"走了 2 轮错路；最终靠 curl 裸调两端点才锁定
- **客户端 vs gateway 责任归属** — curl 裸调同 endpoint 做对照是最干净的二分法
- **Missing evidence 也是证据** — plugin log 里没有请求痕迹，要查拦截器匹配条件而非直接假设"没调过"

---

## 6. 打 patch 时的跨 shell 陷阱（Windows cmd → WSL bash）

跑 `apply.py` / 诊断脚本时遇到的 5 大陷阱：

| # | 陷阱 | 对策 |
|---|---|---|
| 1 | `%` 被 cmd.exe 吞：`date +%Y%m%d` 经 wsl 变空串 | 写死日期字符串 |
| 2 | `<` 被当重定向：Python f-string 里尖括号在 cmd→WSL 被解析 | 避免字面尖括号，或 base64 传脚本 |
| 3 | heredoc 难通过：带引号/换行常报 `unexpected EOF` | 大脚本 Write 到 Windows temp → `wsl cp` → `wsl bash /tmp/xxx.sh` |
| 4 | Git-Bash MSYS 路径转换：`wsl /home/u/x` 变 `C:/Program Files/Git/home/u/x` | `MSYS_NO_PATHCONV=1 wsl ...` |
| 5 | bash 数组 `"${ARR[@]}"` 多层转义后清空 | 复杂脚本文件化 |

标准 playbook：
- 简单一行：`MSYS_NO_PATHCONV=1 wsl -e <cmd>`
- 复杂脚本：Write → Windows temp → `wsl cp /mnt/c/...` → `wsl bash /tmp/xxx.sh`

---

## 7. Upstream 升级响应流程

hermes-agent 升级到 >v0.11.0 时：

```bash
# 1. Official upgrade (Hermes pulls NousResearch/hermes-agent and reinstalls)
hermes update

# 2. Pull latest patch recipe
cd ~/.hermes/patches && git pull

# 3. Re-apply（idempotent，已打的跳过）
python3 apply.py

# 4. Verify
bash check.sh

# 5. Restart hermes
```

如果 `apply.py` 报 `anchor not found`：
1. 打开报错 patch ID 对应源文件
2. 找到对应函数/段的**新版**内容
3. 更新 `R*_OLD` 字符串为 upstream 新版内容
4. 确保 `R*_SENTINEL` 在新版文件里仍**唯一**
5. 重跑 `apply.py`

**config.yaml 改动**（headers、`:80`、`codex_responses`）**不会被 Hermes 升级覆盖**，无需重新配置。

---

## 8. 相关参考

- hermes-agent upstream: https://github.com/NousResearch/hermes-agent
- This patch repo: https://github.com/bamboodew/hermes-patches
- Azure Responses API docs: https://go.microsoft.com/fwlink/?linkid=2197993
- OpenCode fetch plugin (lesson source): `~/.config/opencode/plugins/opencode-anthropic-tool-name-transformer.mjs`

## 9. 维护说明

- 本文件覆盖**知识/经验/方法论**，对应 README.md 覆盖的**操作手册/patch 列表**
- 有新的 Hermes 排障成果，在 § Timeline 追加一行 + 在相应章节补小节即可
- 不要在本文件写真实 api_key / 完整内部 URL；用 `<mify-gateway>` / `sk-xxxxxxxx` 占位符
