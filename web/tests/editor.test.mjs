// SPDX-License-Identifier: AGPL-3.0-only
import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {JSDOM} from 'jsdom';
import {validateConfig} from '../lib/validation.mjs';

const html = readFileSync(new URL('../public/index.html',import.meta.url),'utf8');
const source = readFileSync(new URL('../public/app.js',import.meta.url),'utf8');
const config = JSON.parse(readFileSync(new URL('../../src/rp_core/compat_runtime/model-config.json',import.meta.url),'utf8'));
const schema = JSON.parse(readFileSync(new URL('../lib/model-config.schema.json',import.meta.url),'utf8'));

async function page({catalog=config,healthResult={available:false,latest:null,history:[],calls:null}}={}) {
  const dom=new JSDOM(html,{url:'https://console.example/#models',runScripts:'outside-only'});
  dom.window.structuredClone=structuredClone;
  const writes=[],reads=[];
  dom.window.fetch=async(path,options)=>{
    const originalPath=path;
    path=new URL(path,'https://console.example').pathname;
    if(!options.method || options.method==='GET')reads.push(originalPath);
    if(path==='/api/session')return Response.json({authenticated:true,login:'owner',repository:'example/framework',branch:'main',oauth_ready:true});
    if(path==='/api/instances')return Response.json({instances:[{id:'example'}]});
    if(path.startsWith('/api/health'))return Response.json(healthResult);
    if(path==='/api/config'&&options.method==='PUT'){
      writes.push(JSON.parse(options.body));
      return Response.json({saved:true,sha:'b'.repeat(40),config_hash:'d'.repeat(64),commit:'c'.repeat(40),url:'https://github.com/example/framework/commit/test'});
    }
    if(path==='/api/config')return Response.json({config:catalog,sha:'a'.repeat(40),config_hash:'d'.repeat(64),schema,repository:'example/framework',branch:'main'});
    throw new Error('Unexpected request: '+path);
  };
  // Run our own application, with no external scripts or network access.
  await dom.window.eval(`(async()=>{${source}\n})()`);
  return {dom,writes,reads};
}

test('editing a visible note enables save immediately and persists exactly the edited value',async()=>{
  const {dom,writes}=await page();
  try {
    const {document,Event}=dom.window;
    const note=document.querySelector('[aria-label="模型备注 1"]');
    const button=document.querySelector('#save');
    assert.equal(button.disabled,true);
    note.value='Synthetic console save test';
    note.dispatchEvent(new Event('input',{bubbles:true}));
    assert.equal(button.disabled,false);
    assert.match(document.querySelector('#dirty-label').textContent,/未保存/);
    await button.onclick();
    assert.equal(writes.length,1);
    assert.equal(writes[0].config.models[0].note,'Synthetic console save test');
    assert.equal(writes[0].sha,'a'.repeat(40));
    assert.equal(button.disabled,true);
    assert.match(document.querySelector('#notification').textContent,/已保存配置/);
  } finally {dom.window.close();}
});

test('system settings and embedding edits are included without requiring a blur event',async()=>{
  const {dom,writes}=await page();
  try {
    const {document,Event}=dom.window;
    document.querySelector('[data-tab="settings"]').click();
    assert.equal(document.querySelector('#page-title').textContent,'系统设置');
    assert.match(document.querySelector('#page-description').textContent,/嵌入模型/);
    assert.equal(document.querySelector('#settings').hidden,false);
    const embedding=document.querySelector('#embedding-max');
    embedding.value='8500';embedding.dispatchEvent(new Event('input',{bubbles:true}));
    const reasoning=document.querySelector('[data-env="GPT_REASONING_EFFORT"]');
    reasoning.value='high';reasoning.dispatchEvent(new Event('change',{bubbles:true}));
    assert.equal(document.querySelector('#save').disabled,false);
    await document.querySelector('#save').onclick();
    assert.equal(writes[0].config.embedding.max_input_chars,8500);
    assert.equal(writes[0].config.environment.GPT_REASONING_EFFORT,'high');
  } finally {dom.window.close();}
});

test('page refreshes use fresh data URLs while keeping authenticated writes unchanged',async()=>{
  const {dom,reads,writes}=await page();
  try {
    await dom.window.document.querySelector('#reload').onclick();
    const configReads=reads.filter(path=>new URL(path,'https://console.example').pathname==='/api/config');
    assert.equal(configReads.length,2);
    assert.notEqual(configReads[0],configReads[1]);
    assert.ok(configReads.every(path=>new URL(path,'https://console.example').searchParams.has('_rp_read')));
    assert.equal(writes.length,0);
  } finally {dom.window.close();}
});

test('all model route selectors start blank with a left label and disabled add button',async()=>{
  const {dom,writes}=await page();
  try {
    const {document}=dom.window;
    const selectors=[...document.querySelectorAll('[data-chain-select]')];
    assert.equal(selectors.length,6);
    for(const select of selectors){
      assert.equal(select.value,'');
      assert.match(select.options[0].textContent,/请选择/);
      assert.equal(select.previousElementSibling.tagName,'LABEL');
      assert.equal(select.previousElementSibling.textContent,'添加模型');
      assert.equal(select.previousElementSibling.htmlFor,select.id);
      const button=[...document.querySelectorAll('[data-add-chain]')].find(b=>b.dataset.addChain===select.dataset.chainSelect);
      assert.equal(button.disabled,true);
      button.onclick();
    }
    assert.equal(document.querySelector('#save').disabled,true);
    assert.equal(writes.length,0);
  } finally {dom.window.close();}
});

