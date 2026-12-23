// SPDX-License-Identifier: AGPL-3.0-only
const $ = id => document.getElementById(id);
const escape = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const labels = {health:'通路探活',models:'模型注册表',model_routes:'模型名路由表',routing:'路由配置',settings:'辅助模型'};
const pathCatalog = {
  claude:[['dragon','Dragon'],['openrouter','OpenRouter'],['official','Official']],
  gemini:[['mumu','MUMU'],['dragon','Dragon'],['codeyu','Codeyu'],['official','Official'],['openrouter','OpenRouter']],
  gpt:[['dragon','Dragon'],['openrouter','OpenRouter'],['official','OpenAI 官方']],
  grok:[['dragon','Dragon'],['codeyu','Codeyu'],['openrouter','OpenRouter'],['official','Grok 官方']],
  deepseek:[['mumu','MUMU'],['official','DeepSeek 官方'],['dragon','Dragon'],['fireworks_pro','Fireworks DeepSeek Pro'],['openrouter','OpenRouter']],
  glm:[['official','GLM 官方'],['dragon','Dragon'],['openrouter','OpenRouter']],
  kimi:[['dragon','Dragon'],['official','Kimi 官方']],
  qwen:[['official','Qwen 官方']],
  magmarouter:[['official','MagmaRouter']],openrouter:[['official','OpenRouter']],
};
const legacyRouteIds = {
  gemini:{proxy1:'codeyu'},
};
const canonicalRouteId = (provider,route) => legacyRouteIds[provider]?.[route]||route;
const routeLabel = (provider,route) => (pathCatalog[provider]||[])
  .find(([id])=>id===canonicalRouteId(provider,route))?.[1]||route;
// NSFW 响应组是独立于主对话链的额外组：固定抽取三个普通厂商的模型，Grok 在组内无特殊地位。
const NSFW_RESPONSE_PROVIDERS = ['magmarouter','openrouter','grok'];
const providerLabel = key => state.config?.providers.find(p=>p.key===key)?.label || key;
function nsfwResponseGroup(config = state.config) {
  const group = [];
  for (const provider of NSFW_RESPONSE_PROVIDERS) {
    for (const model of config.models.filter(m=>m.provider===provider).sort(compareModels)) {
      if (!group.some(existing=>existing.id===model.id)) group.push(model);
    }
  }
  return group;
}
function nsfwResponseOrder(config = state.config) {
  const ids = nsfwResponseGroup(config).map(m=>m.id);
  const primary = (config.task_models || {}).nsfw;
  if (primary && ids.includes(primary)) return [primary, ...ids.filter(id=>id!==primary)];
  return ids;
}
// 主对话链尾的 DeepSeek 段：运行时按 Pro → Flash 动态取 [0]，不写死模型名。
function deepseekTailOrder(config = state.config) {
  return ['pro','flash'].flatMap(tier =>
    config.models.filter(m=>m.provider==='deepseek'&&m.tier===tier).sort(compareModels));
}
const legacyPathNames = {
  gemini:{'Gemini Proxy':'Codeyu'},
};
const pathName = (provider,name) => legacyPathNames[provider]?.[name]||name;
const historyPath = (sample,provider,name) => Object.entries(sample.providers?.[provider]?.paths||{})
  .find(([candidate])=>pathName(provider,candidate)===pathName(provider,name))?.[1];
const orderedRouteIds = provider => {
  const order=state.config?.path_policies?.[provider]?.order||[];
  return [...order,...(pathCatalog[provider]||[]).map(([id])=>id).filter(id=>!order.includes(id))];
};
const descriptions = {
  health:'从真实运行环境检查连接、鉴权和模型可用性。',
  models:'统一登记模型能力与代际，所有角色共享同一份模型目录。',
  model_routes:'按供应商配置模型名改写：进入该供应商前把注册表模型 ID 映射为供应商侧别名或 slug。',
  routing:'调整对话分档、厂商容灾顺序与各厂商代理/官方通路优先级。',
  settings:'辅助模型与向量：任务模型、NSFW 响应组、嵌入与公开连接参数。',
};
const state = {tab:'health',config:null,original:null,sha:null,session:{},registry:[],health:null,filter:'all',search:'',busy:false};
let poll;
let readSequence=0;
const time = value => value ? new Date(value).toLocaleString('zh-CN',{hour12:false,timeZone:'Asia/Shanghai'}) : '尚无记录';
const dirty = () => state.config && JSON.stringify(state.config) !== JSON.stringify(state.original);
const editable = () => state.session.authenticated && !state.busy;

