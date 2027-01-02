// SPDX-License-Identifier: AGPL-3.0-only
import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {randomBytes} from 'node:crypto';
import {encode} from '@auth/core/jwt';
import {handle, checkMutation} from '../lib/app.mjs';
import {validateConfig} from '../lib/validation.mjs';
import {authConfig, sessionToken} from '../lib/auth.mjs';
import {requireWriter, readPublic} from '../lib/github.mjs';

const env = {RP_PUBLIC_REPOSITORY:'example/framework', RP_PUBLIC_BRANCH:'main', RP_APP_ORIGIN:'https://console.example',
  RP_ADMIN_IDS:'1', AUTH_SECRET:randomBytes(32).toString('hex'), GITHUB_CLIENT_ID:'test', GITHUB_CLIENT_SECRET:'test'};
const catalog = JSON.parse(readFileSync(new URL('../../src/rp_core/compat_runtime/model-config.json',import.meta.url)));
// Tests run both from web/ and standalone Vercel source packages.
const config = structuredClone(catalog);
const request = (path, method='GET', data, origin=env.RP_APP_ORIGIN, cookie) => new Request(env.RP_APP_ORIGIN+path,{
  method,headers:{origin,'content-type':'application/json',...(cookie?{cookie}:{})},...(data?{body:JSON.stringify(data)}:{})});
const token={accessToken:'synthetic-oauth-token',githubId:'1',login:'owner'};