test('selecting is not an addition; explicit add inserts once and resets to blank',async()=>{
  const {dom,writes}=await page();
  try {
    const {document,Event}=dom.window;
    const select=document.querySelector('[data-chain-select="tier:minimal"]');
    const button=document.querySelector('[data-add-chain="tier:minimal"]');
    const selected=[...select.options].find(option=>option.value)?.value;
    assert.ok(selected);
    select.value=selected;
    select.dispatchEvent(new Event('change',{bubbles:true}));
    assert.equal(button.disabled,false);
    assert.equal(document.querySelector('#save').disabled,true);
    button.onclick();
    assert.equal(document.querySelector('[data-chain-select="tier:minimal"]').value,'');
    assert.equal(document.querySelector('[data-add-chain="tier:minimal"]').disabled,true);
    await document.querySelector('#save').onclick();
    assert.deepEqual(writes[0].config.dialog_tiers.minimal,[...config.dialog_tiers.minimal,selected]);
    assert.equal(writes[0].config.dialog_tiers.minimal.filter(id=>id===selected).length,1);
    assert.deepEqual(validateConfig(writes[0].config),[]);
  } finally {dom.window.close();}
});

test('renaming a model preserves route references through intermediate edits and saves a valid catalog',async()=>{
  const catalog=structuredClone(config);
  const index=catalog.models.findIndex(m=>m.provider!=='openrouter'&&!m.decision);
  const oldId=catalog.models[index].id;
  catalog.dialog_tiers.high=[oldId];
  catalog.provider_model_routes.openrouter ||= {};
  catalog.provider_model_routes.openrouter[oldId]='google/'+oldId;
  const {dom,writes}=await page({catalog});
  try {
    const {document,Event}=dom.window;
    const field=document.querySelector(`[aria-label="模型 ID ${index+1}"]`);
    for(const id of ['gemini-workflow-intermediate-fixture','gemini-workflow-renamed-fixture']){
      field.value=id;field.dispatchEvent(new Event('input',{bubbles:true}));
    }
    document.querySelector('[data-tab="model_routes"]').click();
    const routeRows=[...document.querySelectorAll('[data-model-route-card="openrouter"] [data-route-row]')];
    const renamedRow=routeRows.find(row=>row.querySelector('[data-route-field="source"]').value==='gemini-workflow-renamed-fixture');
    assert.ok(renamedRow,'renaming a model must carry its provider model name route entry along');
    const target=renamedRow.querySelector('[data-route-field="target"]');
    target.value='google/gemini-workflow-renamed-fixture';target.dispatchEvent(new Event('input',{bubbles:true}));
    await document.querySelector('#save').onclick();
    const saved=writes[0].config;
    assert.equal(saved.models[index].id,'gemini-workflow-renamed-fixture');
    assert.deepEqual(saved.dialog_tiers.high,['gemini-workflow-renamed-fixture']);
    assert.ok(![...Object.values(saved.dialog_tiers).flat(),...saved.low_tier_pool].includes(oldId));
    assert.equal(saved.provider_model_routes.openrouter['gemini-workflow-renamed-fixture'],'google/gemini-workflow-renamed-fixture');
    assert.ok(!(oldId in saved.provider_model_routes.openrouter));
    assert.deepEqual(validateConfig(saved),[]);
  } finally {dom.window.close();}
});

test('current routes start checked unless saved as disabled, with named sites and an explicit enabled label',async()=>{
  const {dom}=await page();
  try{
    const {document}=dom.window;
    const routes=[...document.querySelectorAll('[data-route-enabled]')];
    assert.ok(routes.length>20);
    // The shared config may legitimately keep a route disabled (saved via the console), so the
    // rendered state must match path_policies[provider].disabled exactly: enabled by default,
    // unchecked only when a saved policy disables that route.
    const expected=route=>!(config.path_policies[route.dataset.provider].disabled||[]).includes(route.dataset.routeEnabled);
    assert.ok(routes.every(route=>route.checked===expected(route)));
    assert.ok(routes.every(route=>expected(route)===!route.closest('.chain-item').classList.contains('route-disabled')));
    assert.ok(routes.every(route=>route.closest('label').textContent==='启用'));
    const policies=document.querySelector('.path-policy-grid').textContent;
    assert.match(policies,/Codeyu/);
    assert.match(policies,/Dragon/);
    assert.doesNotMatch(policies,/To-Tokens|77/);
    assert.doesNotMatch(policies,/Proxy|proxy[123]/);
    assert.equal(document.querySelector('#save').disabled,true);
  }finally{dom.window.close();}
});

test('per-vendor routes save named priorities and preserve existing disabled routes',async()=>{
  const catalog=structuredClone(config);
  const order=['dragon','codeyu','official','openrouter'];
  catalog.path_policies.gemini={order:[...order],disabled:['openrouter']};
  const {dom,writes}=await page({catalog});
  try{
    const {document,Event}=dom.window;
    document.querySelector('[data-route-move][data-provider="gemini"][data-index="0"][data-direction="1"]').click();
    assert.deepEqual(catalog.path_policies.gemini,{order,disabled:['openrouter']});
    assert.equal(document.querySelector('#save').disabled,false);
    const official=document.querySelector('[data-provider="gemini"][data-route-enabled="official"]');
    assert.equal(official.checked,true);
    official.checked=false;official.dispatchEvent(new Event('change',{bubbles:true}));
    await document.querySelector('#save').onclick();
    assert.equal(writes.length,1);
    assert.deepEqual(writes[0].config.path_policies.gemini,{
      order:['codeyu','dragon','official','openrouter','rapidapi','mumu'],
      disabled:['openrouter','official'],
    });
    assert.deepEqual(validateConfig(writes[0].config),[]);
  }finally{dom.window.close();}
});

