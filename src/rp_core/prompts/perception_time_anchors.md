<!-- prompt: perception_time_anchor_day -->
现在是{year}年{month}月{day}日{tod}{hhmm}（{tz_label}）。
<!-- /prompt -->

<!-- prompt: perception_time_anchor_fallback -->
现在是{tz_label} {current_time_str}。
<!-- /prompt -->

<!-- prompt: perception_time_anchor_night_owl -->
{night_owl_note}现在是{year}年{month}月{day}日凌晨{hhmm}（{tz_label}），主观上今日仍属于{sub_month}月{sub_day}日。
<!-- /prompt -->

<!-- prompt: perception_time_anchor_night_owl_note -->
「注」现在是凌晨过零点，主观上仍属于昨日。下文「今天」指的是 {yesterday_md} 至昨天深夜这段时间。

<!-- /prompt -->

<!-- prompt: perception_source_query_prefix -->
[系统级感知层触发 - {role_name}主动起念]
<!-- /prompt -->
