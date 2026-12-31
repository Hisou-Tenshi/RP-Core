# SPDX-License-Identifier: AGPL-3.0-only

from _rp_prompts import core_prompt as _core_prompt

import os

from config.env_boot import PROJECT_ROOT

from config.providers import *

SYSTEM_DIR = os.environ.get("RP_SYSTEM_DIR") or os.path.join(PROJECT_ROOT, "data")

NSFW_TOPIC_STATE_FILE_PATH = os.path.join(SYSTEM_DIR, "nsfw_topic_state.json")

LOG_FILE_NAME = 'tenshi_log.json'

LOG_FILE_PATH = os.path.join(PROJECT_ROOT, 'data', LOG_FILE_NAME)

LOCK_FILE_PATH = os.path.join(PROJECT_ROOT, 'data', LOG_FILE_NAME)

CONTEXT_COMPRESSION_FILE_PATH = os.path.join(PROJECT_ROOT, 'data', 'context_compressions.json')

CONTEXT_COMPRESSION_LOCK_FILE_PATH = CONTEXT_COMPRESSION_FILE_PATH

KB_FILE_PATH = os.path.join(PROJECT_ROOT, 'data', 'knowledge_base.json')

WEATHER_SNAPSHOT_FILE_PATH = os.path.join(PROJECT_ROOT, 'data', 'weather_context.json')

BOND_STATE_FILE_PATH = os.path.join(PROJECT_ROOT, 'data', 'bond_state.json')

BOND_LEDGER_FILE_PATH = os.path.join(PROJECT_ROOT, 'data', 'bond_ledger.json')

HISTORY_FILE_PATH = os.path.join(PROJECT_ROOT, 'data', 'world_history.json')

DOWNLOAD_DIR_NAME = 'downloads'

DOWNLOAD_DIR_PATH = os.path.join(PROJECT_ROOT, DOWNLOAD_DIR_NAME)

CACHE_FILE_PATH = os.path.join(SYSTEM_DIR, 'embedding_cache.pkl')

SYNC_LOG_PATH = os.path.join(PROJECT_ROOT, 'logs', 'sync_log.txt')

DEBUG_LOG_PATH = os.path.join(PROJECT_ROOT, 'logs', 'debug.log')

LLM_TRACE_PATH = os.path.join(PROJECT_ROOT, 'logs', 'llm_trace.jsonl')

PERCEPTION_STATE_FILE_PATH = os.path.join(SYSTEM_DIR, 'perception_state.json')

SUMMARY_CURSOR_FILE = os.path.join(SYSTEM_DIR, 'summary_cursor.json')

SUMMARY_LOCK_FILE_PATH = SUMMARY_CURSOR_FILE

SUMMARY_UPDATE_LOG_PATH = os.path.join(PROJECT_ROOT, 'logs', 'summary_update.log')

SUMMARY_LLM_TRACE_PATH = os.path.join(PROJECT_ROOT, 'logs', 'summary_llm_trace.jsonl')

GITHUB_ACTIONS = os.getenv('GITHUB_ACTIONS') == 'true'

GITHUB_OUTPUT = os.getenv('GITHUB_OUTPUT')

MSG_TEXT = os.getenv('MSG_TEXT')

MSG_CHAT_ID = os.getenv('MSG_CHAT_ID')

MSG_USER_ID = os.getenv('MSG_USER_ID')

MSG_ID = os.getenv('MSG_ID')

MSG_FILE_ID = os.getenv('MSG_FILE_ID')

MSG_FILE_TYPE = os.getenv('MSG_FILE_TYPE')

MSG_FILE_NAME = os.getenv('MSG_FILE_NAME')

MSG_LOCATION = os.getenv('MSG_LOCATION')

IS_RANDOM_TRIGGER = os.getenv('IS_RANDOM_TRIGGER') == 'true'

MSG_DATE = os.getenv('MSG_DATE')

MSG_REPLY_TO = os.getenv('MSG_REPLY_TO')

CURRENT_WEATHER = os.getenv('CURRENT_WEATHER')

TELEGRAM_TOKEN = os.getenv('TELEGRAM_TOKEN')

ADMIN_ID = int(os.getenv('ADMIN_ID')) if os.getenv('ADMIN_ID') else None

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN")

REPO_NAME = os.getenv("REPO_NAME")

OWM_API_KEY = os.getenv("OWM_API_KEY")

QWEATHER_API_HOST = os.getenv("QWEATHER_API_HOST") or ""

QWEATHER_KID = (
    os.getenv("QWEATHER_KID")
    or os.getenv("QWEATHER_KEY_ID")
    or os.getenv("QWEATHER_CREDENTIAL_ID")
    or ""
)