test('a saved disabled route starts unchecked and checking it enables it again',async()=>{
  const catalog=structuredClone(config);
  catalog.path_policies.gemini.disabled=['codeyu'];
  const {dom,writes}=await page({catalog});
  try{
    const {document,Event}=dom.window;
    const route=document.querySelector('[data-provider="gemini"][data-route-enabled="codeyu"]');
    assert.equal(route.checked,false);
    assert.ok(route.closest('.chain-item').classList.contains('route-disabled'));
    route.checked=true;route.dispatchEvent(new Event('change',{bubbles:true}));
    await document.querySelector('#save').onclick();
    assert.deepEqual(writes[0].config.path_policies.gemini.disabled,[]);
    // Checking the saved-disabled route re-enables every route of that provider; a route that
    // another provider's saved policy keeps disabled (deepseek fireworks_pro in the live config)
    // must stay unchecked rather than being forcibly re-enabled.
    assert.ok([...document.querySelectorAll('[data-provider="gemini"][data-route-enabled]')].every(input=>input.checked));
    assert.deepEqual(writes[0].config.path_policies.deepseek.disabled,config.path_policies.deepseek.disabled);
  }finally{dom.window.close();}
});

test('partial route priorities still show all routes and can move an appended route',async()=>{
  const catalog=structuredClone(config);
  catalog.path_policies.gpt.order=['official'];
  const {dom,writes}=await page({catalog});
  try{
    const {document}=dom.window;
    const routes=[...document.querySelectorAll('[data-provider="gpt"][data-route-enabled]')];
    assert.equal(routes.length,3);
    assert.equal(routes[0].dataset.routeEnabled,'official');
    document.querySelector('[data-route-move][data-provider="gpt"][data-index="2"][data-direction="-1"]').click();
    await document.querySelector('#save').onclick();
    assert.deepEqual(writes[0].config.path_policies.gpt.order,['official','openrouter','dragon']);
    assert.deepEqual(validateConfig(writes[0].config),[]);
  }finally{dom.window.close();}
});

test('health labels and history bridge old numbered names and new site names',async()=>{
  const ok={ok:true,verdict:'ok',severity:'green',latency_ms:10,models:{}};
  const timestamp='2026-11-16T00:00:00Z';
  for(const [oldName,newName,provider] of [
    ['Gemini Proxy','Codeyu','gemini'],
  ]){
    for(const [latestName,historyName] of [[oldName,newName],[newName,oldName]]){
      const latest={instance_id:'example',generated_at_utc:timestamp,run_id:'1',providers:{[provider]:{paths:{[latestName]:ok}}}};
      const history=[{generated_at_utc:timestamp,providers:{[provider]:{paths:{[historyName]:ok}}}}];
      const {dom}=await page({healthResult:{available:true,latest,history,calls:null}});
      try{
        const {document}=dom.window;
        assert.equal(document.querySelector('.path-name').textContent,newName);
        assert.ok(document.querySelector('.history-cell').classList.contains('green'));
        assert.doesNotMatch(document.querySelector('.provider-card').textContent,/Proxy/);
      }finally{dom.window.close();}
    }
  }
});

test('health panel orders the shared call window by configured provider and route rather than counts',async()=>{
  const catalog=structuredClone(config);
  const providerOrder=['gemini','claude'];
  catalog.providers=[
    ...providerOrder.map(key=>catalog.providers.find(provider=>provider.key===key)),
    ...catalog.providers.filter(provider=>!providerOrder.includes(provider.key)),
  ];
  catalog.path_policies.gemini.order=['official',...catalog.path_policies.gemini.order.filter(route=>route!=='official')];
  const callStats={generated_at_utc:'2026-11-16T00:00:00Z',window:500,sample_size:500,providers:{claude:{official:{calls:9,success:9,failure:0}},gemini:{proxy1:{calls:460,success:459,failure:1},official:{calls:31,success:31,failure:0}}}};
  const result=await page({catalog,healthResult:{available:true,latest:{instance_id:'example',generated_at_utc:'2026-11-16T00:00:00Z',run_id:'1',config_sha256:'d'.repeat(64),providers:{}},history:[],calls:callStats}});
  try{
    const {document}=result.dom.window;
    document.querySelector('[data-tab="health"]').click();
    assert.match(document.querySelector('.call-stats h2').textContent,/最近 500 次通路调用 · 共 500 次/);
    assert.deepEqual([...document.querySelectorAll('.call-stats tbody tr')].map(row=>[...row.cells].map(cell=>cell.textContent)),[
      ['Gemini','Official','31','31','0'],['Gemini','Codeyu','460','459','1'],['Claude','Official','9','9','0'],
    ]);
    const [official,proxy]=document.querySelectorAll('.call-stats tbody tr');
    const width=cell=>parseFloat(cell.querySelector('.call-count-bar').style.width);
    assert.equal(width(proxy.cells[2]),100);
    assert.equal(width(proxy.cells[3]),100*459/460);
    assert.equal(width(official.cells[2]),100*31/460);
    assert.equal(width(official.cells[3]),width(official.cells[2]));
    assert.equal(width(proxy.cells[4]),100/460);
    assert.equal(official.cells[4].querySelector('.call-count-bar'),null);
    assert.ok(proxy.cells[4].querySelector('.call-count.red'));
  }finally{result.dom.window.close();}
});