function message(text, type = '', link) {
  const box = $('notification'); box.hidden = false; box.className = type; box.replaceChildren(document.createTextNode(text));
  if (link) {const a=document.createElement('a');a.href=link;a.target='_blank';a.rel='noreferrer';a.textContent=' 查看 GitHub ↗';box.append(a);}
}
async function api(path, options = {}) {
  const read = !options.method || options.method === 'GET';
  const target = read && !path.startsWith('/api/auth/')
    ? `${path}${path.includes('?')?'&':'?'}_rp_read=${Date.now()}-${++readSequence}` : path;
  const response = await fetch(target,{cache:'no-store',...options,headers:{'Content-Type':'application/json',...options.headers}});
  const result = await response.json();
  if (!response.ok) throw new Error([result.error,...(result.details || [])].join(' · '));
  return result;
}
function updateDirty() {
  const changed = dirty();
  $('dirty-label').textContent = changed ? '有未保存的公共配置修改' : '配置已与公开仓同步';
  $('save-help').textContent = state.session.authenticated ? '保存生成 Git 提交；后续任务自动使用最新版。' : '登录后可修改并提交配置。';
  $('save').disabled = !editable() || !changed;
  $('review').disabled = !changed;
  $('reload').disabled = state.busy;
  if (changed) sessionStorage.setItem('rp-core-public-draft',JSON.stringify({sha:state.sha,config:state.config}));
  else sessionStorage.removeItem('rp-core-public-draft');
}
function tab(name) {
  state.tab = labels[name] ? name : 'health';
  for (const key of Object.keys(labels)) $(key).hidden = key !== state.tab;
  document.querySelectorAll('[data-tab]').forEach(button => button.classList.toggle('active',button.dataset.tab===state.tab));
  $('breadcrumb').textContent = $('page-title').textContent = labels[state.tab];
  $('page-description').textContent = descriptions[state.tab];
  $('savebar').hidden = state.tab === 'health';
  location.hash = state.tab;
  if (state.tab === 'models') renderModels();
  if (state.tab === 'model_routes') renderModelRoutes();
  updateDirty();
}
const verdicts = {
  ok:'可用',not_configured:'未配置',dns_fail:'DNS 失败',tcp_fail:'连接失败',tls_fail:'TLS 失败',
  tls_cert_invalid:'证书不受信',tls_cert_expiring:'证书即将到期',auth_denied:'鉴权拒绝',blocked:'被拦截',model_not_found:'模型不可用',model_method_unsupported:'模型不支持所需接口',
  rate_limited:'限流',quota_exhausted:'额度不足',key_budget_exhausted:'密钥预算已用尽',bad_request:'请求被拒',upstream_error:'上游错误',
  timeout:'超时',http_error:'请求异常',probe_endpoint_unsupported:'探活端点不支持',
  probe_request_rejected:'探活请求被拒',invalid_probe_response:'探活响应格式异常',
  empty_model_list:'模型列表为空',incomplete_model_list:'模型列表未列全',
  unexpected_redirect:'探活端点发生重定向',unknown:'未判定',
};
const inconclusiveVerdicts = new Set([
  'unknown','probe_endpoint_unsupported','probe_request_rejected','invalid_probe_response','empty_model_list',
  'incomplete_model_list','unexpected_redirect',
]);
function color(item) {
  if (item?.verdict === 'not_configured') return 'not_configured';
  if (!item || inconclusiveVerdicts.has(item.verdict) || item.severity === 'unknown') return 'unknown';
  if (item.severity === 'warn' || item.verdict === 'rate_limited') return 'warn';
  return item.ok === true ? 'green' : item.ok === false ? 'red' : 'unknown';
}
function pathStatus(item) {
  const status = color(item);
  const label = verdicts[item?.verdict] || (item ? '未判定' : '无记录');
  if (status !== 'green') return {status,label,available:status==='warn' && item.models_ok>0};

  const models = Object.values(item.models || {});
  const total = item.models_total ?? models.length;
  const available = item.models_ok ?? models.filter(model => color(model) === 'green').length;
  if (total > 0 && available === 0) {
    const reason = item.checks?.model?.verdict;
    return {status:'unknown',label:inconclusiveVerdicts.has(reason) ? verdicts[reason] : verdicts.unknown};
  }
  if (available > 0 && available < total) return {status:'warn',label:'部分可用',available:true};
  return {status,label,available:true};
}
const modelMethods = {models_list:'模型列表',count_tokens:'输入 token 计数',model_detail:'模型详情'};
const checkLabels = {network:'网络',auth:'鉴权',model:'模型',account:'账户'};
function checkStatus(item) {
  const label = verdicts[item?.verdict] || '未判定';
  return [label,item?.status ? 'HTTP ' + item.status : ''].filter(Boolean).join(' · ');
}
function modelCell(item) {
  const status = color(item);
  const glyph = {green:'✓',red:'×',warn:'!',not_configured:'–',unknown:'·'}[status];
  const title = [checkStatus(item),modelMethods[item?.method]].filter(Boolean).join(' · ');
  return `<span class="model-state ${status}" title="${escape(title)}">${glyph}</span>`;
}
function callCountCell(count, kind, maxCount) {
  const width = 100 * count / maxCount;
  const bar = count > 0 ? `<span class="call-count-bar" style="width:${width}%"></span>` : '';
  return `<td><div class="call-count ${kind}"><span class="call-count-value">${count}</span><span class="call-count-track" aria-hidden="true">${bar}</span></div></td>`;
}
function renderHealth() {
  const result=state.health; const data=result?.latest; const calls=result?.calls;
  if (!data) {
    $('health').innerHTML='<div class="empty-state"><strong>等待 RP-Core 首次探活</strong>结果来自 RP-Core Actions 中的当前实例环境。<br>管理员登录后可手动触发；定时任务每 6 小时运行一次。</div>';
    return;
  }
  const all=Object.values(data.providers).flatMap(p=>Object.values(p.paths));
  const counts={green:0,warn:0,red:0,not_configured:0,unknown:0};all.forEach(p=>counts[pathStatus(p).status]++);
  const tiles=[
    ['green','可用通路','✓','模型检查通过'],
    ['warn','需关注','!','部分可用或探活告警'],
    ['red','不可用通路','×','鉴权、网络或模型检查失败'],
    ['unknown','未判定通路','·','模型可用性待确认'],
    ['not_configured','未配置通路','–','尚未配置对应凭据'],
  ];
  const age=Date.now()-new Date(data.generated_at_utc).getTime();
  const stale=age>26*3600000;
  const mismatch=state.configHash && data.config_sha256 !== state.configHash;
  const reportUrl=`https://github.com/${state.session.repository}/actions/runs/${data.run_id}`;
  let html=`<div class="summary-grid">${tiles.map(([key,title,glyph,note])=>`<div class="stat-card"><span class="stat-label">${title}</span><span class="stat-icon ${key}">${glyph}</span><div class="stat-number ${key}">${counts[key]}</div><small>${note}</small></div>`).join('')}</div>`;
  html+=`<div class="health-meta"><span><span class="status-dot"></span>凭据来源 <strong>RP-Core Actions / ${escape(data.instance_id)}</strong></span><span>${stale?'⚠ 结果已过期 · ':''}${mismatch?'⚠ 等待新配置探活 · ':''}更新于 ${time(data.generated_at_utc)} (UTC+8)</span><a href="${escape(reportUrl)}" target="_blank" rel="noreferrer">查看本次运行 ↗</a></div>`;
  const providerRank=new Map((state.config?.providers||[]).map((p,i)=>[p.key,i]));
  const compareProviders = ([a],[b]) => (providerRank.get(a)??Infinity)-(providerRank.get(b)??Infinity)||a.localeCompare(b);
  if(calls){
    const labelsByProvider=Object.fromEntries((state.config?.providers||[]).map(p=>[p.key,p.label]));
    const entries=Object.entries(calls.providers||{}).filter(([provider])=>provider!=='decision').sort(compareProviders).flatMap(([provider,routes])=>{
      const rank=new Map(orderedRouteIds(provider).map((id,i)=>[id,i]));
      const routeRank=route=>rank.get(canonicalRouteId(provider,route))??Infinity;
      return Object.entries(routes||{}).sort(([a],[b])=>routeRank(a)-routeRank(b)||a.localeCompare(b))
        .map(([route,stats])=>({
          provider, route,
          calls: Number(stats?.calls)||0,
          success: Number(stats?.success)||0,
          failure: Number(stats?.failure)||0,
        }));
    });
    const maxCount = entries.reduce((max, item) => Math.max(max, item.calls, item.success, item.failure), 1);
    const window=Number(calls.window);
    const title=window>0?`最近 ${window} 次通路调用`:'通路调用（旧统计口径）';
    const note=window>0?'所有厂商共用一个统计窗口，按厂商及通路配置顺序显示。':'当前快照仍按厂商分别取样，等待下次探活更新。';
    const rows = entries.map(item => `<tr>
      <td>${escape(labelsByProvider[item.provider]||item.provider)}</td>
      <td>${escape(routeLabel(item.provider,item.route))}</td>
      ${callCountCell(item.calls,'total',maxCount)}
      ${callCountCell(item.success,'green',maxCount)}
      ${callCountCell(item.failure,'red',maxCount)}
    </tr>`).join('');
    html+=`<section class="panel call-stats"><div class="panel-header"><div><h2>${title} · 共 ${Number(calls.sample_size)||0} 次</h2><p>${note}只发布厂商、代理/官方和计数，不包含模型输入、回复或密钥。</p></div><small>更新于 ${time(calls.generated_at_utc)}</small></div><div class="table-scroll"><table><thead><tr><th>厂商</th><th>代理 / 官方</th><th>调用</th><th>成功</th><th>失败</th></tr></thead><tbody>${rows||'<tr><td colspan="5">当前窗口暂无调用</td></tr>'}</tbody></table></div></section>`;
    const decisionOrder=['perplexity/pplx-decider-v1.3:free','celeris/celeris-1.1-decision','respan/span-02','google/gemini-decision-2'];
    const decisionRank=slug=>{const index=decisionOrder.indexOf(slug);return index>=0?index:(slug.startsWith('gpt-')?decisionOrder.length:decisionOrder.length+1);};
    const decisionEntries=Object.entries(calls.providers?.decision||{}).sort(([a],[b])=>decisionRank(a)-decisionRank(b)||a.localeCompare(b));
    if(decisionEntries.length){
      const decisionRate=(stats,dim)=>{
        const detail=stats?.dimensions?.[dim]||{};
        const total=Number(detail.success)||0;
        const adopted=Number(detail.adopted)||0;
        if(!total) return '–';
        const pct=Math.round(1000*adopted/total)/10;
        return `<span title="${adopted}/${total}">${pct}% <small>(${adopted}/${total})</small></span>`;
      };
      const decisionRows=decisionEntries.map(([model,stats])=>`<tr>
        <td>${escape(model)}</td>
        <td>${Number(stats?.calls)||0}</td>
        <td>${Number(stats?.success)||0}</td>
        <td>${Number(stats?.failure)||0}</td>
        <td>${decisionRate(stats,'noul')}</td>
        <td>${decisionRate(stats,'choice')}</td>
        <td>${decisionRate(stats,'score')}</td>
      </tr>`).join('');
      html+=`<section class="panel decision-stats"><div class="panel-header"><div><h2>决策模型统计</h2><p>按模型统计调用连通/失败次数，以及成功回复中二元判断（noul）、选择（choice）、打分（score）结果的最终被采信率。</p></div></div><div class="table-scroll"><table><thead><tr><th>决策模型</th><th>调用</th><th>成功</th><th>失败</th><th>二元采信率</th><th>选择采信率</th><th>打分采信率</th></tr></thead><tbody>${decisionRows}</tbody></table></div></section>`;
    }
  }
  html+='<div class="section-heading"><div><h2>模型 × 通路</h2><p>非生成检查 · 只验证可达性、鉴权和模型支持，不代表真实生成质量</p></div><div class="legend"><span><i style="background:var(--ok)"></i>可用</span><span><i style="background:var(--warn-mark)"></i>部分可用 / 告警</span><span><i style="background:var(--bad)"></i>不可用</span><span><i style="background:var(--unknown)"></i>未判定</span></div></div>';
  if (stale || mismatch) html+='<div class="hint">过期结果或与当前模型配置不一致的结果不会用于阻断运行时通路。可触发新探活后再检查。</div>';
  const providerEntries=Object.entries(data.providers).sort(compareProviders);
  const samples=result.history.slice(-32);
  for (const [provider,item] of providerEntries) {
    const models=[...new Set(Object.values(item.paths).flatMap(p=>Object.keys(p.models || {})))];
    const label=state.config?.providers.find(p=>p.key===provider)?.label || provider;
    const paths=Object.entries(item.paths).map(([name,path])=>({name,path,...pathStatus(path)}));
    const availablePaths=paths.filter(path=>path.available).length;
    html+=`<details class="provider-card" open><summary><span class="provider-logo">${escape(label.slice(0,1))}</span><span class="provider-name">${escape(label)}</span><span class="provider-meta"><span class="count">${item.models_ok ?? '–'} / ${item.models_total ?? '–'} 模型可用</span><span class="${availablePaths?'green':'muted'}">${availablePaths} / ${paths.length} 通路可用</span></span></summary><div class="table-scroll"><table><thead><tr><th>运行通路</th><th>当前状态</th><th>响应时间</th><th>最近 ${Math.min(result.history.length,32)} 次检查</th>${models.map(m=>`<th class="model-head" title="${escape(m)}">${escape(m)}</th>`).join('')}</tr></thead><tbody>`;
    for (const {name,path,status,label} of paths) {
      const strip=samples.map(s=>{
        const current=s.generated_at_utc===data.generated_at_utc && (s.run_id==null || s.run_id===data.run_id);
        const checked=current?{status,label}:pathStatus(historyPath(s,provider,name));
        return `<span class="history-cell ${checked.status}" title="${time(s.generated_at_utc)} · ${escape(checked.label)}"></span>`;
      }).join('');
      const details=Object.entries(checkLabels)
        .filter(([key])=>path.checks?.[key])
        .map(([key,name])=>name+' · '+checkStatus(path.checks[key])).join('\n');
      html+=`<tr><td class="path-name">${escape(pathName(provider,name))}</td><td><span class="pill ${status}" title="${escape(details)}">${escape(label)}</span></td><td class="latency">${path.latency_ms === null?'–':Math.round(path.latency_ms)+' ms'}</td><td><div class="history-strip">${strip}</div></td>${models.map(m=>`<td>${modelCell(path.models?.[m])}</td>`).join('')}</tr>`;
    }
    html+='</tbody></table></div></details>';
  }
  $('health').innerHTML=html;
}
function options(values,selected) {return values.map(v=>`<option value="${escape(v)}"${v===selected?' selected':''}>${escape(v)}</option>`).join('');}
const modelTiers = ['max','pro','flash','lite'];

