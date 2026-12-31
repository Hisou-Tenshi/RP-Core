Current time: {now_str}
Target intent: {target}
User query: {query}
Conversation context (truncated):
{history_context}

Policy (may be empty): {policy_json}
Already tried terms: {tried_terms}

We have unsatisfactory/insufficient evidence. Propose improved search terms.
Rules:
- Return short, entry-like terms, not long natural language.
- If target includes history: for each important entity, include BOTH a Chinese name and an official Japanese name if exists.
- If target includes web_search: provide English terms and ALSO 1-3 Japanese terms if English may be ambiguous or if the title/name is Japanese.
- Do NOT include site: restrictions in the terms.

Current evidence snapshot (truncated):
{current_evidence}

Output JSON schema:
{{
  "history_cn": ["..."],
  "history_ja": ["..."],
  "web_en": ["..."],
  "web_ja": ["..."],
  "blocked_sites": ["optional domains to avoid"],
  "reason": "one sentence"
}}