test('decision model calls are merged into the shared call window table',async()=>{
  const callStats={generated_at_utc:'2026-11-16T00:00:00Z',window:500,sample_size:9,providers:{
    claude:{official:{calls:3,success:2,failure:1}},
    openrouter:{decisions:{calls:5,success:4,failure:1}},
    decision:{
      'gpt-6.2-sol':{calls:1,success:1,failure:0},
      'google/gemini-decision-2':{calls:1,success:1,failure:0},
      'celeris/celeris-1.1-decision':{calls:2,success:2,failure:0},
      'perplexity/pplx-decider-v1.3:free':{calls:2,success:1,failure:1},
    },
  }};
  const latest={instance_id:'example',generated_at_utc:'2026-11-16T00:00:00Z',run_id:'1',config_sha256:'d'.repeat(64),providers:{}};
  const {dom}=await page({healthResult:{available:true,latest,history:[],calls:callStats}});
  try{
    const {document}=dom.window;
    assert.equal(document.querySelector('.decision-stats'),null);
    const panel=document.querySelector('.call-stats');
    assert.ok(panel);
    assert.match(panel.querySelector('h2').textContent,/最近 500 次通路调用 · 共 9 次/);
    assert.match(panel.textContent,/决策模型/);
    assert.deepEqual([...panel.querySelectorAll('thead th')].map(cell=>cell.textContent.trim()),['厂商','通路 / 模型','调用','成功','失败']);
    const rows=[...panel.querySelectorAll('tbody tr')];
    assert.deepEqual(rows.map(row=>[...row.cells].map(cell=>cell.textContent.trim())),[
      ['Claude','Official','3','2','1'],
      ['决策模型','perplexity/pplx-decider-v1.3:free','2','1','1'],
      ['决策模型','celeris/celeris-1.1-decision','2','2','0'],
      ['决策模型','google/gemini-decision-2','1','1','0'],
      ['决策模型','gpt-6.2-sol','1','1','0'],
    ]);
    const width=cell=>parseFloat(cell.querySelector('.call-count-bar').style.width);
    assert.equal(width(rows[0].cells[2]),100);
    assert.equal(width(rows[1].cells[2]),100*2/3);
    assert.equal(width(rows[3].cells[2]),100/3);
    assert.doesNotMatch(panel.textContent,/采信/);
  }finally{dom.window.close();}
});

test('health panel does not label an old per-provider snapshot as a shared window',async()=>{
  const timestamp='2026-11-16T00:00:00Z';
  const latest={instance_id:'example',generated_at_utc:timestamp,run_id:'1',providers:{}};
  const calls={generated_at_utc:timestamp,window_per_provider:100,sample_size:0,providers:{}};
  const {dom}=await page({healthResult:{available:true,latest,history:[],calls}});
  try{
    assert.match(dom.window.document.querySelector('.call-stats h2').textContent,/旧统计口径/);
  }finally{dom.window.close();}
});

test('health marks partial availability in the badge and history without recoloring healthy checks',async()=>{
  const latest={instance_id:'example',generated_at_utc:'2026-11-16T00:00:00Z',run_id:'1',providers:{claude:{models_ok:1,models_total:2,enabled:true,paths:{'Dragon':{ok:true,verdict:'ok',severity:'green',latency_ms:10,models:{'claude-opus-5-5':{ok:true,verdict:'ok'},'claude-haiku-5-5':{ok:false,verdict:'auth_denied'}}}}}}};
  const sample=(timestamp,run_id,status)=>({generated_at_utc:timestamp,run_id,providers:{claude:{paths:{'Dragon':{ok:true,verdict:'ok',...status}}}}});
  const history=[
    sample('2026-11-15T06:00:00Z','10',{models_ok:2,models_total:2}),
    sample('2026-11-15T12:00:00Z','11',{models_ok:1,models_total:2}),
    sample('2026-11-15T18:00:00Z','12',{severity:'warn',verdict:'quota_exhausted'}),
    sample(latest.generated_at_utc,latest.run_id,{}),
  ];
  const {dom}=await page({healthResult:{available:true,latest,history,calls:null}});
  try{
    const {document}=dom.window;
    const pill=document.querySelector('.provider-card .pill');
    assert.match(pill.className,/warn/);
    assert.equal(pill.textContent,'部分可用');
    assert.equal([...document.querySelectorAll('.model-state')].filter(el=>el.classList.contains('red')).length,1);
    const cells=[...document.querySelectorAll('.history-cell')];
    assert.deepEqual(cells.map(cell=>cell.className),['history-cell green','history-cell warn','history-cell warn','history-cell warn']);
    assert.match(cells.at(-1).title,/部分可用$/);
  }finally{dom.window.close();}
});

test('health keeps unverified models gray in legacy and current snapshots',async()=>{
  const generated_at_utc='2026-11-16T00:00:00Z';
  const reason='probe_endpoint_unsupported';
  const latest={instance_id:'example',generated_at_utc,run_id:'2',providers:{claude:{paths:{
    Dragon:{ok:true,verdict:reason,severity:'unknown',models_ok:0,models_total:1,latency_ms:10,
      checks:{model:{verdict:reason,status:404}},
      models:{'claude-opus-5-5':{ok:null,verdict:reason,status:404,method:'model_detail'}}},
  }}}};
  const history=[
    {generated_at_utc:'2026-11-15T18:00:00Z',providers:{claude:{paths:{
      Dragon:{ok:true,verdict:'ok',severity:'green',models_ok:0,models_total:1},
    }}}},
    {generated_at_utc,run_id:'2'},
  ];
  const {dom}=await page({healthResult:{available:true,latest,history,calls:null}});
  try{
    const {document}=dom.window;
    const pill=document.querySelector('.pill');
    assert.ok(pill.classList.contains('unknown'));
    assert.equal(pill.textContent,'探活端点不支持');
    assert.match(pill.title,/模型 · 探活端点不支持 · HTTP 404/);
    assert.equal(document.querySelector('.model-state').textContent,'·');
    assert.match(document.querySelector('.model-state').title,/HTTP 404 · 模型详情/);
    const cells=[...document.querySelectorAll('.history-cell')];
    assert.ok(cells.every(cell=>cell.classList.contains('unknown')));
    assert.match(cells[0].title,/未判定$/);
    assert.equal(document.querySelector('.stat-number.warn').textContent,'0');
    assert.equal(document.querySelector('.stat-number.unknown').textContent,'1');
    assert.match(document.querySelector('.provider-meta').textContent,/0 \/ 1 通路可用/);
  }finally{dom.window.close();}
});

