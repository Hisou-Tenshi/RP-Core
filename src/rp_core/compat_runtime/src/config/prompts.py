# SPDX-License-Identifier: AGPL-3.0-only

from _rp_prompts import core_prompt as _core_prompt

from _rp_prompts import persona_prompt as _persona_prompt

INNER_CUE = _persona_prompt("inner_cue", _core_prompt("inner_cue"))
INNER_BOUNDARY = _core_prompt("inner_boundary")
INNER_ORDINARY_PAIR = _persona_prompt("inner_ordinary_pair", _core_prompt("inner_ordinary_pair"))
INNER_PRIVATE_PAIR = _core_prompt("inner_private_pair")

PERCEPTION_SITUATION_HEADER = _persona_prompt("perception_situation_header")

NO_SEND_REPLY_NOTE = _core_prompt("no_send_reply_note")

PERCEPTION_EVENT_SCHEDULED_DESCRIPTION = _persona_prompt("perception_event_scheduled_description")

PERCEPTION_EVENT_SCHEDULED_MANUAL_NOTE_TEMPLATE = _persona_prompt("perception_event_scheduled_manual_note", '{schedule_note}\n{planned_bj}')

PERCEPTION_EVENT_AUTO_DESCRIPTION = _persona_prompt("perception_event_auto_description")

PERCEPTION_PROMPT_TEMPLATE = _persona_prompt("perception_prompt", '{description}\n{situation_block}\n{manual_note}')

PERCEPTION_SOURCE_QUERY_PREFIX_TEMPLATE = _core_prompt("perception_source_query_prefix")

PERCEPTION_TIME_ANCHOR_NIGHT_OWL_NOTE_TEMPLATE = _core_prompt("perception_time_anchor_night_owl_note")

PERCEPTION_TIME_ANCHOR_NIGHT_OWL_TEMPLATE = _core_prompt("perception_time_anchor_night_owl")

PERCEPTION_TIME_ANCHOR_DAY_TEMPLATE = _core_prompt("perception_time_anchor_day")

PERCEPTION_TIME_ANCHOR_FALLBACK_TEMPLATE = _core_prompt("perception_time_anchor_fallback")

PERCEPTION_TIME_OF_DAY_EARLY = "清早"

PERCEPTION_TIME_OF_DAY_MORNING = "上午"

PERCEPTION_TIME_OF_DAY_NOON = "中午"

PERCEPTION_TIME_OF_DAY_AFTERNOON = "下午"

PERCEPTION_TIME_OF_DAY_EVENING = "傍晚"

PERCEPTION_TIME_OF_DAY_NIGHT = "晚间"

PERCEPTION_TIME_OF_DAY_LATE_NIGHT = "深夜"

TIMESTAMP_PREFIX_SYSTEM_NOTE = _core_prompt("timestamp_prefix_system_note")

SEARCH_MEMORY_TRUNCATION_NOTE = _persona_prompt("search_memory_truncation_note")

SEARCH_MEMORY_NO_RESULTS_NOTICE = _core_prompt("search_memory_no_results_notice")

TOOL_NOTICE_SEARCH_WEB_LIMIT_TEMPLATE = _core_prompt("tool_notice_search_web_limit")

TOOL_NOTICE_FETCH_URL_LIMIT_TEMPLATE = _core_prompt("tool_notice_fetch_url_limit")

TOOL_NOTICE_READ_CONFIG_LIMIT_TEMPLATE = _core_prompt("tool_notice_read_config_limit")

TOOL_ERROR_TOOL_NOT_FOUND_TEMPLATE = _core_prompt("tool_error_tool_not_found")