// Match config/models.py's _provider_list_sort_key for the full provider catalog.
function compareModels(a, b) {
  const orderA = a.order ?? Infinity;
  const orderB = b.order ?? Infinity;
  if (orderA !== orderB) return orderA - orderB;
  return b.generation - a.generation
    || modelTiers.indexOf(a.tier) - modelTiers.indexOf(b.tier)
    || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0);
}

// Auxiliary task model overrides. Provider eligibility mirrors runtime validation.
// nsfw 是独立组装的响应组，允许从 MagmaRouter / OpenRouter / Grok 三个普通厂商中任选其一作为组内首选。
const taskSpecs = [
  ['pre_routing','前置路由模型',['gpt']],['review','后置审查模型',['gpt']],['image_description','图片描述模型',['gemini']],
  ['intent_analysis','意图分析模型',['deepseek']],['auxiliary','通用辅助模型',['deepseek']],
  ['nsfw','NSFW 响应组首选模型',NSFW_RESPONSE_PROVIDERS],
  ['nsfw_rewrite','NSFW 改写模型',['magmarouter']],['perception','感知层模型',['gemini']],['scoring','消息评分模型',['deepseek']],
  ['summary','长期记忆总结模型',['deepseek']],['summary_merge','长期记忆整理模型',['deepseek']],
  ['context_compression','上下文压缩模型',['deepseek']],['relationship','关系反思模型',['claude']],
];
const taskProvider = Object.fromEntries(taskSpecs.map(([key,,provider])=>[key,provider]));
const taskChoices = task => task==='nsfw'
  ? nsfwResponseGroup()
  : state.config.models.filter(m=>taskProvider[task].includes(m.provider)).sort(compareModels);