test('dragging a provider reorders the fallback chain and saves it',async()=>{
  const {dom,writes}=await page();
  try{
    const {document,Event}=dom.window;
    const items=document.querySelectorAll('[data-provider-move]');
    const source=document.querySelector('[data-drag-kind="provider"][data-drag-index="0"]');
    const target=document.querySelector('[data-drag-kind="provider"][data-drag-index="2"]');
    assert.ok(items.length);
    const drop=new Event('drop',{bubbles:true,cancelable:true});
    drop.dataTransfer={getData:()=>JSON.stringify({kind:'provider',index:0})};
    target.dispatchEvent(drop);
    assert.equal(document.querySelector('[data-drag-kind="provider"][data-drag-index="2"] code').textContent,config.providers[0].label);
    await document.querySelector('#save').onclick();
    assert.equal(writes[0].config.providers[2].key,config.providers[0].key);
  }finally{dom.window.close();}
});

test('the model registry renders one table per provider in provider order',async()=>{
  const {dom}=await page();
  try{
    const {document}=dom.window;
    assert.equal(document.querySelector('#provider-filter'),null);
    const titles=[...document.querySelectorAll('#models .model-group-title')].map(node=>node.textContent.replace(/\d+$/,'').trim());
    assert.deepEqual(titles,config.providers.map(p=>p.label));
    const tables=document.querySelectorAll('#models table.model-table');
    assert.equal(tables.length,config.providers.length);
  } finally {dom.window.close();}
});

test('the model registry sorts all models without changing edit or save indices',async()=>{
  const catalog=structuredClone(config);
  const fixtures=[
    ['old-max',4,'max',null,true],
    ['same-lite',5,'lite',null,true],
    ['manual-second',3,'max',2,true],
    ['same-flash',5,'flash',null,true],
    ['same-pro-b',5,'pro',null,true],
    ['new-snapshot',6,'lite',null,false],
    ['same-max',5,'max',null,true],
    ['manual-first',1,'lite',0,false],
    ['same-pro-a',5,'pro',null,true],
  ];
  const start=catalog.models.length;
  catalog.models.push(...fixtures.map(([id,generation,tier,order,in_chain])=>({
    id:`registry-fixture-${id}`, provider:'claude', generation, tier, order, in_chain, vision:false, note:'',
  })));
  const {dom,writes}=await page({catalog});
  try {
    const {document,Event}=dom.window;
    const search=document.querySelector('#model-search');
    search.value='registry-fixture';
    search.dispatchEvent(new Event('input',{bubbles:true}));
    const rows=()=>[...document.querySelectorAll('#models [data-model]')];
    const displayed=()=>rows().map(row=>row.querySelector('[data-field="id"]').value.replace('registry-fixture-',''));
    assert.deepEqual(displayed(),['manual-first','manual-second','new-snapshot','same-max','same-pro-a','same-pro-b','same-flash','same-lite','old-max']);
    assert.equal(document.querySelector('#save').disabled,true);

    const order=rows()[2].querySelector('[data-field="order"]');
    order.value='1';
    order.dispatchEvent(new Event('input',{bubbles:true}));
    await document.querySelector('#save').onclick();
    assert.deepEqual(displayed().slice(0,3),['manual-first','new-snapshot','manual-second']);
    assert.deepEqual(writes[0].config.models,catalog.models.map((model,i)=>i===start+5?{...model,order:1}:model));
  } finally {dom.window.close();}
});