CLAUDE_CORE_TOOLS = [
    {
        "name": "read_note",
        "description": "Read your own diary (Tenshi.json, one entry per day). Private to Tenshi, the user never sees it.",
        "input_schema": {
            "type": "object",
            "properties": {
                "n": {
                    "type": "integer",
                    "description": "How many most-recent days to return.",
                    "minimum": 1,
                    "maximum": 60
                }
            },
            "required": []
        }
    },
    {
        "name": "note_patch",
        "description": "Write today's diary entry (Tenshi.json). Only today's page can be written or edited; past days are read-only. op=write replaces today's whole entry, op=append adds a paragraph to it.",
        "input_schema": {
            "type": "object",
            "properties": {
                "operations": {
                    "type": "array",
                    "description": "Usually a single operation.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "op": {
                                "type": "string",
                                "enum": ["write", "append"]
                            },
                            "text": {
                                "type": "string",
                                "description": "Diary text: what happened today and what you thought about it. Not instructions for your future self."
                            }
                        },
                        "required": ["op", "text"]
                    }
                },
                "read_n": {
                    "type": "integer",
                    "description": "How many most-recent days to return in the tool result after writing.",
                    "minimum": 1,
                    "maximum": 60
                }
            },
            "required": ["operations"]
        }
    },
    {
        "name": "schedule_perception",
        "description": (
            "Schedule your own next proactive perception trigger (定时起念). "
            "Provide either an absolute Beijing-time (UTC+8) trigger time or a relative interval, plus a short note (附言) "
            "that will be injected into the perception layer when the timer fires."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "note": {
                    "type": "string",
                    "description": "附言：触发时注入感知层的内心提示/想做的事（必填）。"
                },
                "trigger_at": {
                    "type": "string",
                    "description": "绝对触发时间（北京时间 UTC+8），如 2026-05-25 14:30 或 2026-05-25 14:30:00。与 interval_* 二选一。"
                },
                "interval_minutes": {
                    "type": "integer",
                    "description": "相对当前时间的间隔（分钟）。与 trigger_at 二选一。",
                    "minimum": 1
                },
                "interval_hours": {
                    "type": "integer",
                    "description": "相对当前时间的间隔（小时）。可与 interval_minutes 叠加。",
                    "minimum": 1
                },
                "entries": {
                    "type": "array",
                    "description": "可选：一次批量登记多组定时任务；每项含 note 与 trigger_at 或 interval_*。",
                    "items": {
                        "type": "object",
                        "properties": {
                            "note": {"type": "string"},
                            "trigger_at": {"type": "string"},
                            "interval_minutes": {"type": "integer"},
                            "interval_hours": {"type": "integer"}
                        },
                        "required": ["note"]
                    }
                }
            },
            "required": []
        }
    },
    {
        "name": "read_skill",
        "description": (
            "Load the full markdown manual for an extended skill "
            "(search_memory, search_web, fetch_url, read_config_file). "
            "Call before using those tools when unsure."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "skill_id": {
                    "type": "string",
                    "description": "Skill id from the catalog, e.g. search_web or fetch_url."
                }
            },
            "required": ["skill_id"]
        }
    },
]

CLAUDE_EXTENDED_TOOLS = [
    {
        "name": "search_memory",
        "description": "Search local memories and past conversations. See skill: search_memory (use read_skill first if unsure).",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "The search query or keywords."
                }
            },
            "required": ["query"]
        }
    },
    {
        "name": "search_web",
        "description": "Search the internet for real-time information. See skill: search_web (max 2 calls per turn).",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "The search query."
                }
            },
            "required": ["query"]
        }
    },
    {
        "name": "fetch_url",
        "description": (
            "Fetch an HTTP(S) URL and return html/md/txt/json content as text. "
            "See skill: fetch_url (max 3 calls per turn; GitHub URLs auto-auth in Actions)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": "HTTP or HTTPS URL to fetch."
                },
                "output_format": {
                    "type": "string",
                    "enum": ["auto", "html", "md", "txt", "json"],
                    "description": "Output format. Default auto-detect."
                },
                "max_chars": {
                    "type": "integer",
                    "description": "Max characters to return (optional).",
                    "minimum": 500,
                    "maximum": 50000
                }
            },
            "required": ["url"]
        }
    },
    {
        "name": "read_config_file",
        "description": "Inspect a file inside the project folder. See skill: read_config_file (max 3 calls per turn).",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Relative file path within the project root. Omit to get project tree first."
                }
            },
            "required": []
        }
    },
]

CLAUDE_TOOLS = CLAUDE_CORE_TOOLS + CLAUDE_EXTENDED_TOOLS

TOOL_LIMIT_SYSTEM_NOTICE = _persona_prompt("tool_limit_system_notice")

SEARCH_KEYWORD_REFINE_SYSTEM_PROMPT = _core_prompt("search_keyword_refine_system")

SEARCH_KEYWORD_REFINE_USER_TEMPLATE = _core_prompt("search_keyword_refine_user")

SEARCH_AGENT_SUMMARY_USER_TEMPLATE = _core_prompt("search_agent_summary_user")

MEMORY_SECTION_MARKER = _core_prompt("memory_section_marker")

MEMORY_SHARED_EXPERIENCE_HEADER = _persona_prompt("memory_shared_experience_header")

MEMORY_WORLD_HISTORY_HEADER = _core_prompt("memory_world_history_header")

MEMORY_WORLD_HISTORY_LOCAL_HEADER = _core_prompt("memory_world_history_local_header")

MEMORY_IMAGE_CONTEXT_HEADER = _persona_prompt("memory_image_context_header")

REPLY_TIMESTAMP_PREFIX_SYSTEM_NOTE = _core_prompt("reply_timestamp_prefix_system_note")

TOOL_ARGS_PARSE_ERROR_TEMPLATE = _core_prompt("tool_args_parse_error")

TOOL_ARGS_PARSE_ERROR_OPENAI_TEMPLATE = _core_prompt("tool_args_parse_error_openai")