QWEATHER_PROJECT_ID = os.getenv("QWEATHER_PROJECT_ID") or ""

QWEATHER_DEVELOPER_ID = os.getenv("QWEATHER_DEVELOPER_ID") or ""

QWEATHER_PRIVATE_KEY = os.getenv("QWEATHER_PRIVATE_KEY") or ""

AMAP_API_KEY = os.getenv("AMAP_API_KEY") or os.getenv("GAODE_API_KEY")

WEATHER_DEFAULT_LAT = __import__("_rp_role").weather_default('WEATHER_DEFAULT_LAT')

WEATHER_DEFAULT_LON = __import__("_rp_role").weather_default('WEATHER_DEFAULT_LON')

WEATHER_DEFAULT_PLACE_LABEL = __import__("_rp_role").weather_default('WEATHER_DEFAULT_PLACE_LABEL')

LOCATION_WEATHER_VALID_DAYS = int(os.getenv("LOCATION_WEATHER_VALID_DAYS") or 7)

TAVILY_KEY = os.getenv("TAVILY_KEY")

GPT_REASONING_EFFORT = os.getenv("GPT_REASONING_EFFORT") or "xhigh"

GPT_TOOL_REASONING_EFFORT = (os.getenv("GPT_TOOL_REASONING_EFFORT") or "").strip()

GLM_REASONING_EFFORT = (os.getenv("GLM_REASONING_EFFORT") or "high").strip() or "high"

GLM_REASONING_EFFORT_AGENT = (
    os.getenv("GLM_REASONING_EFFORT_AGENT") or "max"
).strip() or "max"

MASTER_KEY_SOURCE = os.getenv("MASTER_KEY_SOURCE") or ""

INTENT_ANALYSIS_PROMPT = _core_prompt("intent_analysis")

SEARCH_AGENT_PROMPT = _core_prompt("search_agent")

IMAGE_CAPTION_PROMPT = _core_prompt("image_caption")

PREFERENCE_TABOOS_LITE_MERGE_PROMPT_TEMPLATE = _core_prompt("preference_taboos_lite_merge")

IDENTITY_FACTS_LITE_MERGE_PROMPT_TEMPLATE = _core_prompt("identity_facts_lite_merge")

SUMMARY_PROMPT_TEMPLATE = _core_prompt("summary_prompt")

BOND_EVIDENCE_PROMPT_TEMPLATE = _core_prompt("bond_evidence_prompt")

BOND_REFLECT_PROMPT_TEMPLATE = _core_prompt("bond_reflect_prompt")

SEGMENT_PROMPT_TEMPLATE = _core_prompt("segment_prompt")

IMAGE_NO_TEXT_FALLBACK = (
    os.getenv("IMAGE_NO_TEXT_FALLBACK")
    or "（对方发来了一张图，没有配文字。）"
)

IMAGE_FILE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".heic")

CONTEXT_COMPRESSION_PROMPT_TEMPLATE = _core_prompt("context_compression_prompt")

GROK_PRE_ROUTE_PROMPT = _core_prompt("grok_pre_route")

GROK_NSFW_CHECK_PROMPT = GROK_PRE_ROUTE_PROMPT

GROK_PRE_DIALOG_ROUTING_PROMPT = _core_prompt("grok_pre_dialog_routing")

GROK_DIALOG_GRADE_PROMPT = _core_prompt("grok_dialog_grade")

NSFW_REWRITE_PROMPT = _core_prompt("nsfw_rewrite")

CHAT_IMPORTANCE_RUBRIC_V1 = _core_prompt("chat_importance_rubric")

EVALUATOR_PROMPT_TEMPLATE = _core_prompt("evaluator_prompt")

TEMP_SUMMARY_PROMPT_TEMPLATE = _core_prompt("temp_summary_prompt")

CONTEXT_COMPRESSION_SYSTEM = _core_prompt("context_compression_system")

REPLY_REVIEW_AUDIT_PREFIX = _core_prompt("reply_review_audit_prefix")

REPLY_REVIEW_SYSTEM = _core_prompt("reply_review_system")

SEARCH_AGENT_CONTEXT_WRAPPER = _core_prompt("search_agent_context_wrapper")

READ_CONFIG_FILE_TRUNCATED_BODY = _core_prompt("read_config_file_truncated_body")

REPLY_RETRY_NOTE_BODY = _core_prompt("reply_retry_note_body")

SUMMARY_USER_WRAPPER = _core_prompt("summary_user_wrapper")

BOND_REFLECT_SYSTEM = _core_prompt("bond_reflect_system")

GROK_PRE_ROUTING_USER_TEMPLATE = _core_prompt("grok_pre_routing_user_template")

TEMP_SUMMARY_SECTION_TITLE = _core_prompt("temp_summary_section_title")