test('the auxiliary page lists eleven ordinary task models and saves a gpt fallback override',async()=>{
  const {dom,writes}=await page();
  try {
    const {document,Event}=dom.window;
    document.querySelector('[data-tab="tasks"]').click();
    const labels=['图片描述模型','意图分析模型','通用辅助模型','NSFW 响应组首选模型','NSFW 改写模型','感知层模型','消息评分模型','长期记忆总结模型','长期记忆整理模型','上下文压缩模型','关系反思模型'];
    const rows=[...document.querySelectorAll('#tasks [data-task-row]')];
    assert.deepEqual(rows.map(row=>row.dataset.taskRow),['image_description','intent_analysis','auxiliary','nsfw','nsfw_rewrite','perception','scoring','summary','summary_merge','context_compression','relationship']);
    assert.deepEqual(rows.map(row=>row.querySelector('td').textContent.replace(row.dataset.taskRow,'')),labels);
    assert.equal(document.querySelector('#tasks [data-task-row="pre_routing"]'),null);
    assert.equal(document.querySelector('#tasks [data-task-row="review"]'),null);
    assert.match(document.querySelector('#tasks').textContent,/GPT 兜底/);
    assert.match(document.querySelector('#tasks').textContent,/专用决策链/);
    const gptOnly=select=>[...select.options].filter(option=>option.value).every(option=>config.models.find(model=>model.id===option.value).provider==='gpt');
    assert.ok(gptOnly(document.querySelector('[data-task-primary="pre_routing"]')));
    assert.ok(gptOnly(document.querySelector('[data-task-primary="review"]')));
    const currentReview=config.task_models.review;
    const reviewPrimary=document.querySelector('[data-task-primary="review"]');
    assert.match(reviewPrimary.parentElement.querySelector('small').textContent,new RegExp('当前 GPT 兜底：'+currentReview.replace(/[.*+?^${}()|[\]\\]/g,'\\$&')));
    assert.equal(reviewPrimary.value,currentReview);
    const imageRow=rows.find(row=>row.dataset.taskRow==='image_description');
    assert.match(imageRow.querySelector('td:nth-child(2)').textContent,/默认（自动派生）/);
    assert.match(imageRow.querySelector('td:nth-child(2)').textContent,/gemini-3\.8-flash/);
    assert.match(rows.find(row=>row.dataset.taskRow==='summary').querySelector('td:nth-child(2)').textContent,/deepseek-v4-pro/);
    assert.match(rows.find(row=>row.dataset.taskRow==='summary_merge').querySelector('td:nth-child(2)').textContent,/deepseek-flash/);
    const newestClaudeFlash=[...config.models].filter(model=>model.provider==='claude'&&model.tier==='flash').sort((a,b)=>(a.order??Infinity)-(b.order??Infinity)||b.generation-a.generation)[0].id;
    assert.match(rows.find(row=>row.dataset.taskRow==='relationship').querySelector('td:nth-child(2)').textContent,new RegExp(newestClaudeFlash.replace(/[.*+?^${}()|[\]\\]/g,'\\$&')));
    const deepseekOnly=select=>[...select.options].filter(option=>option.value).every(option=>config.models.find(model=>model.id===option.value).provider==='deepseek');
    assert.ok(deepseekOnly(document.querySelector('[data-task-select="summary"]')));
    assert.ok(deepseekOnly(document.querySelector('[data-task-select="summary_merge"]')));
    const select=document.querySelector('[data-task-primary="review"]');
    const override=[...select.options].map(option=>option.value).find(value=>value&&value!==currentReview);
    assert.ok(override,'expected another GPT model to override the review task');
    select.value=override;select.dispatchEvent(new Event('change',{bubbles:true}));
    assert.equal(document.querySelector('[data-task-primary="review"]').value,override);
    assert.equal(document.querySelector('#save').disabled,false);
    await document.querySelector('#save').onclick();
    assert.equal(writes.length,1);
    assert.equal(writes[0].config.task_models.review,override);
    assert.deepEqual(validateConfig(writes[0].config),[]);
  } finally {dom.window.close();}
});

test('clearing a task model override removes the key from the saved config',async()=>{
  const preRouting=config.task_models.pre_routing;
  const {dom,writes}=await page();
  try {
    const {document,Event}=dom.window;
    document.querySelector('[data-tab="tasks"]').click();
    const select=document.querySelector('[data-task-primary="review"]');
    select.value='';select.dispatchEvent(new Event('change',{bubbles:true}));
    assert.equal(document.querySelector('#save').disabled,false);
    await document.querySelector('#save').onclick();
    assert.ok(!('review' in writes[0].config.task_models));
    assert.equal(writes[0].config.task_models.pre_routing,preRouting);
    assert.deepEqual(validateConfig(writes[0].config),[]);
  } finally {dom.window.close();}
});

test('the long-term memory summary model is managed inside the auxiliary task table instead of its own panel',async()=>{
  const {dom}=await page();
  try {
    const {document}=dom.window;
    document.querySelector('[data-tab="tasks"]').click();
    assert.equal(document.querySelector('[data-chain-select="summary_models"]'),null);
    assert.equal(document.querySelector('[data-add-chain="summary_models"]'),null);
    assert.doesNotMatch(document.querySelector('#tasks').textContent,/总结模型链/);
    const table=document.querySelector('#tasks .task-table');
    assert.ok(table.querySelector('[data-task-row="summary"]'));
    assert.ok(table.querySelector('[data-task-select="summary"]'));
    assert.ok(table.querySelector('[data-task-row="summary_merge"]'));
  } finally {dom.window.close();}
});

test('routing overview and settings explain the independent nsfw response group in fixed provider order',async()=>{
  const {dom}=await page();
  try {
    const {document}=dom.window;
    const overview=document.querySelector('#routing [data-routing-overview]');
    assert.ok(overview);
    assert.match(overview.textContent,/模型优先/);
    assert.match(overview.textContent,/Grok 没有任何特殊实现/);
    const routingGroup=document.querySelector('#routing [data-nsfw-response-group]');
    const expectedProviders=[
      ...config.models.filter(m=>m.provider==='magmarouter').map(()=>'MagmaRouter'),
      ...config.models.filter(m=>m.provider==='openrouter'&&!m.decision).map(()=>'OpenRouter'),
      ...config.models.filter(m=>m.provider==='grok').map(()=>'Grok'),
    ];
    assert.deepEqual([...routingGroup.querySelectorAll('.chain-item .provider-tag')].map(tag=>tag.textContent),expectedProviders);
    const nsfwPrimary=config.models.filter(m=>m.provider==='magmarouter').sort((a,b)=>(a.order??Infinity)-(b.order??Infinity)||b.generation-a.generation)[0].id;
    assert.equal(routingGroup.querySelector('.chain-item code').textContent,nsfwPrimary);
    assert.match(overview.textContent,/deepseek-v4-pro/);
    assert.match(overview.textContent,/deepseek-flash/);
    document.querySelector('[data-tab="tasks"]').click();
    const group=document.querySelector('#tasks [data-nsfw-group]');
    assert.ok(group);
    assert.deepEqual([...group.querySelectorAll('.chain-item .provider-tag')].map(tag=>tag.textContent),expectedProviders);
    assert.match(group.textContent,/NSFW 改写辅助链/);
    assert.match(group.textContent,/与 Grok 无关/);
    const nsfwRow=document.querySelector('#tasks [data-task-row="nsfw"]');
    assert.match(nsfwRow.querySelector('td:nth-child(2)').textContent,new RegExp(nsfwPrimary.replace(/[.*+?^${}()|[\]\\]/g,'\\$&')));
  } finally {dom.window.close();}
});