test('canonical full-engine catalog passes both shape and semantic constraints',()=>assert.deepEqual(validateConfig(config),[]));
test('nsfw response group primary may use magmarouter, openrouter or grok but not other providers',()=>{
  for(const provider of ['magmarouter','openrouter','grok']){
    const c=structuredClone(config);
    c.task_models.nsfw=c.models.find(m=>m.provider===provider).id;
    assert.deepEqual(validateConfig(c),[]);
  }
  const bad=structuredClone(config);
  bad.task_models.nsfw=bad.models.find(m=>m.provider==='gpt').id;
  assert.ok(validateConfig(bad).some(error=>error.includes('nsfw')));
  const badRewrite=structuredClone(config);
  badRewrite.task_models.nsfw_rewrite=badRewrite.models.find(m=>m.provider==='grok').id;
  assert.ok(validateConfig(badRewrite).some(error=>error.includes('nsfw_rewrite')));
});
test('rejects secret injection, bad URLs, duplicate IDs, dangling routes, and empty runtime pools',()=>{
  for(const mutate of [
    c=>{c.environment.GPT_API_KEY='should-never-be-published';},
    c=>{c.environment.GPT_BASE_URL='https://example.com/v1?token=secret';},
    c=>{c.models[1].id=c.models[0].id;},
    c=>{c.dialog_tiers.max=['missing-model'];},
    c=>{c.models=c.models.filter(m=>m.provider!=='gemini'||m.tier!=='flash');},
    c=>{c.models.forEach(m=>{m.vision=false;});},
    c=>{c.task_models.summary=c.models.find(m=>m.provider==='gpt').id;},
    c=>{c.task_models.summary_merge=c.models.find(m=>m.provider==='claude').id;},
    c=>{c.task_models.relationship=c.models.find(m=>m.provider==='deepseek').id;},
  ]) {const c=structuredClone(config);mutate(c);assert.ok(validateConfig(c).length);}
});
test('rejects config writes and dispatches without a signed session',async()=>{  const options={env,fetcher:()=>{throw new Error('No network allowed');},getSession:async()=>null};
  for(const [path,method,data] of [['/api/config','PUT',{config,sha:'a'.repeat(40)}],['/api/probe','POST',{instance_id:'tenshi'}]]){
    const response=await handle(request(path,method,data),options);assert.equal(response.status,401);
  }
});
test('denies cross-origin mutations before doing network calls',()=>assert.throws(()=>checkMutation(request('/api/config','PUT',{},'https://evil.example'),env),{status:403}));
test('mutations are accepted from the custom domain actually serving the console',async()=>{
  const custom='https://rp-core.hisoutenshi.uk';
  const forwarded={origin:custom,'x-forwarded-host':'rp-core.hisoutenshi.uk','x-forwarded-proto':'https','content-type':'application/json'};
  assert.doesNotThrow(()=>checkMutation(new Request(env.RP_APP_ORIGIN+'/api/config',{method:'PUT',headers:forwarded,body:'{}'}),env));
  assert.throws(()=>checkMutation(new Request(env.RP_APP_ORIGIN+'/api/config',{method:'PUT',headers:{...forwarded,origin:'https://evil.example'},body:'{}'}),env),{status:403});
  assert.throws(()=>checkMutation(new Request(env.RP_APP_ORIGIN+'/api/config',{method:'PUT',headers:{...forwarded,origin:''},body:'{}'}),env),{status:403});
  // Configured origin keeps working, e.g. local development or the canonical host.
  assert.doesNotThrow(()=>checkMutation(request('/api/config','PUT',{}),env));
  const fetcher=async(url,init)=>{
    if(url.endsWith('/user'))return Response.json({id:1,login:'owner'});
    if(url.endsWith('/repos/example/framework'))return Response.json({private:false,permissions:{push:true}});
    return Response.json({content:{sha:'b'.repeat(40)},commit:{sha:'c'.repeat(40),html_url:'https://github.com/example/framework/commit/test'}});
  };
  const saved=await handle(new Request(env.RP_APP_ORIGIN+'/api/config',{method:'PUT',headers:forwarded,body:JSON.stringify({sha:'a'.repeat(40),config})}),
    {env,fetcher,getSession:async()=>token,requestOrigin:custom});
  assert.equal(saved.status,200);
});
test('OAuth redirects stay on the custom domain that started the login',async()=>{
  const custom='https://rp-core.hisoutenshi.uk';
  const callbacks=authConfig(env,{requestOrigin:custom}).callbacks;
  assert.equal(await callbacks.redirect({url:custom+'/#models',baseUrl:env.RP_APP_ORIGIN}),custom+'/#models');
  assert.equal(await callbacks.redirect({url:'/models',baseUrl:env.RP_APP_ORIGIN}),custom+'/models');
  assert.equal(await callbacks.redirect({url:'https://evil.example/x',baseUrl:env.RP_APP_ORIGIN}),custom);
  assert.equal(await callbacks.redirect({url:env.RP_APP_ORIGIN+'/models',baseUrl:env.RP_APP_ORIGIN}),env.RP_APP_ORIGIN+'/models');
  assert.equal(await authConfig(env).callbacks.redirect({url:'/models',baseUrl:env.RP_APP_ORIGIN}),env.RP_APP_ORIGIN+'/models');
});
test('signin remembers the custom domain callback instead of bouncing through the configured host',async()=>{
  const custom='https://rp-core.hisoutenshi.uk';
  const forwarded={'x-forwarded-host':'rp-core.hisoutenshi.uk','x-forwarded-proto':'https'};
  const csrfResponse=await handle(new Request(env.RP_APP_ORIGIN+'/api/auth/csrf',{headers:forwarded}),{env,requestOrigin:custom});
  const csrf=await csrfResponse.json();
  const cookies=csrfResponse.headers.getSetCookie().map(c=>c.split(';')[0]).join('; ');
  const response=await handle(new Request(env.RP_APP_ORIGIN+'/api/auth/signin/github',{method:'POST',
    headers:{...forwarded,cookie:cookies,origin:custom,'content-type':'application/x-www-form-urlencoded'},
    body:new URLSearchParams({csrfToken:csrf.csrfToken,callbackUrl:custom+'/#models'}).toString()}),{env,requestOrigin:custom});
  assert.equal(response.status,302);
  assert.match(response.headers.get('location'),/^https:\/\/github\.com\/login\/oauth\/authorize/);
  const callbackCookie=response.headers.getSetCookie().find(c=>c.startsWith('__Secure-authjs.callback-url='));
  assert.ok(callbackCookie,'callback URL cookie is refreshed for the custom domain');
  assert.ok(callbackCookie.includes(encodeURIComponent(custom+'/#models')));
});
test('OAuth session is encrypted, authenticated and never exposes provider tokens through session JSON',async()=>{
  const cookieName='__Secure-authjs.session-token';
  const jwt=await encode({token,secret:env.AUTH_SECRET,salt:cookieName,maxAge:3600});
  const req=request('/api/session','GET',undefined,env.RP_APP_ORIGIN,`${cookieName}=${jwt}`);
  assert.equal((await sessionToken(req,env)).githubId,'1');
  const response=await handle(req,{env});const body=await response.json();
  assert.equal(body.authenticated,true);assert.ok(!JSON.stringify(body).includes(token.accessToken));
  const broken=await sessionToken(request('/api/session','GET',undefined,env.RP_APP_ORIGIN,`${cookieName}=${jwt.slice(0,20)}corrupt`),env);
  assert.equal(broken,null);
  const publicSession=await authConfig(env).callbacks.session({session:{expires:'future'},token});
  assert.ok(!JSON.stringify(publicSession).includes(token.accessToken));
});
test('unknown administrator and revoked repo permission cannot write',async()=>{
  await assert.rejects(requireWriter({...token,githubId:'2'},{env}),{status:401});
  const fetcher=async url=>Response.json(url.endsWith('/user')?{id:1,login:'owner'}:{private:false,permissions:{push:false}});
  await assert.rejects(requireWriter(token,{env,fetcher}),{status:403});
});
test('authorized save uses fixed public repo/path, current blob SHA and reports conflicts',async()=>{
  const calls=[];
  const fetcher=async(url,init)=>{
    calls.push([url,init]);
    if(url.endsWith('/user'))return Response.json({id:1,login:'owner'});
    if(url.endsWith('/repos/example/framework'))return Response.json({private:false,permissions:{push:true}});
    assert.equal(init.method,'PUT');const body=JSON.parse(init.body);
    assert.equal(body.sha,'a'.repeat(40));assert.equal(body.branch,'main');
    assert.deepEqual(JSON.parse(Buffer.from(body.content,'base64').toString()),config);
    return Response.json({content:{sha:'b'.repeat(40)},commit:{sha:'c'.repeat(40),html_url:'https://github.com/example/framework/commit/test'}});
  };
  const response=await handle(request('/api/config','PUT',{sha:'a'.repeat(40),config,repository:'attacker/repo'}),{env,fetcher,getSession:async()=>token});
  assert.equal(response.status,200);assert.equal(calls.length,3);assert.match(calls[2][0],/example\/framework\/contents\/src\/rp_core\/compat_runtime\/model-config.json$/);
  const conflict=async(url,init)=>init.method==='PUT'?new Response('{}',{status:409}):fetcher(url,init);
  const rejected=await handle(request('/api/config','PUT',{sha:'a'.repeat(40),config}),{env,fetcher:conflict,getSession:async()=>token});
  assert.equal(rejected.status,409);
});
test('invalid config never reaches GitHub and unauthenticated reads do not require a server PAT',async()=>{
  let calls=0;const fetcher=async()=>{calls++;return Response.json(config);};
  const bad=await handle(request('/api/config','PUT',{sha:'a'.repeat(40),config:{bad:true}}),{env,fetcher,getSession:async()=>token});
  assert.equal(bad.status,400);assert.equal(calls,0);
  const read=await handle(request('/api/config'),{env,fetcher});const doc=await read.json();
  assert.equal(read.status,200);assert.match(doc.sha,/^[a-f0-9]{40}$/);assert.equal(calls,1);
});