const taskOption = (m,selected,showProvider=false) => `<option value="${escape(m.id)}"${m.id===selected?' selected':''}>${escape(m.id)} · ${escape(m.tier)} · ${escape(m.generation)}${showProvider?` · ${escape(providerLabel(m.provider))}`:''}</option>`;
function derivedTaskModel(task) {
  const config=state.config,providers=taskProvider[task],byId=id=>config.models.find(m=>m.id===id);
  const tierOrder={max:0,pro:1,flash:2,lite:3};
  const pool=config.models.filter(m=>providers.includes(m.provider)).sort(compareModels);
  const chain=pool.filter(m=>m.in_chain);
  if(task==='nsfw')return nsfwResponseGroup(config)[0]?.id||'';
  if(task==='nsfw_rewrite'){
    const magma=config.models.filter(m=>m.provider==='magmarouter').sort(compareModels);
    return magma[0]?.id||'';
  }
  if(task==='pre_routing'||task==='review')return (chain[0]||pool[0])?.id||'';
  if(task==='image_description'){const vision=pool.filter(m=>m.vision);return (vision.find(m=>m.in_chain)||vision[0]||chain[0]||pool[0])?.id||'';}
  if(task==='perception'){
    for(const tier of ['low','minimal']){const hit=(config.dialog_tiers[tier]||[]).map(byId).find(m=>providers.includes(m?.provider));if(hit)return hit.id;}
    const low=(config.low_tier_pool||[]).map(byId).find(m=>providers.includes(m?.provider));if(low)return low.id;
    return [...pool].sort((a,b)=>(tierOrder[a.tier]-tierOrder[b.tier])||compareModels(a,b))[0]?.id||'';
  }
  if(task==='summary'){
    const pro=pool.filter(m=>m.tier==='pro');return (pro[0]||chain[0]||pool[0])?.id||'';
  }
  if(task==='summary_merge'){
    const flash=pool.filter(m=>m.tier==='flash');return (flash[0]||chain[0]||pool[0])?.id||'';
  }
  if(task==='relationship'){
    const flash=pool.filter(m=>m.tier==='flash');return (flash[0]||chain[0]||pool[0])?.id||'';
  }
  return (chain[0]||pool[0])?.id||'';
}
function bindChains(root,rerender) {
  root.querySelectorAll('[data-move]').forEach(b=>b.onclick=()=>{const a=chainFor(b.dataset.chain),i=Number(b.dataset.index);if(b.dataset.move==='remove')a.splice(i,1);else{const j=i+Number(b.dataset.move);[a[i],a[j]]=[a[j],a[i]];}rerender();updateDirty();});
  root.querySelectorAll('[data-add-chain]').forEach(b=>{
    const select=[...root.querySelectorAll('[data-chain-select]')].find(s=>s.dataset.chainSelect===b.dataset.addChain);
    if(!select)return;
    select.oninput=select.onchange=()=>{b.disabled=!editable()||!select.value;};
    b.onclick=()=>{
      if(!editable()||!select.value)return;
      const chain=chainFor(b.dataset.addChain);
      if(chain.includes(select.value)||!state.config.models.some(m=>m.id===select.value))return;
      chain.push(select.value);rerender();updateDirty();
    };
  });
}
function renderModels() {
  if (!state.config) return;
  const disabled=editable()?'':' disabled';const config=state.config;
  const query=state.search.toLowerCase();
  const rows=config.models.map((m,i)=>[m,i])
    .filter(([m])=>`${m.id} ${m.note}`.toLowerCase().includes(query))
    .sort(([a],[b])=>compareModels(a,b));
  const groups=new Map();
  for (const row of rows) {
    const key=row[0].provider;
    if (!groups.has(key)) groups.set(key,[]);
    groups.get(key).push(row);
  }
  const rowHtml=([m,i])=>`<tr data-model="${i}"><td><input class="model-id" aria-label="模型 ID ${i+1}" data-field="id" value="${escape(m.id)}"${disabled}></td><td><select data-field="provider" aria-label="模型厂商 ${i+1}"${disabled}>${options(config.providers.map(p=>p.key),m.provider)}</select></td><td><select data-field="tier" aria-label="模型档位 ${i+1}"${disabled}>${options(modelTiers,m.tier)}</select></td><td><input type="number" step="0.1" min="0" data-field="generation" aria-label="模型代际 ${i+1}" value="${m.generation}"${disabled}></td><td><input type="number" min="0" data-field="order" aria-label="模型顺序 ${i+1}" value="${m.order ?? ''}" placeholder="自动"${disabled}></td><td><input type="checkbox" data-field="in_chain" aria-label="进入主链 ${i+1}"${m.in_chain?' checked':''}${disabled}></td><td><input type="checkbox" data-field="vision" aria-label="支持视觉 ${i+1}"${m.vision?' checked':''}${disabled}></td><td><input class="model-note" data-field="note" aria-label="模型备注 ${i+1}" value="${escape(m.note)}"${disabled}></td><td><button class="button secondary danger" data-delete-model="${i}"${disabled}>移除</button></td></tr>`;
  const sections=config.providers.map(p=>{
    const list=groups.get(p.key)||[];
    if (query && !list.length) return '';
    return `<div class="provider-card"><div class="model-group-head"><h3 class="model-group-title">${escape(p.label)}<span class="count">${list.length}</span></h3><button class="button secondary" data-add-model-provider="${escape(p.key)}"${disabled}>＋ 新增模型</button></div><div class="table-scroll"><table class="model-table"><thead><tr><th>原生模型 ID</th><th>厂商</th><th>档位</th><th>代际</th><th>顺序</th><th>主链</th><th>视觉</th><th>备注</th><th></th></tr></thead><tbody>${list.length?list.map(rowHtml).join(''):`<tr><td colspan="9" class="empty">该厂商没有登记模型</td></tr>`}</tbody></table></div></div>`;
  }).filter(Boolean).join('');
  $('models').innerHTML=`<div class="hint">这份注册表直接供完整运行时与探活脚本读取。代际越高越优先；同代际按 Max → Pro → Flash → Lite。显式顺序优先于代际。<br>新增模型需使用现有客户端支持的厂商协议；模型名是否实际可用以探活与服务商为准。</div><div class="toolbar"><input id="model-search" type="search" placeholder="搜索模型名称或备注" value="${escape(state.search)}" aria-label="搜索模型"></div>${sections||'<div class="hint">没有匹配的模型。</div>'}`;
  $('model-search').oninput=e=>{state.search=e.target.value;const position=e.target.selectionStart;renderModels();$('model-search').focus();$('model-search').setSelectionRange(position,position);};
  $('models').querySelectorAll('[data-add-model-provider]').forEach(button=>button.onclick=()=>{
    const provider=button.dataset.addModelProvider;
    config.models.push({id:`new-model-${config.models.length+1}`,provider,tier:'flash',generation:0,note:'',in_chain:true,vision:false,order:null});
    state.search='';renderModels();updateDirty();
  });
  $('models').querySelectorAll('[data-field]').forEach(input=>input.oninput=input.onchange=()=>{
    const m=config.models[Number(input.closest('[data-model]').dataset.model)];const key=input.dataset.field;const previous=m[key];
    m[key]=input.type==='checkbox'?input.checked:input.type==='number'?(input.value===''&&key==='order'?null:Number(input.value)):input.value;
    if (key==='id') {
      for (const chain of [...Object.values(config.dialog_tiers),config.low_tier_pool]) chain.forEach((id,i)=>{if(id===previous)chain[i]=m.id;});
      for (const mapping of Object.values(config.provider_model_routes||{})) {
        if (Object.prototype.hasOwnProperty.call(mapping,previous)) {
          const rebuilt={};
          for (const [source,target] of Object.entries(mapping)) rebuilt[source===previous?m.id:source]=target;
          for (const source of Object.keys(mapping)) delete mapping[source];
          Object.assign(mapping,rebuilt);
        }
      }
      renderModelRoutes();
    }
    renderRouting();renderSettings();updateDirty();
  });
  $('models').querySelectorAll('[data-delete-model]').forEach(button=>button.onclick=()=>{const i=Number(button.dataset.deleteModel);const id=config.models[i].id;
    if ([...Object.values(config.dialog_tiers),config.low_tier_pool].some(c=>c.includes(id))) {message('该模型仍被路由引用，请先在路由配置中移除引用。','error');return;}
    config.models.splice(i,1);
    for (const mapping of Object.values(config.provider_model_routes||{})) delete mapping[id];
    renderModels();renderModelRoutes();renderRouting();renderSettings();updateDirty();});
}
const modelRouteLabels = {openrouter:'OpenRouter',mumu:'MUMU'};
const modelRouteNotes = {
  openrouter:'进入 OpenRouter 通路时，把注册表模型 ID 改写为 OpenRouter 同款 slug。',
  mumu:'进入 MUMU 通路时，把注册表模型 ID 改写为 MUMU 供应商模型名（如 deepseek-flash → deepseek-v4.1-flash、gemini-4-carbon → gemini-4-carbon-agy）。',
};
function renderModelRoutes() {
  if (!state.config) return;
  const disabled=editable()?'':' disabled';
  const routes=state.config.provider_model_routes || (state.config.provider_model_routes={});
  const ids=state.config.models.map(m=>m.id);
  const sections=Object.entries(routes).map(([provider,mapping])=>{
    const entries=Object.entries(mapping||{});
    const title=modelRouteLabels[provider]||provider;
    const rows=entries.map(([source,target],i)=>`<tr data-model-route="${escape(provider)}" data-route-row="${i}"><td><select data-route-field="source" data-route-provider="${escape(provider)}" data-route-index="${i}" aria-label="模型名路由 ${escape(provider)} 模型 ${i+1}"${disabled}>${options([...new Set([source,...ids])],source)}</select></td><td><input class="route-target" data-route-field="target" data-route-provider="${escape(provider)}" data-route-index="${i}" aria-label="模型名路由 ${escape(provider)} 目标 ${i+1}" value="${escape(target)}"${disabled}></td><td><button class="button secondary danger" data-delete-route="${escape(provider)}" data-route-index="${i}"${disabled}>移除</button></td></tr>`).join('');
    return `<div class="provider-card" data-model-route-card="${escape(provider)}"><div class="model-group-head"><h3 class="model-group-title">${escape(title)}<span class="count">${entries.length}</span></h3><button class="button secondary" data-add-route="${escape(provider)}"${disabled}>＋ 新增映射</button></div><p class="hint">${escape(modelRouteNotes[provider]||'进入该供应商通路时改写模型名。')}</p><div class="table-scroll"><table class="model-table"><thead><tr><th>注册表模型 ID</th><th>供应商侧模型名</th><th></th></tr></thead><tbody>${rows||'<tr><td colspan="3" class="empty">该供应商暂无模型名映射</td></tr>'}</tbody></table></div></div>`;
  }).join('');
  $('model_routes').innerHTML=`<div class="hint">供应商模型名路由表只决定请求进入对应供应商前如何改写模型名；注册表模型 ID 仍是正常对外调用名。该表与「路由配置」中的通路顺序/开关相互独立，保存后所有实例共享。</div>${sections||'<div class="hint">当前没有配置供应商模型名路由。</div>'}`;
  $('model_routes').querySelectorAll('[data-add-route]').forEach(button=>button.onclick=()=>{
    const provider=button.dataset.addRoute;
    const mapping=routes[provider]||(routes[provider]={});
    const candidate=ids.find(id=>!Object.prototype.hasOwnProperty.call(mapping,id));
    if(!candidate){message('没有可新增映射的未配置模型。','error');return;}
    mapping[candidate]=candidate;
    renderModelRoutes();updateDirty();
  });
  $('model_routes').querySelectorAll('[data-delete-route]').forEach(button=>button.onclick=()=>{
    const provider=button.dataset.deleteRoute;
    const entries=Object.entries(routes[provider]||{});
    entries.splice(Number(button.dataset.routeIndex),1);
    routes[provider]=Object.fromEntries(entries);
    renderModelRoutes();updateDirty();
  });
  $('model_routes').querySelectorAll('[data-route-field]').forEach(el=>{
    const handler=()=>{
      const provider=el.dataset.routeProvider;
      const entries=Object.entries(routes[provider]||{});
      const index=Number(el.dataset.routeIndex);
      if(!entries[index])return;
      const [source,target]=entries[index];
      entries[index]=el.dataset.routeField==='source'?[el.value,target]:[source,el.value];
      routes[provider]=Object.fromEntries(entries);
      if(el.dataset.routeField==='source')renderModelRoutes();
      updateDirty();
    };
    if(el.tagName==='SELECT')el.onchange=handler;else el.oninput=el.onchange=handler;
  });
}
const chainFor = name => name.startsWith('tier:') ? state.config.dialog_tiers[name.slice(5)] : state.config[name];
function chainCard(name,title,description) {
  const disabled=editable()?'':' disabled';const chain=chainFor(name);
  const candidates=state.config.models.filter(m=>!chain.includes(m.id));
  return `<article class="panel route-card"><h2>${title}</h2><p class="route-description">${description}</p><div class="chain">${chain.length?chain.map((id,i)=>`<div class="chain-item"><span class="chain-index">${String(i+1).padStart(2,'0')}</span><code>${escape(id)}</code><button aria-label="上移 ${escape(id)}" data-chain="${name}" data-index="${i}" data-move="-1"${i===0||!editable()?' disabled':''}>↑</button><button aria-label="下移 ${escape(id)}" data-chain="${name}" data-index="${i}" data-move="1"${i===chain.length-1||!editable()?' disabled':''}>↓</button><button aria-label="移除 ${escape(id)}" data-chain="${name}" data-index="${i}" data-move="remove"${disabled}>×</button></div>`).join(''):`<div class="chain-empty">此档没有静态链首，由随机池和后续容灾接管。</div>`}</div><div class="chain-add"><label class="chain-add-label" for="chain-add-${name.replace(':','-')}">添加模型</label><select id="chain-add-${name.replace(':','-')}" aria-label="添加到 ${title}" data-chain-select="${name}"${disabled}><option value="" selected>请选择…</option>${candidates.map(m=>`<option value="${escape(m.id)}">${escape(m.id)}</option>`).join('')}</select><button class="button secondary" data-add-chain="${name}" disabled>添加</button></div></article>`;
}
function modelChip(id) {
  const model=state.config.models.find(m=>m.id===id);
  return `<span class="overview-model"><code>${escape(id)}</code><span class="provider-tag">${escape(providerLabel(model?.provider||''))}</span></span>`;
}
function renderRoutingOverview() {
  const nsfwIds=nsfwResponseOrder();
  const deepseek=deepseekTailOrder();
  return `<div class="panel routing-overview" data-routing-overview><h2>调用顺序总览 · 模型优先</h2><p class="route-description">对链上的每一个模型：先按下方「厂商代理 / 官方通路」中该厂商当前启用的顺序轮转全部通路，全部失败后才切换到下一个模型。感知层、内心阶段主回复与打字链都遵循这一顺序；单个模型的所有通路失败后才会换下一个模型。</p><div class="overview-grid"><section class="overview-block" data-nsfw-response-group><h3>① NSFW 响应组（仅 NSFW 回合，独立组装）</h3><p class="route-description">与主对话链逻辑相互独立，固定依次抽取 MagmaRouter → OpenRouter → Grok 三个普通厂商的模型；三者在组内完全平等，Grok 没有任何特殊实现。组内逐模型轮转全部通路，整组失败后才回落同档位主对话链（跳过已在组内试过的模型）。<code>task_models.nsfw</code> 指定的首选模型若在组内会置顶。</p><div class="chain">${nsfwIds.length?nsfwIds.map((id,i)=>`<div class="chain-item"><span class="chain-index">${String(i+1).padStart(2,'0')}</span><code>${escape(id)}</code><span class="provider-tag">${escape(providerLabel(state.config.models.find(m=>m.id===id)?.provider||''))}</span></div>`).join(''):'<div class="chain-empty">当前未注册 MagmaRouter / OpenRouter / Grok 模型。</div>'}</div></section><section class="overview-block"><h3>② 主对话降级链（SFW 回合直接从此开始）</h3><p class="route-description">从当前档位起，依次取本档及后续档位的静态链模型 → 厂商容灾组（按厂商容灾顺序交错各厂模型，第一轮不含 Lite，已是档位链首的模型剔除）→ DeepSeek 链尾（最后手段，不写死模型名，动态取当前注册表排序首位）。NSFW 回合在 ① 整组失败后接入同一主链。</p><div class="overview-chain"><span class="overview-step">当前档位 → 后续档位静态链</span><span>→</span><span class="overview-step">厂商容灾组</span><span>→</span><span class="overview-step">DeepSeek 链尾：${deepseek.length?deepseek.map(m=>`<code>${escape(m.id)}</code>`).join(' → '):'（未注册）'} <small>按 Pro → Flash 动态取 [0]</small></span></div><p class="route-description">打字链使用同一模型顺序，不特别剔除模型；NSFW 只影响打字提示词与「（不回）」拒收后的重试。NSFW 改写辅助链为 MagmaRouter → OpenRouter，与 Grok 无关。</p></section></div></div>`;
}
function renderRouting() {
  if (!state.config) return;
  const disabled=editable()?'':' disabled';
  $('routing').innerHTML='<div class="hint">对话从当前分档开始，依次尝试本档及后续档位的静态链模型、厂商容灾组与 DeepSeek 链尾；NSFW 回合先走独立的 NSFW 响应组（MagmaRouter → OpenRouter → Grok 三个普通厂商模型），整组失败后再接同档位主对话链。轮转始终「模型优先」：每个模型先轮转完该厂商全部启用通路，再换下一个模型。风险标记会把档位保底抬到 High。保存后，所有实例共享同一套规则。</div>'+renderRoutingOverview()+'<div class="route-grid">'+
    [['tier:max','Max · 最高档','最重的剧情与多重约束'],['tier:high','High · 高档','潜台词、心理博弈与高危人设'],['tier:medium','Medium · 标准档','常规剧情与关系推进'],['tier:low','Low · 低档','日常轻互动'],['tier:minimal','Minimal · 最低档','微反馈与过场']].map(a=>chainCard(...a)).join('')+'</div>'+
    `<div class="section-heading"><div><h2>厂商容灾顺序</h2><p>仅决定容灾组内各厂模型的交错次序与是否参与容灾；不影响 NSFW 响应组的固定顺序（MagmaRouter → OpenRouter → Grok），也不影响各厂商内部通路顺序。第一轮不含 Lite，Lite 从第二轮开始。</p></div></div><div class="panel"><div class="provider-order">${state.config.providers.map((p,i)=>`<div class="chain-item" draggable="${editable()?'true':'false'}" data-drag-kind="provider" data-drag-index="${i}"><span class="chain-index">${i+1}</span><code>${escape(p.label)}</code><label title="参与容灾"><input type="checkbox" data-provider-enabled="${i}" aria-label="${escape(p.label)} 参与容灾"${p.in_fallback_chain?' checked':''}${disabled}></label><button data-provider-move="${i}" data-direction="-1" aria-label="上移 ${escape(p.label)}"${i===0||!editable()?' disabled':''}>↑</button><button data-provider-move="${i}" data-direction="1" aria-label="下移 ${escape(p.label)}"${i===state.config.providers.length-1||!editable()?' disabled':''}>↓</button></div>`).join('')}</div></div>`;
  const routeCards=state.config.providers.map(provider=>{
    const policy=state.config.path_policies[provider.key];
    const routeOrder=orderedRouteIds(provider.key);
    const routes=routeOrder.map((id,index)=>{
      const label=routeLabel(provider.key,id);
      const isDisabled=policy.disabled.includes(id);
      return `<div class="chain-item${isDisabled?' route-disabled':''}" draggable="${editable()?'true':'false'}" data-drag-kind="route" data-drag-provider="${provider.key}" data-drag-index="${index}"><span class="chain-index">${String(index+1).padStart(2,'0')}</span><code>${escape(label)}</code><label class="route-enable" title="勾选表示启用"><input type="checkbox" data-route-enabled="${id}" data-provider="${provider.key}" aria-label="启用 ${escape(provider.label)} ${escape(label)}"${isDisabled?'':' checked'}${disabled}>启用</label><button data-route-move data-provider="${provider.key}" data-index="${index}" data-direction="-1" aria-label="上移 ${escape(label)}"${index===0||!editable()?' disabled':''}>↑</button><button data-route-move data-provider="${provider.key}" data-index="${index}" data-direction="1" aria-label="下移 ${escape(label)}"${index===routeOrder.length-1||!editable()?' disabled':''}>↓</button></div>`;
    }).join('');
    return `<article class="panel path-policy"><h3>${escape(provider.label)}</h3><div class="path-list">${routes}</div></article>`;
  }).join('');
  $('routing').innerHTML+=`<div class="section-heading"><div><h2>厂商代理 / 官方通路</h2><p>每个模型内按此顺序轮转全部启用通路，全部失败后才换下一个模型。勾选表示启用，取消勾选表示禁用；可单独调整尝试顺序。未配置密钥或探活判红的通路会自动跳过。</p></div></div><div class="path-policy-grid">${routeCards}</div>`;
  bindChains($('routing'),renderRouting);
  $('routing').querySelectorAll('[data-provider-enabled]').forEach(b=>b.onchange=()=>{state.config.providers[Number(b.dataset.providerEnabled)].in_fallback_chain=b.checked;updateDirty();});
  $('routing').querySelectorAll('[data-provider-move]').forEach(b=>b.onclick=()=>{const a=state.config.providers,i=Number(b.dataset.providerMove),j=i+Number(b.dataset.direction);[a[i],a[j]]=[a[j],a[i]];renderRouting();updateDirty();});
  $('routing').querySelectorAll('[data-route-move]').forEach(b=>b.onclick=()=>{const policy=state.config.path_policies[b.dataset.provider],i=Number(b.dataset.index),j=i+Number(b.dataset.direction);policy.order=orderedRouteIds(b.dataset.provider);[policy.order[i],policy.order[j]]=[policy.order[j],policy.order[i]];renderRouting();updateDirty();});
  $('routing').querySelectorAll('[data-drag-kind]').forEach(item=>{
    item.ondragstart=e=>{e.dataTransfer.effectAllowed='move';e.dataTransfer.setData('text/plain',JSON.stringify({kind:item.dataset.dragKind,provider:item.dataset.dragProvider||'',index:Number(item.dataset.dragIndex)}));};
    item.ondragover=e=>{e.preventDefault();e.dataTransfer.dropEffect='move';item.classList.add('drag-over');};
    item.ondragleave=()=>item.classList.remove('drag-over');
    item.ondrop=e=>{
      e.preventDefault();item.classList.remove('drag-over');
      let payload;try{payload=JSON.parse(e.dataTransfer.getData('text/plain'));}catch{return;}
      const target=Number(item.dataset.dragIndex);
      if(payload.kind==='provider'){
        const list=state.config.providers;const [moved]=list.splice(payload.index,1);list.splice(target,0,moved);
      }else if(payload.kind==='route'&&payload.provider===item.dataset.dragProvider){
        const policy=state.config.path_policies[payload.provider];const order=orderedRouteIds(payload.provider);
        const [moved]=order.splice(payload.index,1);order.splice(target,0,moved);policy.order=order;
      }else{return;}
      renderRouting();updateDirty();
    };
  });
  $('routing').querySelectorAll('[data-route-enabled]').forEach(b=>b.onchange=()=>{const policy=state.config.path_policies[b.dataset.provider],items=new Set(policy.disabled),id=b.dataset.routeEnabled;if(b.checked)items.delete(id);else items.add(id);policy.disabled=[...items];renderRouting();updateDirty();});
}
function renderSettings() {
  if (!state.config) return;
  const disabled=editable()?'':' disabled',e=state.config.embedding;
  const properties=state.schema.properties.environment.properties,overrides=state.config.task_models||{};
  const primary=taskSpecs.filter(([key])=>key==='pre_routing'||key==='review').map(([key,label])=>{
    const derived=derivedTaskModel(key),current=overrides[key];
    return `<label class="field">${label}<select data-task-primary="${key}" aria-label="${label}"${disabled}><option value="">默认（自动派生）· ${escape(derived)}</option>${taskChoices(key).map(m=>taskOption(m,current)).join('')}</select><small>当前生效：${escape(current||derived)}${current?'（显式覆盖）':'（自动派生）'}</small></label>`;
  }).join('');
  const taskRows=taskSpecs.map(([key,label])=>{
    const derived=derivedTaskModel(key),current=overrides[key],multi=taskProvider[key].length>1;
    return `<tr data-task-row="${key}"><td>${label}<small>${key}</small></td><td>${current?`<code>${escape(current)}</code>`:`默认（自动派生）<small>${escape(derived)}</small>`}</td><td><select data-task-select="${key}" aria-label="${label}"${disabled}><option value="">默认（自动派生）· ${escape(derived)}</option>${taskChoices(key).map(m=>taskOption(m,current,multi)).join('')}</select></td></tr>`;
  }).join('');
  const modelOf=id=>state.config.models.find(m=>m.id===id);
  const nsfwModels=nsfwResponseOrder().map(modelOf).filter(Boolean);
  const rewritePrimary=overrides.nsfw_rewrite||derivedTaskModel('nsfw_rewrite');
  const openrouterPrimary=state.config.models.filter(m=>m.provider==='openrouter').sort(compareModels)[0]?.id||'';
  const nsfwPanel=`<div class="panel" data-nsfw-group><div class="panel-header"><div><h2>NSFW 响应组（独立于主对话链）</h2><p>NSFW 回合先按此组逐模型尝试，每个模型轮转完自己的全部启用通路后才换下一个模型。MagmaRouter、OpenRouter、Grok 都是普通模型，Grok 没有任何特殊待遇；整组失败后回落同档位主对话链（跳过已在本组试过的模型）。<code>task_models.nsfw</code> 指定的首选模型若在组内会置顶。</p></div></div><div class="chain">${nsfwModels.length?nsfwModels.map((m,i)=>`<div class="chain-item"><span class="chain-index">${String(i+1).padStart(2,'0')}</span><code>${escape(m.id)}</code><span class="provider-tag">${escape(providerLabel(m.provider))}</span></div>`).join(''):'<div class="chain-empty">当前没有 MagmaRouter / OpenRouter / Grok 模型。</div>'}</div><p class="route-description">NSFW 改写辅助链：<code>${escape(rewritePrimary)}</code>（MagmaRouter）→ <code>${escape(openrouterPrimary)}</code>（OpenRouter），与 Grok 无关；仅用于 NSFW 内容改写。</p></div>`;
  $('settings').innerHTML=`<div class="panel"><div class="panel-header"><div><h2>前置路由与后置审查</h2><p>两项任务只接受 GPT 模型；留空表示默认（自动派生），保存时移除对应键。</p></div></div><div class="field-grid">${primary}</div></div>${nsfwPanel}<div class="panel"><div class="panel-header"><div><h2>辅助模型版本</h2><p>覆盖各辅助任务的首选模型；未覆盖时按运行时规则自动派生（长期记忆总结模型派生自 DeepSeek[0]，关系反思模型派生自 Claude Flash）。NSFW 响应组首选模型可从 MagmaRouter / OpenRouter / Grok 三厂商中任选，其余任务只接受对应厂商。</p></div></div><div class="table-scroll"><table class="task-table"><thead><tr><th>任务</th><th>当前版本</th><th>覆盖模型</th></tr></thead><tbody>${taskRows}</tbody></table></div></div><div class="panel"><div class="panel-header"><div><h2>向量与嵌入</h2><p>读取现有记忆库与缓存；修改配置不会自动重建数据库。</p></div></div><div class="field-grid"><label class="field">嵌入模型<input id="embedding-model" value="${escape(e.model)}"${disabled}></label><label class="field">向量维度<input id="embedding-dimensions" type="number" min="64" max="8192" value="${e.dimensions}"${disabled}><small>已有索引依赖此维度，切换需另行迁移。</small></label><label class="field">单次最大输入字符<input id="embedding-max" type="number" min="128" value="${e.max_input_chars}"${disabled}></label></div><div class="hint">更换嵌入模型或维度会影响历史向量兼容性。请先规划现有缓存与索引的迁移，再保存这两项。</div></div><div class="panel"><h2>公共请求参数</h2><p>留空表示沿用运行环境或框架默认值。这里保存的是公开设置，请勿填入 API key、带令牌的 URL 或个人信息。</p><div class="env-grid">${Object.entries(properties).map(([name,spec])=>`<label class="field">${escape(name)}${spec.enum?`<select data-env="${name}"${disabled}><option value="">框架 / 环境默认</option>${options(spec.enum,state.config.environment[name])}</select>`:`<input data-env="${name}" type="${name.includes('URL')?'url':'text'}" value="${escape(state.config.environment[name] || '')}" placeholder="框架 / 环境默认"${disabled}>`}</label>`).join('')}</div></div>`;
  $('embedding-model').oninput=$('embedding-model').onchange=x=>{e.model=x.target.value;updateDirty();};
  $('embedding-dimensions').oninput=$('embedding-dimensions').onchange=x=>{e.dimensions=Number(x.target.value);updateDirty();};
  $('embedding-max').oninput=$('embedding-max').onchange=x=>{e.max_input_chars=Number(x.target.value);updateDirty();};
  $('settings').querySelectorAll('[data-env]').forEach(x=>x.oninput=x.onchange=()=>{if(x.value.trim())state.config.environment[x.dataset.env]=x.value.trim();else delete state.config.environment[x.dataset.env];updateDirty();});
  $('settings').querySelectorAll('[data-task-primary],[data-task-select]').forEach(select=>select.onchange=()=>{
    const task=select.dataset.taskPrimary||select.dataset.taskSelect;
    const overrides=state.config.task_models||(state.config.task_models={});
    if(select.value)overrides[task]=select.value;else delete overrides[task];
    renderSettings();renderRouting();updateDirty();
  });
  bindChains($('settings'),renderSettings);
}
async function loadConfig({restore=false}={}) {
  const data=await api('/api/config');state.config=data.config;state.original=structuredClone(data.config);state.sha=data.sha;state.configHash=data.config_hash;state.schema=data.schema;
  if (restore) {try {const draft=JSON.parse(sessionStorage.getItem('rp-core-public-draft'));if(draft?.sha===state.sha){state.config=draft.config;message('已恢复本次会话中尚未保存的公共配置草稿。');}}catch{}}
  $('repository').textContent=`${data.repository} / ${data.branch} · ${data.sha.slice(0,7)}`;
  $('source-link').href=`https://github.com/${data.repository}`;
  renderModels();renderModelRoutes();renderRouting();renderSettings();renderHealth();updateDirty();
}
async function loadHealth() {if(!$('instance').value)return;state.health=await api('/api/health?instance='+encodeURIComponent($('instance').value));renderHealth();}
async function authAction(action) {
  const {csrfToken}=await api('/api/auth/csrf');
  const form=document.createElement('form');form.method='POST';form.action='/api/auth/'+action;
  for(const [name,value] of Object.entries({csrfToken,callbackUrl:location.origin})) {const input=document.createElement('input');input.type='hidden';input.name=name;input.value=value;form.append(input);}
  document.body.append(form);form.submit();
}
$('login').onclick=()=>authAction('signin/github').catch(e=>message(e.message,'error'));
$('logout').onclick=()=>authAction('signout').catch(e=>message(e.message,'error'));
$('instance').onchange=()=>loadHealth().catch(e=>message(e.message,'error'));
document.querySelectorAll('[data-tab]').forEach(b=>b.onclick=()=>tab(b.dataset.tab));
$('reload').onclick=async()=>{if(dirty()&&!confirm('重新载入将放弃当前页面中未保存的修改，是否继续？'))return;try{await loadConfig();message('已读取公开仓最新配置。','success');}catch(e){message(e.message,'error');}};
$('review').onclick=()=>{const changes={};for(const key of Object.keys(state.config))if(JSON.stringify(state.config[key])!==JSON.stringify(state.original[key]))changes[key]={before:state.original[key],after:state.config[key]};$('review-content').textContent=JSON.stringify(changes,null,2);$('review-dialog').showModal();};
$('close-review').onclick=()=>$('review-dialog').close();
$('save').onclick=async()=>{if(!editable()||!dirty())return;const snapshot=structuredClone(state.config);state.busy=true;renderModels();renderModelRoutes();renderRouting();renderSettings();updateDirty();try {
  const result=await api('/api/config',{method:'PUT',body:JSON.stringify({sha:state.sha,config:snapshot})});
  state.sha=result.sha;state.configHash=result.config_hash;state.original=snapshot;sessionStorage.removeItem('rp-core-public-draft');
  message(`已保存配置，提交 ${result.commit.slice(0,7)}。后续任务读取新版本；新探活将自动运行。`,'success',result.url);
  $('repository').textContent=`${state.session.repository} / ${state.session.branch} · ${result.sha.slice(0,7)}`;
} catch(e) {message(e.message,'error');} finally {state.busy=false;renderModels();renderModelRoutes();renderRouting();renderSettings();renderHealth();updateDirty();}};
$('probe').onclick=async()=>{const b=$('probe');b.disabled=true;try {
  const result=await api('/api/probe',{method:'POST',body:JSON.stringify({instance_id:$('instance').value})});
  message('已提交 RP-Core 探活任务。完整通路检查可能需要数分钟，结果会自动刷新。','success',result.url);
  const before=state.health?.latest?.generated_at_utc;let checks=0;clearInterval(poll);
  poll=setInterval(async()=>{try{await loadHealth();if(state.health?.latest?.generated_at_utc!==before){clearInterval(poll);b.disabled=!editable();message('新的 RP-Core 探活结果已载入。','success');}else if(++checks>=100){clearInterval(poll);b.disabled=!editable();message('探活仍未更新，请在 GitHub 查看排队或失败原因。','',result.url);}}catch{}},15000);
}catch(e){message(e.message,'error');b.disabled=!editable();}};

async function init() {
  try {
    const [session,registry]=await Promise.all([api('/api/session'),api('/api/instances')]);state.session=session;state.registry=registry.instances;
    $('identity').textContent=session.authenticated?'@'+session.login:'只读访问';
    $('login').hidden=session.authenticated;$('logout').hidden=!session.authenticated;
    $('login').disabled=!session.oauth_ready;$('login').textContent=session.oauth_ready?'GitHub 登录 ↗':'OAuth 配置中';
    $('probe').disabled=!session.authenticated;
    $('instance').innerHTML=registry.instances.map(i=>`<option value="${escape(i.id)}">${escape(i.id)}</option>`).join('');
    await loadConfig({restore:true});await loadHealth();tab(location.hash.slice(1));
    if(new URLSearchParams(location.search).has('error'))message('GitHub 登录未完成，或此账号不在管理员名单中。','error');
  }catch(e){message(e.message,'error');$('health').innerHTML='<div class="empty-state"><strong>暂时无法载入控制台</strong>请检查网络与管理站环境配置后刷新。</div>';}
}
await init();