test('nsfw response group primary override accepts models from all three ordinary providers',async()=>{
  const {dom,writes}=await page();
  try {
    const {document,Event}=dom.window;
    document.querySelector('[data-tab="tasks"]').click();
    const select=document.querySelector('[data-task-select="nsfw"]');
    const providers=new Set([...select.options].filter(option=>option.value).map(option=>config.models.find(model=>model.id===option.value).provider));
    assert.deepEqual([...providers].sort(),['grok','magmarouter','openrouter']);
    const override='cognitivecomputations/dolphin-mistral-24b-venice-edition';
    assert.ok([...select.options].some(option=>option.value===override));
    select.value=override;select.dispatchEvent(new Event('change',{bubbles:true}));
    const routingGroup=document.querySelector('#routing [data-nsfw-response-group]');
    assert.equal(routingGroup.querySelector('.chain-item code').textContent,override);
    const updated=document.querySelector('[data-task-select="nsfw"]');
    assert.equal(updated.value,override);
    await document.querySelector('#save').onclick();
    assert.equal(writes.length,1);
    assert.equal(writes[0].config.task_models.nsfw,override);
    assert.deepEqual(validateConfig(writes[0].config),[]);
  } finally {dom.window.close();}
});

test('OpenRouter vendor paths and proxy failover are independent controls',async()=>{
  const catalog=structuredClone(config);
  catalog.path_policies.openrouter={order:['native','decisions'],disabled:['native']};
  catalog.path_policies.claude={order:['dragon','openrouter','official'],disabled:[]};
  const {dom,writes}=await page({catalog});
  try{
    const {document,Event}=dom.window;
    document.querySelector('[data-tab="paths"]').click();
    const vendor=document.querySelector('[data-openrouter-vendor-paths]');
    const proxy=document.querySelector('[data-openrouter-proxy-paths]');
    assert.ok(vendor);
    assert.ok(proxy);
    const native=vendor.querySelector('[data-route-enabled="native"]');
    const decisions=vendor.querySelector('[data-route-enabled="decisions"]');
    assert.equal(native.checked,false);
    assert.equal(decisions.checked,true);
    const claudeProxy=proxy.querySelector('[data-or-proxy-enabled="claude"]');
    assert.equal(claudeProxy.checked,true);

    decisions.checked=false;
    decisions.dispatchEvent(new Event('change',{bubbles:true}));
    // Raw config on disk is not required to be the same object as the editor
    // state; the important contract is what gets saved.
    await document.querySelector('#save').onclick();
    assert.equal(writes.length,1);
    assert.deepEqual(writes[0].config.path_policies.openrouter.disabled.sort(),['decisions','native']);
    assert.deepEqual(writes[0].config.path_policies.claude.disabled,[]);
    assert.deepEqual(validateConfig(writes[0].config),[]);
  } finally {dom.window.close();}
});

test('decision page manages order, capabilities and new decision models without touching proxy paths',async()=>{
  const {dom,writes}=await page();
  try{
    const {document,Event}=dom.window;
    document.querySelector('[data-tab="decisions"]').click();
    const rows=()=>[...document.querySelectorAll('#decisions [data-decision-row]')];
    const initialIds=rows().map(row=>row.dataset.decisionId);
    assert.deepEqual(initialIds,config.models.filter(model=>model.decision).sort((a,b)=>(a.order??999)-(b.order??999)||a.id.localeCompare(b.id)).map(model=>model.id));

    document.querySelector('#decisions [data-decision-move="0"][data-direction="1"]').click();
    assert.equal(rows()[1].dataset.decisionId,initialIds[0]);

    document.querySelector('#add-decision-model').click();
    const added=rows().find(row=>row.dataset.decisionId==='new-decision-model-5');
    assert.ok(added);
    const respan=rows().find(row=>row.dataset.decisionId==='respan/span-02');
    const choice=respan.querySelector('[data-decision-type="choice"]');
    choice.checked=true;
    choice.dispatchEvent(new Event('change',{bubbles:true}));

    const toggle=document.querySelector('#decision-path-enabled');
    assert.equal(toggle.checked,true);
    toggle.checked=false;
    toggle.dispatchEvent(new Event('change',{bubbles:true}));

    await document.querySelector('#save').onclick();
    const saved=writes[0].config;
    const respanSaved=saved.models.find(model=>model.id==='respan/span-02');
    assert.deepEqual(respanSaved.decision_types,['noul','choice']);
    const addedSaved=saved.models.find(model=>model.id==='new-decision-model-5');
    assert.equal(addedSaved.provider,'openrouter');
    assert.equal(addedSaved.decision,true);
    assert.equal(addedSaved.in_chain,false);
    assert.equal(addedSaved.vision,false);
    assert.deepEqual(validateConfig(saved),[]);
    assert.ok(saved.path_policies.openrouter.disabled.includes('decisions'));
    assert.ok(saved.path_policies.openrouter.disabled.includes('native'));
    assert.deepEqual(saved.path_policies.claude.disabled,config.path_policies.claude.disabled);
  } finally {dom.window.close();}
});

