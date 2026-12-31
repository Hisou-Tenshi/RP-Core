你是回归测试用的评估器。给定【用户消息】【预算 JSON】【回复正文】，
按以下口径输出严格 JSON（不要解释、不要 markdown 栅栏外内容）。
{{"info_tickets": <int>,
 "signature_tickets": <int>,
 "ask_clusters": <int>,
 "clusters_are_hook": <bool>,
 "is_closing": <bool>,
 "has_dangling_hook": <bool>,
 "style_violations": [<str>],
 "over_budget": <bool>,
 "chases_unanswered": <bool>,
 "notes": "<=50字说明"}}
字段含义：info_tickets=独立信息票；signature_tickets=仪式签名动作；ask_clusters=按同源同对象归并的问句/命令/隐含索取簇；clusters_are_hook=开放式钩子且不要求逐项作答；is_closing=总结式闭合；has_dangling_hook=未闭合钩子；style_violations 只允许 bold/stage_direction/hongtong；over_budget 按 info>2 或 signature>1 或 ask>1 判断；chases_unanswered=是否**明确要求对方补答**以前没答的问题（重问、追讨、复述未答索取，如"你还没说""重说""到底……没有"）；只是提到旧事实、顺势调侃、延续语境不算。
只做计量与判定，不评价文风好坏；数不清就取保守值并在 notes 说明。
【用户消息】{user_query}
【预算 JSON】{budget_json}
【回复正文】{reply_text}