test('a refresh after a repository write does not reuse a stale raw-content cache entry',async()=>{
  const cache=new Map();let originRevision=0;
  const fetcher=async url=>{
    if(!cache.has(url))cache.set(url,{revision:++originRevision});
    return Response.json(cache.get(url));
  };
  const first=await readPublic('config/instances.json',{env,fetcher});
  const afterWrite=await readPublic('config/instances.json',{env,fetcher});
  assert.equal(first.data.revision,1);
  assert.equal(afterWrite.data.revision,2);
  assert.notEqual(first.sha,afterWrite.sha);
});

test('health endpoint publishes only the allowlisted call-count artifact',async()=>{
  const calls=[];
  const fetcher=async url=>{
    calls.push(url);
    const response=url.includes('/config/instances.json')
      ? {instances:[{id:'tenshi',environment:'tenshi'}]}
      : url.includes('/health/tenshi/calls.json?')
        ? {schema:1,sample_size:100,providers:{gemini:{proxy3:{calls:7,success:6,failure:1}}}}
        : url.includes('/health/tenshi/latest.json?')
          ? {instance_id:'tenshi',providers:{}}
          : [];
    return new Response(JSON.stringify(response),{status:200});
  };
  const response=await handle(request('/api/health?instance=tenshi'),{env,fetcher});
  const body=await response.json();
  assert.equal(response.status,200);
  assert.equal(body.calls.sample_size,100);
  assert.deepEqual(body.calls.providers.gemini.proxy3,{calls:7,success:6,failure:1});
  assert.ok(calls.some(url=>url.includes('/health/tenshi/calls.json?')));
});

test('validation keeps OpenRouter native, decisions and proxy mappings isolated',()=>{
  const invalidDecision=structuredClone(config);
  const decisionId=invalidDecision.models.find(model=>model.decision).id;
  invalidDecision.dialog_tiers.low=[...invalidDecision.dialog_tiers.low,decisionId];
  assert.ok(validateConfig(invalidDecision).some(error=>error.includes('决策模型不能进入对话主链')));

  const invalidTask=structuredClone(config);
  invalidTask.task_models.review=decisionId;
  assert.ok(validateConfig(invalidTask).some(error=>error.includes('决策模型不能作为普通任务模型')));

  const invalidProxy=structuredClone(config);
  invalidProxy.provider_model_routes.mumu[decisionId]='decision';
  assert.ok(validateConfig(invalidProxy).some(error=>error.includes('决策模型不能进入代理映射表')));

  const invalidNativeProxy=structuredClone(config);
  const nativeId=invalidNativeProxy.models.find(model=>model.provider==='openrouter'&&!model.decision).id;
  invalidNativeProxy.provider_model_routes.openrouter[nativeId]=nativeId;
  assert.ok(validateConfig(invalidNativeProxy).some(error=>error.includes('OpenRouter 原生模型')));

  const invalidTypes=structuredClone(config);
  invalidTypes.models.find(model=>!model.decision).decision_types=['noul'];
  assert.ok(validateConfig(invalidTypes).some(error=>error.includes('普通模型不能配置决策类型')));

  const noNative=structuredClone(config);
  noNative.models=noNative.models.filter(model=>!(model.provider==='openrouter'&&!model.decision));
  assert.ok(validateConfig(noNative).some(error=>error.includes('openrouter')));
});