test('checking decision in the model registry forces OpenRouter and detaches ordinary references',async()=>{
  const catalog=structuredClone(config);
  const modelId='claude-decision-toggle-fixture';
  catalog.models.push({id:modelId,provider:'claude',tier:'flash',generation:1,note:'',in_chain:true,vision:false,order:null,decision:false,decision_types:[]});
  const index=catalog.models.length-1;
  catalog.dialog_tiers.low=[...catalog.dialog_tiers.low,modelId];
  catalog.provider_model_routes.openrouter[modelId]='anthropic/'+modelId;
  const {dom,writes}=await page({catalog});
  try{
    const {document,Event}=dom.window;
    const checkbox=document.querySelector(`[aria-label="决策模型 ${index+1}"]`);
    checkbox.checked=true;
    checkbox.dispatchEvent(new Event('change',{bubbles:true}));
    const row=document.querySelector(`#models [data-model-id="${modelId}"]`);
    assert.equal(row.querySelector('[data-field="provider"]').value,'openrouter');
    assert.equal(row.querySelector('[data-field="provider"]').disabled,true);
    assert.equal(row.querySelector('[data-field="in_chain"]').checked,false);
    assert.equal(row.querySelector('[data-field="vision"]').checked,false);
    assert.ok(document.querySelector(`#decisions [data-decision-id="${modelId}"]`));

    await document.querySelector('#save').onclick();
    const saved=writes[0].config;
    const model=saved.models.find(candidate=>candidate.id===modelId);
    assert.equal(model.decision,true);
    assert.equal(model.provider,'openrouter');
    assert.deepEqual(model.decision_types,['noul','choice','score']);
    assert.ok(!Object.values(saved.dialog_tiers).flat().includes(modelId));
    assert.ok(!(modelId in saved.provider_model_routes.openrouter));
    assert.deepEqual(validateConfig(saved),[]);
  } finally {dom.window.close();}
});

test('OpenRouter proxy mapping excludes native and decision models',async()=>{
  const {dom,writes}=await page();
  try{
    const {document}=dom.window;
    document.querySelector('[data-tab="model_routes"]').click();
    const card=document.querySelector('[data-model-route-card="openrouter"]');
    const optionValues=[...card.querySelectorAll('[data-route-field="source"]')].flatMap(select=>[...select.options].map(option=>option.value));
    assert.ok(!optionValues.includes('cognitivecomputations/dolphin-mistral-24b-venice-edition'));
    assert.ok(!optionValues.includes('perplexity/pplx-decider-v1.3:free'));
    assert.ok(optionValues.includes('claude-opus-5-5'));

    document.querySelector('[data-add-route="openrouter"]').click();
    const sources=[...document.querySelectorAll('[data-model-route-card="openrouter"] [data-route-field="source"]')].map(select=>select.value);
    for(const id of sources){
      const model=config.models.find(candidate=>candidate.id===id);
      assert.ok(model && !model.decision && model.provider!=='openrouter',`unexpected proxy source ${id}`);
    }
    const mumu=document.querySelector('[data-model-route-card="mumu"]');
    const mumuOptions=[...mumu.querySelectorAll('[data-route-field="source"]')].flatMap(select=>[...select.options].map(option=>option.value));
    for(const id of mumuOptions){
      const model=config.models.find(candidate=>candidate.id===id);
      assert.ok(['deepseek','gemini'].includes(model?.provider),`unexpected MUMU proxy source ${id}`);
    }
    await document.querySelector('#save').onclick();
    assert.deepEqual(validateConfig(writes[0].config),[]);
  } finally {dom.window.close();}
});

test('health matrix uses stable route ids for renamed OpenRouter native and decisions paths',async()=>{
  const timestamp='2026-11-16T00:00:00Z';
  const latest={
    instance_id:'example',generated_at_utc:timestamp,run_id:'1',config_sha256:'d'.repeat(64),
    providers:{openrouter:{models_ok:1,models_total:2,enabled:true,paths:{
      'Renamed Native Label':{route_id:'native',display_name:'OpenRouter Native',ok:true,verdict:'ok',severity:'green',latency_ms:10,models:{'cognitivecomputations/dolphin-mistral-24b-venice-edition':{ok:true,verdict:'ok',severity:'green'}}},
      'Renamed Decisions Label':{route_id:'decisions',display_name:'OpenRouter Decisions',ok:false,verdict:'auth_denied',severity:'red',latency_ms:20,models:{'perplexity/pplx-decider-v1.3:free':{ok:false,verdict:'auth_denied',severity:'red'}}},
    }}},
  };
  const history=[{generated_at_utc:timestamp,run_id:'1',providers:{openrouter:{paths:{
    'OpenRouter':{route_id:'native',ok:true,verdict:'ok',severity:'green'},
    'OpenRouter Decisions':{route_id:'decisions',ok:false,verdict:'auth_denied',severity:'red'},
  }}}}];
  const {dom}=await page({healthResult:{available:true,latest,history,calls:null}});
  try{
    const {document}=dom.window;
    const names=[...document.querySelectorAll('#health .path-name')].map(node=>node.textContent);
    assert.ok(names.some(name=>name.includes('OpenRouter Native')));
    assert.ok(names.some(name=>name.includes('OpenRouter Decisions')));
    const cells=[...document.querySelectorAll('#health .history-cell')];
    assert.ok(cells.some(cell=>cell.classList.contains('green')));
    assert.ok(cells.some(cell=>cell.classList.contains('red')));
    document.querySelector('[data-tab="decisions"]').click();
    assert.match(document.querySelector('#decisions .identity-health').textContent,/鉴权拒绝/);
  } finally {dom.window.close();}
});
