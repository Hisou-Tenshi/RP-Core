<!-- prompt: tool_notice_fetch_url_limit -->
SYSTEM NOTICE: `fetch_url` 已达到本轮硬性上限（最多 {max_calls} 次）。请改用已有信息。
<!-- /prompt -->

<!-- prompt: tool_notice_read_config_limit -->
[SYSTEM NOTICE] read_config_file 已达到本轮硬性上限（最多 {max_calls} 次）。
<!-- /prompt -->

<!-- prompt: tool_notice_search_web_limit -->
SYSTEM NOTICE: `search_web` 已达到本轮硬性上限（最多 {max_calls} 次）。请停止联网搜索，直接用现有信息回答。
<!-- /prompt -->

<!-- prompt: tool_args_parse_error -->
Error: 工具 {name} 的参数无法解析（{error}）。请重新发起调用，并确保参数是合法 JSON。
<!-- /prompt -->

<!-- prompt: tool_args_parse_error_openai -->
Error: 工具 {name} 的参数无法解析（{error}）。请重新发起调用，并确保 arguments 是合法 JSON。
<!-- /prompt -->

<!-- prompt: tool_error_tool_not_found -->
Error: Tool {name} not found.
<!-- /prompt -->

<!-- prompt: read_config_file_truncated_body -->
以下是文件 `{path}` 的截断内容（过长已截断）。
---
{content}
<!-- /prompt -->

<!-- prompt: timestamp_prefix_system_note -->


【重要】对话上下文中如出现形如 `[YYYY-MM-DD HH:MM:SS UTC+8]` 的前缀，它只是系统注入的时间戳元数据。请不要在输出里复写/引用/保留这种前缀，直接从正文开始。
<!-- /prompt -->

<!-- prompt: reply_timestamp_prefix_system_note -->


【重要】对话上下文中消息开头若出现时间标记（如 `（N分钟前）`、`（今天上午3点）`、`（7月23日 星期四 17时03分）` 等各类日期/相对时间前缀），或形如 `[YYYY-MM-DD HH:MM:SS UTC+8]` 的前缀，它们只是系统注入的时间戳元数据（用于定位上下文），不是用户或你需要复写的内容。请在最终回复中不要复写、不要引用、不要保留这类前缀；直接从正文开始回答。
<!-- /prompt -->

<!-- prompt: no_send_reply_note -->
【系统提示】这条消息你当时已经决定不回他了，没有发消息。它已经处理完了，不是还没来得及回；下次别把它当成还没回的消息，连着后面的消息一起重新回。
<!-- /prompt -->
